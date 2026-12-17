import asyncio
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import HTTPException
from sqlalchemy import create_engine, event, func, inspect, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import main, task_jobs
from app.ai_providers import GrsaiProvider, ProviderError, ProviderTaskTerminalError, poll_async_generation, submit_async_generation
from app.config import Settings
from app.database import Base
from app.credentials import encrypt_secret
from app.models import AIProviderSetting, Company, MaterialAsset, PodTask, ProductDraft, ProductTemplate, Role, Shop, TaskQueueSetting, TaskStatus, TemplateGroup, User, UserAIProviderCredential, UserShop, UserTemplatePrompt, UserTemplateWhiteImage
from app.schemas import AIProviderCredentialUpdate, BatchCarouselSkipInput, BatchImageReviewConfirm, BatchImageReviewTaskSelection, BatchMainImageSkipInput, BatchMainImageTaskCreate, ClaimMaterials, DraftDispatchInput, DraftImageApply, DraftImagesConfirm, DraftImageTaskCreate, DraftMiaoshouPublishInput, DraftOrderedImageSelection, DraftUpdate, MaterialDraftBatchCreate, MaterialDraftCreate, PodTaskCreate, TaskBatchRetry, TemplateCreate, UserTemplatePromptCreate


class TaskJobTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.session_factory = sessionmaker(bind=self.engine)
        with self.session_factory() as db:
            db.add_all([
                Company(id=1, name="Test Company", miaoshou_app_id="app-id", miaoshou_secret_encrypted="encrypted-secret"),
                TaskQueueSetting(id=1, submit_interval_ms=1000, result_interval_ms=5000),
                AIProviderSetting(provider="grsai", display_name="Grsai · Nano Banana Fast", model="nano", credential_provider="grsai", enabled=True, is_default=True, images_per_task=2),
                AIProviderSetting(provider="grsai-gpt-image-2", display_name="Grsai · GPT Image 2", model="gpt-image-2", credential_provider="grsai", enabled=True, is_default=False, images_per_task=1),
                ProductTemplate(id=1, company_id=1, name="M05L", cover_url="https://img.example/template.png"),
                User(id=1, company_id=1, email="operator@example.com", name="Operator", user_code="AA", password_hash="x", role=Role.MEMBER),
                User(id=2, company_id=1, email="admin@example.com", name="Admin", user_code="AB", password_hash="x", role=Role.COMPANY_ADMIN),
                User(id=3, company_id=1, email="other@example.com", name="Other", user_code="AC", password_hash="x", role=Role.MEMBER),
                Shop(id=1, company_id=1, name="TikTok Shop", external_shop_id="1001", shop_type="cross_border"),
                UserShop(user_id=1, shop_id=1),
                UserAIProviderCredential(company_id=1, user_id=1, provider="grsai", secret_encrypted=encrypt_secret("member-key")),
                UserTemplateWhiteImage(id=1, company_id=1, user_id=1, template_id=1, name="Front", image_url="https://img.example/template-white/1.png"),
            ])
            db.commit()
        from tests.image_file_helpers import index_urls
        def indexed(db, company, url, **kwargs):
            return index_urls(db, company, [url])[0]
        self.enterContext(patch.object(main, "ingest_url", side_effect=indexed))

    def tearDown(self) -> None:
        self.engine.dispose()

    def fake_get_db(self):
        db = self.session_factory()
        try:
            yield db
        finally:
            db.close()

    def test_millisecond_settings_control_cycles_and_submission_retries(self) -> None:
        from app.schemas import TaskQueueSettingUpdate

        with self.session_factory() as db:
            payload = TaskQueueSettingUpdate(submit_interval_ms=250, result_interval_ms=75)
            saved = main.update_task_queue_settings(payload, user=db.get(User, 2), db=db)
            self.assertEqual(saved["submit_interval_ms"], 250)
            self.assertEqual(saved["result_interval_ms"], 75)

        with patch.object(task_jobs, "get_db", self.fake_get_db):
            self.assertEqual(task_jobs.queue_interval("submit"), 0.25)
            self.assertEqual(task_jobs.queue_interval("result"), 0.075)
            sleep = AsyncMock()
            with patch.object(task_jobs, "submit_task_once", new=AsyncMock(side_effect=["retry", "done"])):
                asyncio.run(task_jobs.process_submission_task(1, sleep=sleep))
            sleep.assert_awaited_once_with(0.25)

            for kind, processor, delay in (("submit", "process_submission_task", 0.25),
                                           ("result", "process_result_task", 0.075)):
                sleep = AsyncMock()
                with patch.object(task_jobs, "task_snapshot", return_value=[1]), \
                        patch.object(task_jobs, processor, new=AsyncMock()):
                    asyncio.run(task_jobs.run_cycle(kind, sleep=sleep))
                sleep.assert_awaited_once_with(delay)

    def test_queue_millisecond_bounds_and_defaults(self) -> None:
        from app.schemas import TaskQueueSettingUpdate
        from pydantic import ValidationError

        payload = TaskQueueSettingUpdate()
        self.assertEqual((payload.submit_interval_ms, payload.result_interval_ms), (1000, 5000))
        for field in ("submit_interval_ms", "result_interval_ms"):
            for value in (1, 3600000):
                self.assertEqual(getattr(TaskQueueSettingUpdate(**{field: value}), field), value)
            for value in (0, 3600001, 1.5):
                with self.assertRaises(ValidationError):
                    TaskQueueSettingUpdate(**{field: value})

    def add_task(self, *, status=TaskStatus.QUEUED, provider_task_id=None) -> int:
        with self.session_factory() as db:
            task = PodTask(
                company_id=1, template_id=1, created_by=1, status=status,
                parameters={"ratio": "1:1", "quality": "1K", "creative_requirement": "test", "print_urls": ["https://img.example/print.png"], "print_url": "https://img.example/print.png"},
                result_urls=[], result_map=[], provider="grsai", provider_model="nano", provider_task_id=provider_task_id,
            )
            db.add(task); db.commit(); db.refresh(task)
            return task.id

    def test_bulk_create_splits_into_independent_tasks(self) -> None:
        payload = PodTaskCreate(
            template_id=1, white_image_id=1, provider="grsai", creative_requirement="test",
            print_urls=[f"https://img.example/creative/{index}.png" for index in range(5)],
        )
        with self.session_factory() as db, patch.object(main, "registered_image_url", return_value=True):
            user = db.get(User, 1)
            response = main.create_task(payload, user=user, db=db)
            tasks = db.scalars(select(PodTask).order_by(PodTask.id)).all()
        self.assertEqual(response["total"], 3)
        self.assertEqual([len(task.parameters["print_urls"]) for task in tasks], [2, 2, 1])
        self.assertTrue(all(task.status == TaskStatus.QUEUED for task in tasks))

    def test_two_stage_creation_validates_library_and_company_and_snapshots_each_reference(self):
        from itertools import combinations
        from pydantic import ValidationError
        from app.models import CreativeMaterialFolder, CreativeMaterialImage, MaterialStyle
        from tests.image_file_helpers import index_urls

        prints = [f"https://img.example/print-{position}.png" for position in range(2)]
        with self.session_factory() as db:
            db.add(Company(id=2, name="Other company"))
            user = db.get(User, 1)
            index_urls(db, 1, [db.get(UserTemplateWhiteImage, 1).image_url, *prints])
            images = []
            for company, library in ((1, "models"), (1, "backgrounds"), (1, "poses"), (2, "models")):
                folder = CreativeMaterialFolder(company_id=company, library=library, depth=2, name=library)
                db.add(folder)
                db.flush()
                file = index_urls(db, company, [f"https://img.example/{company}/{library}.png"])[0]
                image = CreativeMaterialImage(company_id=company, folder_id=folder.id, image_file_id=file.id,
                                              name=f"{library} reference", created_by=2)
                db.add(image)
                db.flush()
                images.append(image)
            model, background, pose, foreign = images
            payload = dict(template_id=1, white_image_id=1, creative_requirement="贴合印花", print_urls=prints)
            stage = PodTaskCreate(**payload, second_stage={"prompt": "景" * 2000, "model_image_id": model.id})
            self.assertEqual(stage.second_stage.prompt, "景" * 2000)
            for invalid in ({"prompt": "  ", "model_image_id": model.id}, {"prompt": "无参考图"},
                            {"prompt": "景" * 2001, "model_image_id": model.id}):
                with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                    PodTaskCreate(**payload, second_stage=invalid)
            for invalid_id in (background.id, foreign.id, 99999):
                task = PodTaskCreate(**payload, second_stage={"prompt": "街拍", "model_image_id": invalid_id})
                with self.subTest(invalid_id=invalid_id), self.assertRaisesRegex(HTTPException, "人模参考图已不可用"):
                    main.create_task(task, user=user, db=db)
            self.assertEqual(db.scalar(select(func.count(PodTask.id))), 0)
            self.assertEqual(db.scalar(select(func.count(MaterialStyle.id))), 0)
            references = {"model_image_id": model.id, "background_image_id": background.id, "pose_image_id": pose.id}
            class_ids = set()
            for size in (1, 2, 3):
                for selected in combinations(references.items(), size):
                    with self.subTest(selected=selected):
                        result = main.create_task(PodTaskCreate(**payload, second_stage={"prompt": "场景", **dict(selected)}),
                                                  user=user, db=db)
                        style = result["material_style"]
                        self.assertTrue(style["created"])
                        self.assertNotIn(style["id"], class_ids)
                        self.assertEqual({item["parameters"]["style_id"] for item in result["items"]}, {style["id"]})
                        class_ids.add(style["id"])
            first_stage = main.create_task(PodTaskCreate(**payload), user=user, db=db)
            self.assertNotIn(first_stage["material_style"]["id"], class_ids)
            self.assertEqual(first_stage["material_style"]["name"], "Front")
            single = main.create_task(PodTaskCreate(**payload, second_stage={
                "prompt": "背景", "background_image_id": background.id,
            }), user=user, db=db)
            self.assertEqual([ref["library"] for ref in single["items"][0]["parameters"]["second_stage"]["references"]],
                             ["backgrounds"])
            preset = main.create_user_template_prompt(UserTemplatePromptCreate(
                template_id=1, stage="second", name="街拍", content="街拍效果",
            ), user=user, db=db)
            main.initialize_system_defaults(db)
            response = main.create_task(PodTaskCreate(**payload, provider="grsai-nano-banana-3", second_stage={
                "prompt": f"  {preset['content']}  ", "model_image_id": model.id, "background_image_id": background.id,
                "pose_image_id": pose.id,
            }), user=user, db=db)
            self.assertFalse(response["material_style"]["created"])
            self.assertEqual(response["material_style"]["name"], "Front - models reference - backgrounds reference - poses reference")
            main.delete_user_template_prompt(preset["id"], user=user, db=db)
            db.delete(model)
            db.commit()
            with self.assertRaisesRegex(HTTPException, "人模参考图已不可用"):
                main.create_task(PodTaskCreate(**payload, second_stage={"prompt": "场景", **references}), user=user, db=db)
            self.assertEqual(response["total"], len(prints))
            for created, print_url in zip(response["items"], prints, strict=True):
                task = db.get(PodTask, created["id"])
                self.assertEqual(task.parameters["print_urls"], [print_url])
                snapshot = task.parameters["second_stage"]
                self.assertEqual(snapshot["prompt"], "街拍效果")
                self.assertEqual([ref["library"] for ref in snapshot["references"]], ["models", "backgrounds", "poses"])
                self.assertEqual(snapshot["references"][0]["url"], "https://img.example/1/models.png")
                summary = main.serialize_task_view(task, user.name, "M05L", user, include_details=False)
                self.assertEqual(summary["generation_stage"], "fit")
                self.assertNotIn("second_stage", summary["parameters"])
                task.status = TaskStatus.FAILED
                db.commit()
                retried = main.retry_task(task.id, user=user, db=db)
                self.assertEqual(retried["provider"], "grsai-nano-banana-3")
                self.assertEqual(retried["provider_model"], "nano-banana-3")
                self.assertEqual(retried["parameters"]["second_stage"], snapshot)
                self.assertEqual(retried["parameters"]["style_id"], response["material_style"]["id"])

    def test_failed_task_insert_rolls_back_new_combination(self):
        from sqlalchemy import event
        from app.models import CreativeMaterialFolder, CreativeMaterialImage, MaterialStyle
        from tests.image_file_helpers import index_urls

        with self.session_factory() as db:
            files = index_urls(db, 1, [db.get(UserTemplateWhiteImage, 1).image_url,
                                       "https://img.example/print.png", "https://img.example/pose.png"])
            folder = CreativeMaterialFolder(company_id=1, library="poses", depth=2, name="Poses")
            db.add(folder)
            db.flush()
            pose = CreativeMaterialImage(company_id=1, folder_id=folder.id, image_file_id=files[2].id,
                                         name="Pose", created_by=1)
            db.add(pose)
            db.flush()
            payload = PodTaskCreate(template_id=1, white_image_id=1, creative_requirement="贴合",
                                    print_urls=[files[1].url], second_stage={"prompt": "街拍", "pose_image_id": pose.id})
            db.commit()

        def fail_task_insert(_mapper, _connection, _task):
            raise RuntimeError("模拟任务写入失败")

        event.listen(PodTask, "before_insert", fail_task_insert)
        try:
            with self.assertRaisesRegex(RuntimeError, "模拟任务写入失败"), self.session_factory() as db:
                main.create_task(payload, user=db.get(User, 1), db=db)
        finally:
            event.remove(PodTask, "before_insert", fail_task_insert)
        with self.session_factory() as db:
            self.assertEqual(db.scalar(select(func.count(MaterialStyle.id))), 0)
            self.assertEqual(db.scalar(select(func.count(PodTask.id))), 0)

    def test_creative_inputs_accept_registered_content_urls_and_reject_unregistered_or_foreign(self):
        from tests.image_file_helpers import index_urls
        url = "https://img.example/images/company/1/saved.png"
        with self.session_factory() as db:
            index_urls(db, 1, [db.get(UserTemplateWhiteImage, 1).image_url, url])
            index_urls(db, 2, ["https://img.example/images/company/2/foreign.png"])
            user = db.get(User, 1)
            response = main.create_task(PodTaskCreate(template_id=1, white_image_id=1,
                provider="grsai", creative_requirement="test", print_urls=[url, url]), user=user, db=db)
            self.assertEqual(response["total"], 1)
            task = db.scalar(select(PodTask))
            self.assertEqual(task.parameters["print_urls"], [url])
            for invalid in ("https://img.example/creative/company/1/unverified.png",
                    "https://img.example/images/company/2/foreign.png"):
                with self.subTest(url=invalid), self.assertRaisesRegex(Exception, "图片上传接口保存"):
                    main.create_task(PodTaskCreate(template_id=1, white_image_id=1, provider="grsai",
                        creative_requirement="test", print_urls=[invalid]), user=user, db=db)

    def test_creative_assignment_tracks_only_adopted_skus_and_filters_linked_tasks(self):
        from app.creative_materials import FolderCreate, create_folder, delete_folder
        from app.creative_tasks import (CreativeTaskCreate, claim_creative_task, create_creative_task,
                                        creative_task_options, list_creative_tasks)
        from app.models import CreativeMaterialImage
        from tests.image_file_helpers import index_urls

        legacy_task_id = self.add_task()
        print_urls = [f"https://img.example/creative/{index}.png" for index in range(3)]
        with self.session_factory() as db:
            db.execute(text("PRAGMA foreign_keys=ON"))
            member, admin, other = [db.get(User, uid) for uid in (1, 2, 3)]
            root = create_folder(FolderCreate(name="主题"), admin, db)["id"]
            branch = create_folder(FolderCreate(name="中类", parent_id=root), admin, db)["id"]
            folder = create_folder(FolderCreate(name="印花", parent_id=branch), admin, db)["id"]
            alternate = create_folder(FolderCreate(name="其他", parent_id=branch), admin, db)["id"]
            assignment = create_creative_task(CreativeTaskCreate(folder_id=folder, name="印花验收", target_count=1), admin, db)["id"]
            claim_creative_task(assignment, member, db)
            index_urls(db, 1, [db.get(UserTemplateWhiteImage, 1).image_url])
            images = [CreativeMaterialImage(company_id=1, folder_id=folder, image_file_id=image_file.id,
                                             name="印花图", created_by=2)
                      for image_file in index_urls(db, 1, print_urls)]
            db.add_all(images)
            db.commit()
            payload = PodTaskCreate(template_id=1, white_image_id=1, provider="grsai", creative_requirement="test",
                                    print_urls=print_urls, creative_task_id=assignment,
                                    creative_material_image_ids=[image.id for image in images])
            images[-1].folder_id = alternate
            db.commit()
            with self.assertRaisesRegex(HTTPException, "重新选择本批全部印花素材"):
                main.create_task(payload, user=member, db=db)
            images[-1].folder_id = folder
            db.commit()
            with self.assertRaisesRegex(HTTPException, "重新选择本批全部印花素材"):
                main.create_task(payload.model_copy(update={"creative_material_image_ids": [images[0].id]}),
                                 user=member, db=db)
            created = main.create_task(payload, user=member, db=db)["items"]
            self.assertEqual([item["creative_task_id"] for item in created], [assignment, assignment])
            first, second = [db.get(PodTask, item["id"]) for item in created]
            first.status = TaskStatus.FAILED
            db.commit()
            main.retry_task(first.id, user=member, db=db)
            self.assertEqual(first.creative_task_id, assignment)

            filtered = main.list_tasks(page=1, page_size=1, template_id=1, creative_task_id=assignment, user=member, db=db)
            self.assertEqual((filtered["total"], filtered["items"][0]["id"]), (2, second.id))
            self.assertEqual(filtered["items"][0]["creative_task"], {"id": assignment, "name": "印花验收", "folder_path": "主题 / 中类 / 印花"})
            self.assertEqual(main.list_tasks(page=1, page_size=20, creative_task_id=assignment, user=other, db=db)["total"], 0)
            self.assertIsNone(main.get_task_detail(legacy_task_id, user=member, db=db)["creative_task_id"])

            first.status = second.status = TaskStatus.AWAITING_SELECTION
            first.result_urls = ["https://img.example/result-one.png"]
            second.result_urls = ["https://img.example/result-one.png", "https://img.example/result-two.png"]
            db.commit()
            main.claim_task_materials(first.id, ClaimMaterials(request_key="no-selection", result_urls=[]), member, db)
            self.assertEqual(list_creative_tasks(user=admin, db=db)["items"][0]["adopted_count"], 0)
            adopt = ClaimMaterials(request_key="first-selection", result_urls=first.result_urls)
            main.claim_task_materials(first.id, adopt, member, db)
            main.claim_task_materials(first.id, adopt, member, db)
            view = list_creative_tasks(user=admin, db=db)["items"][0]
            self.assertEqual((view["status"], view["adopted_count"]), ("completed", 1))
            self.assertFalse(list_creative_tasks(user=member, db=db)["items"][0]["can_continue"])
            completed = list_creative_tasks(claimant_id=member.id, status="completed", user=admin, db=db)
            self.assertEqual((completed["total"], completed["items"][0]["id"]), (1, assignment))
            self.assertEqual(list_creative_tasks(status="in_progress", user=admin, db=db)["total"], 0)
            self.assertEqual(creative_task_options(folder_id=folder, user=member, db=db)["items"], [])
            self.assertEqual(creative_task_options(user=member, db=db)["items"][0]["id"], assignment)
            with self.assertRaisesRegex(HTTPException, "创作任务已完成"):
                main.create_task(payload, user=member, db=db)
            result = main.claim_task_materials(second.id, ClaimMaterials(request_key="second-selection",
                                               result_urls=second.result_urls), member, db)
            self.assertEqual((result["claimed"], result["duplicates"]), (1, 1))
            for asset in db.scalars(select(MaterialAsset)).all():
                db.delete(asset)
            for image in images:
                db.delete(image)
            db.commit()
            replay = main.claim_task_materials(first.id, adopt, member, db)
            self.assertTrue(replay["items"][0]["replayed"])
            self.assertEqual(db.scalar(select(func.count(MaterialAsset.id))), 0)
            delete_folder(folder, admin, db)
            view = list_creative_tasks(user=admin, db=db)["items"][0]
            self.assertEqual((view["status"], view["adopted_count"], view["folder_id"], view["folder_path"]),
                             ("completed", 2, None, "主题 / 中类 / 印花"))

    def test_submit_retries_twice_with_same_idempotency_key(self) -> None:
        task_id = self.add_task()
        requests = []

        async def submit(_, request, api_key):
            requests.append(request)
            self.assertEqual(api_key, "member-key")
            if len(requests) < 3:
                raise ProviderError("temporary")
            return {"id": "provider-1"}, "", {}

        with patch.object(task_jobs, "get_db", self.fake_get_db), patch.object(task_jobs, "queue_interval", return_value=1), patch.object(task_jobs, "submit_async_generation", side_effect=submit):
            sleep = AsyncMock()
            asyncio.run(task_jobs.process_submission_task(task_id, sleep=sleep))
        with self.session_factory() as db:
            task = db.get(PodTask, task_id)
            self.assertEqual(task.status, TaskStatus.RUNNING)
            self.assertEqual(task.submit_attempts, 3)
            self.assertEqual(task.provider_task_id, "provider-1")
        self.assertEqual([request.idempotency_key for request in requests], [f"haitoro-task-{task_id}"] * 3)
        self.assertEqual(sleep.await_count, 2)

    def test_member_credential_status_and_update_never_return_secret(self) -> None:
        with self.session_factory() as db:
            admin = db.get(User, 2)
            rows = main.list_members(user=admin, db=db)
            member_row = next(row for row in rows if row["id"] == 1)
            response = main.update_member_ai_provider_credential(
                1, "grsai", AIProviderCredentialUpdate(api_key="replacement-key"), user=admin, db=db,
            )
            stored = db.scalar(select(UserAIProviderCredential).where(UserAIProviderCredential.user_id == 1))
        self.assertTrue(member_row["ai_provider_credentials"]["grsai"])
        self.assertEqual(member_row["ai_provider_credential_previews"]["grsai"], "mem...ey")
        self.assertNotIn("member-key", str(member_row))
        self.assertEqual(response, {"member_id": 1, "provider": "grsai", "configured": True})
        self.assertNotIn("replacement-key", stored.secret_encrypted)

    def test_api_key_preview_keeps_only_prefix_and_suffix(self) -> None:
        self.assertEqual(main.mask_api_key("sk-a08-example-secret-71465"), "sk-a08...71465")

    def test_available_providers_include_current_users_credential_status_without_secret(self) -> None:
        with self.session_factory() as db:
            member_rows = main.list_available_ai_providers(user=db.get(User, 1), db=db)
            admin_rows = main.list_available_ai_providers(user=db.get(User, 2), db=db)

        self.assertTrue(all(row["credential_configured"] for row in member_rows))
        self.assertTrue(all(not row["credential_configured"] for row in admin_rows))
        self.assertTrue(all(row["credential_provider"] == "grsai" for row in member_rows))
        self.assertTrue(all("api_key" not in row and "secret_encrypted" not in row for row in member_rows))

    def test_task_creation_requires_its_creators_credential(self) -> None:
        payload = PodTaskCreate(
            template_id=1, white_image_id=1, provider="grsai", creative_requirement="test",
            print_urls=["https://img.example/creative/1.png"],
        )
        with self.session_factory() as db, patch.object(main, "registered_image_url", return_value=True):
            credential = db.scalar(select(UserAIProviderCredential).where(UserAIProviderCredential.user_id == 1))
            db.delete(credential); db.commit()
            with self.assertRaisesRegex(Exception, "个人 Grsai .*平台密钥"):
                main.create_task(payload, user=db.get(User, 1), db=db)

    def test_task_snapshots_and_worker_uses_selected_white_image(self) -> None:
        payload = PodTaskCreate(
            template_id=1, white_image_id=1, provider="grsai", creative_requirement="test",
            print_urls=["https://img.example/creative/1.png"],
        )
        with self.session_factory() as db, patch.object(main, "registered_image_url", return_value=True):
            response = main.create_task(payload, user=db.get(User, 1), db=db)
            task = db.get(PodTask, response["items"][0]["id"])
            request = task_jobs._request_for(task, db.get(ProductTemplate, 1))
        self.assertEqual(task.parameters["white_image_name"], "Front")
        self.assertEqual(request.template_url, "https://img.example/template-white/1.png")

    def test_member_can_use_shared_image_without_impersonating_owner(self) -> None:
        with self.session_factory() as db:
            other_image = UserTemplateWhiteImage(
                company_id=1, user_id=3, template_id=1, name="Other Front",
                image_url="https://img.example/template-white/other.png",
            )
            db.add(other_image); db.commit(); db.refresh(other_image)
            payload = PodTaskCreate(
                template_id=1, white_image_id=other_image.id, provider="grsai", creative_requirement="test",
                print_urls=["https://img.example/creative/1.png"],
            )
            with patch.object(main, "registered_image_url", return_value=True):
                task = main.create_task(payload, user=db.get(User, 1), db=db)["items"][0]
                self.assertEqual(task["created_by"], 1)
                self.assertEqual(task["parameters"]["white_image_id"], other_image.id)
            with self.assertRaisesRegex(Exception, "只能管理自己"):
                main.list_user_template_resources(template_id=1, user_id=3, user=db.get(User, 1), db=db)

    def test_resource_management_can_list_all_templates_without_ai_selection(self) -> None:
        with self.session_factory() as db:
            db.add_all([
                ProductTemplate(id=2, company_id=1, name="M06L", cover_url="https://img.example/template-2.png"),
                UserTemplateWhiteImage(id=2, company_id=1, user_id=1, template_id=2, name="Back", image_url="https://img.example/template-white/2.png"),
                UserTemplatePrompt(company_id=1, user_id=1, template_id=2, name="Soft", content="soft fabric"),
            ])
            db.commit()
            user = db.get(User, 1)
            all_resources = main.list_user_template_resources(user=user, db=db)
            filtered_resources = main.list_user_template_resources(template_id=1, user=user, db=db)

        self.assertEqual({item["template_id"] for item in all_resources["white_images"]}, {1, 2})
        self.assertEqual([item["template_id"] for item in all_resources["prompts"]], [2])
        self.assertEqual([item["template_id"] for item in filtered_resources["white_images"]], [1])
        self.assertEqual(filtered_resources["prompts"], [])

    def test_admin_can_manage_member_prompt_and_other_member_sees_redacted_task(self) -> None:
        with self.session_factory() as db:
            admin = db.get(User, 2)
            created = main.create_user_template_prompt(
                UserTemplatePromptCreate(template_id=1, user_id=1, name="Natural", content="private prompt"),
                user=admin, db=db,
            )
            managed = main.list_user_template_resources(template_id=1, user_id=1, user=admin, db=db)
            self.assertEqual(managed["prompts"][0]["id"], created["id"])
            task = PodTask(
                company_id=1, template_id=1, created_by=1, status=TaskStatus.QUEUED,
                parameters={"ratio":"1:1","quality":"1K","creative_requirement":"private prompt","white_image_id":1,"white_image_name":"Front","white_image_url":"https://img.example/template-white/1.png","print_urls":["https://img.example/print.png"]},
                result_urls=[], result_map=[], provider="grsai", provider_model="nano",
            )
            db.add(task); db.commit(); db.refresh(task)
            hidden = main.serialize_task_view(task, "Operator", "Template", db.get(User, 3), include_details=True)
            visible = main.serialize_task_view(task, "Operator", "Template", admin, include_details=True)
        self.assertTrue(hidden["parameters"]["private_creative_configuration"])
        self.assertNotIn("white_image_url", hidden["parameters"])
        self.assertIsNone(hidden["parameters"]["creative_requirement"])
        self.assertEqual(visible["parameters"]["creative_requirement"], "private prompt")

    def test_nano_banana_3_async_print_task(self) -> None:
        provider = "grsai-nano-banana-3"
        with self.session_factory() as db, patch.object(main, "registered_image_url", return_value=True):
            main.initialize_system_defaults(db)
            user = db.get(User, 1)
            options = main.list_available_ai_providers(user=user, db=db)
            self.assertTrue(next(row for row in options if row["provider"] == provider)["credential_configured"])
            payload = PodTaskCreate(template_id=1, white_image_id=1, provider=provider, ratio="1:1",
                                    creative_requirement="贴合", print_urls=["https://img.example/creative/1.png"])
            item = main.create_task(payload, user=user, db=db)["items"][0]
            task = db.get(PodTask, item["id"])
            view = main.serialize_task_view(task, user.name, "M05L", user, include_details=True)
            self.assertEqual(view["provider"], "grsai")
            self.assertEqual(view["provider_key"], provider)
            key = task_jobs._task_api_key(db, task)
            self.assertEqual(key, "member-key")
            request = task_jobs._request_for(task, db.get(ProductTemplate, 1))
        client = AsyncMock()
        client.post.return_value = httpx.Response(200, json={"id": "job"})
        with patch("app.ai_providers.httpx.AsyncClient") as factory:
            factory.return_value.__aenter__.return_value = client
            result, _, _ = asyncio.run(submit_async_generation(provider, request, key))
        body = client.post.call_args.kwargs["json"]
        self.assertEqual(body["model"], "nano-banana-3")
        self.assertEqual(body["images"], [request.template_url, *payload.print_urls])
        self.assertEqual((body["aspectRatio"], body["imageSize"], body["replyType"]), ("1:1", "1K", "async"))
        url = "https://img.example/result.png"
        client.get.return_value = httpx.Response(200, json={"status": "succeeded", "results": [{"url": url}]})
        self.assertEqual(asyncio.run(poll_async_generation(provider, result["id"], key, client=client)), [url])

    def test_gpt_image_2_print_task_uses_shared_credential_and_1k_square(self) -> None:
        payload = PodTaskCreate(
            template_id=1, white_image_id=1, provider="grsai-gpt-image-2", quality="2K", ratio="3:4", creative_requirement="test",
            print_urls=["https://img.example/creative/1.png"],
        )
        with self.session_factory() as db, patch.object(main, "registered_image_url", return_value=True):
            response = main.create_task(payload, user=db.get(User, 1), db=db)
            task = db.get(PodTask, response["items"][0]["id"])
        self.assertEqual(task.provider, "grsai-gpt-image-2")
        self.assertEqual(task.provider_model, "gpt-image-2")
        self.assertEqual(task.parameters["quality"], "1K")
        self.assertEqual(task.parameters["ratio"], "1:1")

    def test_print_task_forces_1k_for_other_models_and_keeps_ratio(self) -> None:
        payload = PodTaskCreate(
            template_id=1, white_image_id=1, provider="grsai", quality="2K", ratio="3:4",
            creative_requirement="test", print_urls=["https://img.example/creative/1.png"],
        )
        with self.session_factory() as db, patch.object(main, "registered_image_url", return_value=True):
            response = main.create_task(payload, user=db.get(User, 1), db=db)
            task = db.get(PodTask, response["items"][0]["id"])
        self.assertEqual(task.parameters["quality"], "1K")
        self.assertEqual(task.parameters["ratio"], "3:4")

    def test_legacy_gpt_image_2_requests_use_1k_square_for_all_task_types(self) -> None:
        for task_type in ("sku_image", "carousel", "main_image"):
            with self.subTest(task_type=task_type):
                task = PodTask(
                    id=123, company_id=1, task_type=task_type, provider_model="gpt-image-2",
                    parameters={"task_type": task_type, "quality": "auto", "ratio": "3:4",
                                "creative_requirement": "保持版型", "white_image_url": "https://img.example/white.png",
                                "reference_urls": ["https://img.example/sku.png"], "print_urls": []},
                )
                request = task_jobs._request_for(task, ProductTemplate(name="M05L"))
                self.assertEqual(request.quality, "1K")
                self.assertEqual(request.ratio, "1:1")
                self.assertTrue(request.prompt.endswith("比例 1:1，清晰度 1K。"))
                self.assertEqual(task.parameters["quality"], "auto")

    def test_single_and_batch_draft_image_tasks_use_1k_and_model_ratio(self) -> None:
        from app.schemas import BatchCarouselTaskCreate

        with self.session_factory() as db:
            main.initialize_system_defaults(db)
        for provider in ("grsai", "grsai-gpt-image-2", "grsai-nano-banana-3"):
            for task_type in ("carousel", "main_image"):
                for batch in (False, True):
                    with self.subTest(provider=provider, task_type=task_type, batch=batch), self.session_factory() as db:
                        draft = ProductDraft(
                            company_id=1, template_id=1, title="T" * 25, created_by=1, updated_by=1,
                            workflow_stage="carousel_pending" if task_type == "carousel" else "main_image_pending",
                            image_urls=["https://img.example/sku.png"],
                            sku_items=[{"sku": "M05LAA000001", "image_url": "https://img.example/sku.png"}],
                        )
                        db.add(draft); db.commit(); db.refresh(draft)
                        options = {"provider": provider, "quality": "2K", "ratio": "3:4", "creative_requirement": "保持版型"}
                        if not batch:
                            result = main.create_draft_image_tasks(
                                draft.id, DraftImageTaskCreate(task_type=task_type, source_skus=["M05LAA000001"], **options),
                                user=db.get(User, 1), db=db,
                            )
                        elif task_type == "carousel":
                            result = main.create_batch_carousel_tasks(
                                BatchCarouselTaskCreate(drafts=[{"draft_id": draft.id, "source_skus": ["M05LAA000001"]}], **options),
                                user=db.get(User, 1), db=db,
                            )
                        else:
                            result = main.create_batch_main_image_tasks(
                                BatchMainImageTaskCreate(drafts=[{"draft_id": draft.id}], **options),
                                user=db.get(User, 1), db=db,
                            )
                        self.assertEqual(result["total"], 1)
                        task = db.scalar(select(PodTask).where(PodTask.draft_id == draft.id, PodTask.task_type == task_type))
                        ratio = "1:1" if provider == "grsai-gpt-image-2" else "3:4"
                        self.assertEqual(task.parameters["quality"], "1K")
                        self.assertEqual(task.parameters["ratio"], ratio)
                        request = task_jobs._request_for(task, db.get(ProductTemplate, 1))
                        self.assertTrue(request.prompt.endswith(f"比例 {ratio}，清晰度 1K。"))
                        client = AsyncMock()
                        client.post.return_value = httpx.Response(
                            200, request=httpx.Request("POST", "https://grsai.example/generate"), json={"id": "provider-1"},
                        )
                        asyncio.run(GrsaiProvider().submit(request, "test-key", Settings(grsai_base_url="https://grsai.example"), client))
                        payload = client.post.call_args.kwargs["json"]
                        if provider == "grsai-nano-banana-3":
                            self.assertEqual(payload["model"], "nano-banana-3")
                        if provider == "grsai-gpt-image-2":
                            self.assertEqual(payload["aspectRatio"], "1024x1024")
                            self.assertEqual(payload["quality"], "auto")
                            self.assertNotIn("imageSize", payload)
                        else:
                            self.assertEqual(payload["aspectRatio"], "3:4")
                            self.assertEqual(payload["imageSize"], "1K")

    def test_gpt_image_2_task_view_shows_grsai_platform_name(self) -> None:
        task_id = self.add_task()
        with self.session_factory() as db:
            task = db.get(PodTask, task_id)
            task.provider = "grsai-gpt-image-2"; task.provider_model = "gpt-image-2"
            db.commit()
            view = main.serialize_task_view(task, "Operator", "M05L", db.get(User, 1), include_details=False)
        self.assertEqual(view["provider"], "grsai")
        self.assertEqual(view["provider_key"], "grsai-gpt-image-2")

    def test_gpt_image_2_submit_payload_uses_async_auto_quality(self) -> None:
        request = task_jobs.GenerationRequest(
            model="gpt-image-2", prompt="test", template_url="https://img.example/template.png",
            print_urls=["https://img.example/print.png"], ratio="3:4", quality="auto",
            company_id=1, task_id=1, idempotency_key="task-1",
        )
        response = httpx.Response(200, request=httpx.Request("POST", "https://grsai.example/generate"), json={"id": "provider-1"})
        client = AsyncMock(); client.post.return_value = response
        asyncio.run(GrsaiProvider().submit(request, "test-key", Settings(grsai_base_url="https://grsai.example"), client))
        payload = client.post.call_args.kwargs["json"]
        self.assertEqual(payload, {
            "model": "gpt-image-2", "prompt": "test",
            "images": ["https://img.example/template.png", "https://img.example/print.png"],
            "aspectRatio": "1024x1024", "quality": "auto", "replyType": "async",
        })

    def test_three_submit_failures_are_terminal(self) -> None:
        task_id = self.add_task()
        with patch.object(task_jobs, "get_db", self.fake_get_db), patch.object(task_jobs, "queue_interval", return_value=1), patch.object(task_jobs, "submit_async_generation", new=AsyncMock(side_effect=ProviderError("offline"))):
            sleep = AsyncMock()
            asyncio.run(task_jobs.process_submission_task(task_id, sleep=sleep))
        with self.session_factory() as db:
            task = db.get(PodTask, task_id)
            self.assertEqual(task.status, TaskStatus.FAILED)
            self.assertEqual(task.submit_attempts, 3)
        self.assertEqual(sleep.await_count, 2)

    def test_result_pending_and_query_error_remain_running(self) -> None:
        task_id = self.add_task(status=TaskStatus.RUNNING, provider_task_id="provider-1")
        with patch.object(task_jobs, "get_db", self.fake_get_db), patch.object(task_jobs, "poll_async_generation", new=AsyncMock(return_value=None)):
            asyncio.run(task_jobs.process_result_task(task_id))
        with self.session_factory() as db:
            self.assertEqual(db.get(PodTask, task_id).status, TaskStatus.RUNNING)
        with patch.object(task_jobs, "get_db", self.fake_get_db), patch.object(task_jobs, "poll_async_generation", new=AsyncMock(side_effect=ProviderError("network"))):
            asyncio.run(task_jobs.process_result_task(task_id))
        with self.session_factory() as db:
            task = db.get(PodTask, task_id)
            self.assertEqual(task.status, TaskStatus.RUNNING)
            self.assertIn("下轮继续", task.failure_reason)

    def test_result_cycle_processes_snapshot_once_in_creation_order(self) -> None:
        first = self.add_task(status=TaskStatus.RUNNING, provider_task_id="provider-1")
        second = self.add_task(status=TaskStatus.RUNNING, provider_task_id="provider-2")
        visited = []

        async def visit(task_id):
            visited.append(task_id)

        with patch.object(task_jobs, "get_db", self.fake_get_db), patch.object(task_jobs, "process_result_task", side_effect=visit), patch.object(task_jobs, "queue_interval", return_value=5):
            sleep = AsyncMock()
            count = asyncio.run(task_jobs.run_cycle("result", sleep=sleep))
        self.assertEqual(count, 2)
        self.assertEqual(visited, [first, second])
        self.assertEqual(sleep.await_count, 2)

    def test_terminal_provider_failure_marks_task_failed(self) -> None:
        task_id = self.add_task(status=TaskStatus.RUNNING, provider_task_id="provider-1")
        with patch.object(task_jobs, "get_db", self.fake_get_db), patch.object(task_jobs, "poll_async_generation", new=AsyncMock(side_effect=ProviderTaskTerminalError("rejected"))):
            asyncio.run(task_jobs.process_result_task(task_id))
        with self.session_factory() as db:
            task = db.get(PodTask, task_id)
            self.assertEqual(task.status, TaskStatus.FAILED)
            self.assertEqual(task.provider_task_id, "provider-1")

    def test_grsai_failed_status_is_terminal(self) -> None:
        response = httpx.Response(200, request=httpx.Request("GET", "https://grsai.example/result"), json={"status": "failed", "error": "rejected"})
        client = AsyncMock(); client.get.return_value = response
        with self.assertRaises(ProviderTaskTerminalError):
            asyncio.run(GrsaiProvider().poll_once("provider-1", "test", Settings(), client))

    def test_grsai_expired_result_404_is_terminal(self) -> None:
        response = httpx.Response(404, request=httpx.Request("GET", "https://grsai.example/result"), json={"error": "result not exist, valid for 2 hours"})
        client = AsyncMock(); client.get.return_value = response
        with self.assertRaisesRegex(ProviderTaskTerminalError, "超过 2 小时有效期"):
            asyncio.run(GrsaiProvider().poll_once("provider-1", "test", Settings(), client))

    def test_grsai_other_404_remains_retryable(self) -> None:
        response = httpx.Response(404, request=httpx.Request("GET", "https://grsai.example/result"), json={"error": "temporary routing error"})
        client = AsyncMock(); client.get.return_value = response
        with self.assertRaises(ProviderError) as raised:
            asyncio.run(GrsaiProvider().poll_once("provider-1", "test", Settings(), client))
        self.assertNotIsInstance(raised.exception, ProviderTaskTerminalError)

    def test_grsai_invalid_json_logs_complete_raw_response(self) -> None:
        raw_body = "event: error\ndata: upstream returned HTML <bad gateway>\n"
        response = httpx.Response(
            200,
            request=httpx.Request("POST", "https://grsai.example/generate"),
            headers={"content-type": "text/event-stream"},
            text=raw_body,
        )

        with self.assertLogs("app.ai_providers", level="ERROR") as captured:
            with self.assertRaisesRegex(ProviderError, "无效的 JSON 响应"):
                GrsaiProvider._response_data(response)

        message = "\n".join(captured.output)
        self.assertIn("status_code=200", message)
        self.assertIn("content_type=text/event-stream", message)
        self.assertIn(repr(raw_body), message)

    def test_task_summary_omits_bulk_payload_and_has_no_batches(self) -> None:
        task_id = self.add_task()
        with self.session_factory() as db:
            task = db.get(PodTask, task_id)
            viewer = db.get(User, 1)
            summary = main.serialize_task_view(task, "Operator", "Template", viewer, include_details=False)
            detail = main.serialize_task_view(task, "Operator", "Template", viewer, include_details=True)
        self.assertNotIn("print_urls", summary["parameters"])
        self.assertNotIn("batches", summary)
        self.assertEqual(len(detail["parameters"]["print_urls"]), 1)

    def test_members_only_see_their_tasks_and_admin_can_filter_by_creator(self) -> None:
        own_task_id = self.add_task()
        with self.session_factory() as db:
            other_task = PodTask(
                company_id=1, template_id=1, created_by=3, status=TaskStatus.QUEUED,
                parameters={}, result_urls=[], result_map=[], provider="grsai", provider_model="nano",
            )
            db.add(other_task); db.commit(); db.refresh(other_task)

            member_page = main.list_tasks(page=1, page_size=20, creator_id=None, user=db.get(User, 1), db=db)
            admin_page = main.list_tasks(page=1, page_size=20, creator_id=3, user=db.get(User, 2), db=db)

            self.assertEqual([item["id"] for item in member_page["items"]], [own_task_id])
            self.assertEqual([item["id"] for item in admin_page["items"]], [other_task.id])
            self.assertFalse(main.can_access_task(other_task, db.get(User, 1)))
            self.assertTrue(main.can_access_task(other_task, db.get(User, 2)))

    def test_task_list_filters_by_status_and_created_time_range(self) -> None:
        older_id = self.add_task(status=TaskStatus.AWAITING_SELECTION)
        newer_id = self.add_task(status=TaskStatus.COMPLETED)
        with self.session_factory() as db:
            db.get(PodTask, older_id).created_at = datetime(2026, 9, 8, 1, 0)
            db.get(PodTask, newer_id).created_at = datetime(2026, 9, 9, 2, 30)
            db.commit()
            utc_plus_8 = timezone(timedelta(hours=8))
            result = main.list_tasks(
                page=1,
                page_size=20,
                creator_id=None,
                status=TaskStatus.COMPLETED,
                created_from=datetime(2026, 9, 9, 10, 0, tzinfo=utc_plus_8),
                created_to=datetime(2026, 9, 9, 11, 0, tzinfo=utc_plus_8),
                user=db.get(User, 1),
                db=db,
            )

            self.assertEqual([item["id"] for item in result["items"]], [newer_id])
            self.assertEqual(result["total"], 1)
            self.assertEqual(result["status_counts"], {"completed": 1})

            with self.assertRaisesRegex(HTTPException, "开始时间不能晚于结束时间"):
                main.list_tasks(
                    page=1, page_size=20, creator_id=None, status=None,
                    created_from=datetime(2026, 9, 10), created_to=datetime(2026, 9, 9),
                    user=db.get(User, 1), db=db,
                )

    def test_task_list_keeps_generation_and_image_processing_separate_and_active(self):
        generating_id = self.add_task(status=TaskStatus.RUNNING)
        processing_id = self.add_task(status=TaskStatus.PROCESSING_IMAGES)
        with self.session_factory() as db:
            user = db.get(User, 1)
            all_tasks = main.list_tasks(page=1, page_size=20, creator_id=None, user=user, db=db)
            self.assertEqual(all_tasks["status_counts"], {"running": 1, "processing_images": 1})
            self.assertEqual(all_tasks["active_count"], 2)
            for status, task_id in ((TaskStatus.RUNNING, generating_id), (TaskStatus.PROCESSING_IMAGES, processing_id)):
                with self.subTest(status=status):
                    page = main.list_tasks(page=1, page_size=20, creator_id=None, status=status, user=user, db=db)
                    self.assertEqual([(task["id"], task["status"]) for task in page["items"]], [(task_id, status.value)])
                    self.assertEqual(page["status_counts"], {status.value: 1})
                    self.assertEqual(page["active_count"], 1)
            detail = main.get_task_detail(processing_id, sku_query=None, user=user, db=db)
            self.assertEqual(detail["status"], "processing_images")

    def test_task_list_aggregates_once_per_scope_and_clamps_empty_and_last_pages(self):
        for status in (TaskStatus.QUEUED, TaskStatus.RUNNING, TaskStatus.COMPLETED, TaskStatus.FAILED):
            self.add_task(status=status)
        statements = []
        def capture(conn, cursor, statement, parameters, context, executemany):
            if 'count(' in statement.lower() and 'pod_tasks' in statement:
                statements.append(statement)
        with self.session_factory() as db:
            user = db.get(User, 1)
            event.listen(self.engine, 'before_cursor_execute', capture)
            try:
                result = main.list_tasks(page=999, page_size=3, creator_id=None, user=user, db=db)
            finally:
                event.remove(self.engine, 'before_cursor_execute', capture)
            self.assertEqual(len(statements), 2)
            self.assertEqual(result['total'], 4)
            self.assertEqual(result['page'], 2)
            self.assertEqual(len(result['items']), 1)
            self.assertEqual(result['active_count'], 2)
            self.assertEqual(result['status_counts'], {'queued': 1, 'running': 1, 'completed': 1, 'failed': 1})
            self.assertEqual(result['task_type_counts'], {'sku_image': 4, 'carousel': 0, 'main_image': 0})
            empty = main.list_tasks(page=999, page_size=3, creator_id=None, template_id=999, user=user, db=db)
            self.assertEqual((empty['total'], empty['active_count'], empty['page']), (0, 0, 1))
            self.assertEqual(empty['status_counts'], {})
            self.assertEqual(empty['items'], [])

    def test_sku_image_tasks_can_be_filtered_by_multiline_skus(self) -> None:
        matching_task_id = self.add_task(status=TaskStatus.COMPLETED)
        other_task_id = self.add_task(status=TaskStatus.COMPLETED)
        with self.session_factory() as db:
            db.add_all([
                MaterialAsset(company_id=1, source_task_id=matching_task_id, template_id=1, url="https://img.example/matching.png", name="matching", sku="M05L-AA-ABC123", claimed_by=1),
                MaterialAsset(company_id=1, source_task_id=other_task_id, template_id=1, url="https://img.example/other.png", name="other", sku="M05L-AA-DEF456", claimed_by=1),
            ])
            db.commit()
            result = main.list_tasks(
                page=1, page_size=20, task_type="sku_image", creator_id=None, status=None,
                sku_query=" M05L-AA-ABC123 \n\nMISSING-SKU\n",
                user=db.get(User, 1), db=db,
            )

        self.assertEqual([item["id"] for item in result["items"]], [matching_task_id])
        self.assertEqual(result["total"], 1)

    def test_task_template_filter_combines_with_skus_and_preserves_access_scope(self) -> None:
        matching_id = self.add_task(status=TaskStatus.COMPLETED)
        other_template_id = self.add_task(status=TaskStatus.COMPLETED)
        other_creator_id = self.add_task(status=TaskStatus.COMPLETED)
        other_company_id = self.add_task(status=TaskStatus.COMPLETED)
        queued_id = self.add_task()
        with self.session_factory() as db:
            db.add(ProductTemplate(id=2, company_id=1, name="Y1"))
            db.add(Company(id=2, name="Other Company"))
            db.get(PodTask, other_template_id).template_id = 2
            db.get(PodTask, other_creator_id).created_by = 3
            db.get(PodTask, other_company_id).company_id = 2
            db.add_all([
                MaterialAsset(company_id=1, source_task_id=matching_id, template_id=1, url="https://img.example/matching.png", name="matching", sku="MATCHING-SKU", claimed_by=1),
                MaterialAsset(company_id=1, source_task_id=other_template_id, template_id=2, url="https://img.example/other.png", name="other", sku="OTHER-SKU", claimed_by=1),
            ])
            db.commit()

            member = db.get(User, 1)
            filtered = main.list_tasks(page=1, page_size=1, creator_id=None, template_id=1, user=member, db=db)
            self.assertEqual(filtered["total"], 2)
            self.assertEqual([item["id"] for item in filtered["items"]], [queued_id])
            self.assertEqual(filtered["status_counts"], {"completed": 1, "queued": 1})
            self.assertEqual(filtered["active_count"], 1)
            second_page = main.list_tasks(page=2, page_size=1, creator_id=None, template_id=1, user=member, db=db)
            self.assertEqual([item["id"] for item in second_page["items"]], [matching_id])

            combined = main.list_tasks(
                page=1, page_size=20, creator_id=None, template_id=1, status=TaskStatus.COMPLETED,
                sku_query="MATCHING-SKU\nOTHER-SKU", user=member, db=db,
            )
            self.assertEqual([item["id"] for item in combined["items"]], [matching_id])
            unfiltered = main.list_tasks(page=1, page_size=20, creator_id=None, template_id=None, user=member, db=db)
            self.assertEqual(unfiltered["total"], 3)
            admin = main.list_tasks(page=1, page_size=20, creator_id=3, template_id=1, user=db.get(User, 2), db=db)
            self.assertEqual([item["id"] for item in admin["items"]], [other_creator_id])
            missing = main.list_tasks(page=1, page_size=20, creator_id=None, template_id=999, user=member, db=db)
            self.assertEqual(missing["total"], 0)

    def test_members_only_see_their_materials_and_template_update_route_is_removed(self) -> None:
        with self.session_factory() as db:
            own = MaterialAsset(company_id=1, template_id=1, url="https://img.example/own.png", name="own", claimed_by=1)
            own_newer = MaterialAsset(company_id=1, template_id=1, url="https://img.example/own-newer.png", name="own-newer", claimed_by=1)
            other = MaterialAsset(company_id=1, template_id=1, url="https://img.example/other.png", name="other", claimed_by=3)
            db.add_all([own, own_newer, other]); db.commit(); db.refresh(own); db.refresh(own_newer); db.refresh(other)

            member_assets = main.list_material_assets(page=2, page_size=1, creator_id=None, template_id=1, user=db.get(User, 1), db=db)
            admin_assets = main.list_material_assets(page=1, page_size=20, creator_id=3, template_id=None, user=db.get(User, 2), db=db)
            self.assertEqual([item["id"] for item in member_assets["items"]], [own.id])
            self.assertEqual(member_assets["total"], 2)
            self.assertEqual(member_assets["page"], 2)
            self.assertEqual([item["id"] for item in admin_assets["items"]], [other.id])
            self.assertEqual(admin_assets["items"][0]["created_by_name"], "Other")
            self.assertEqual(admin_assets["items"][0]["source_type"], "local_upload")
            self.assertEqual(admin_assets["total"], 1)

            route_paths = {route.path for route in main.app.routes}
            self.assertNotIn("/material-assets/template", route_paths)
            self.assertNotIn("/material-assets/download", route_paths)

    def test_template_name_is_normalized_for_sku_prefix(self) -> None:
        payload = TemplateCreate(name="y1", group_id=1)
        self.assertEqual(payload.name, "Y1")
        self.assertEqual(MaterialAsset.__table__.c.sku.type.length, 24)
        for invalid_name in ("中文", "M-05", "ABCDEF"):
            with self.assertRaises(Exception):
                TemplateCreate(name=invalid_name, group_id=1)

    def test_only_empty_company_template_groups_can_be_deleted(self) -> None:
        with self.session_factory() as db:
            empty_group = TemplateGroup(company_id=1, name="Empty")
            used_group = TemplateGroup(company_id=1, name="Used")
            db.add_all([empty_group, used_group]); db.commit(); db.refresh(empty_group); db.refresh(used_group)
            db.add(ProductTemplate(company_id=1, group_id=used_group.id, name="USED", cover_url="https://img.example/used.png"))
            db.commit()

            result = main.delete_template_group(empty_group.id, user=db.get(User, 2), db=db)
            self.assertEqual(result, {"id": empty_group.id})
            self.assertIsNone(db.get(TemplateGroup, empty_group.id))
            with self.assertRaisesRegex(HTTPException, "包含模板"):
                main.delete_template_group(used_group.id, user=db.get(User, 2), db=db)

    def test_material_sku_retries_database_collision(self) -> None:
        with self.session_factory() as db:
            db.add(MaterialAsset(
                company_id=1, template_id=1, url="https://img.example/existing.png",
                name="existing", sku="M05LAAAAAAAA", claimed_by=1,
            ))
            db.commit()
            with patch.object(main.secrets, "choice", side_effect=list("AAAAAABBBBBB")):
                asset = main.add_material_asset_with_sku(
                    db, template=db.get(ProductTemplate, 1), owner=db.get(User, 1), company_id=1,
                    source_task_id=None, url="https://img.example/new.png", name="new",
                )
                db.commit()
            self.assertEqual(asset.sku, "M05LAABBBBBB")

    def test_claimed_material_gets_permanent_sku_and_duplicate_claim_reuses_it(self) -> None:
        task_id = self.add_task(status=TaskStatus.AWAITING_SELECTION)
        result_url = "https://img.example/result.png"
        with self.session_factory() as db:
            task = db.get(PodTask, task_id)
            task.result_urls = [result_url]
            db.commit()
            payload = ClaimMaterials(request_key="review-test-key",result_urls=[result_url])
            first = main.claim_task_materials(task_id, payload, user=db.get(User, 1), db=db)
            asset = db.scalar(select(MaterialAsset).where(MaterialAsset.source_task_id == task_id))
            original_sku = asset.sku
            second = main.claim_task_materials(task_id, payload, user=db.get(User, 1), db=db)
            self.assertRegex(original_sku, r"^M05LAA[A-Z0-9]{6}$")
            self.assertEqual(first["claimed"], 1)
            self.assertEqual(second["claimed"], 1)
            self.assertEqual(asset.sku, original_sku)

    def test_empty_review_completes_task_without_material_validation(self) -> None:
        task_id = self.add_task(status=TaskStatus.AWAITING_SELECTION)
        with self.session_factory() as db:
            task = db.get(PodTask, task_id)
            task.result_urls = ["https://img.example/discarded.png"]
            db.get(User, 1).user_code = None
            db.commit()
            with patch.object(main, "validate_material_sku_source") as validate, patch.object(main, "add_material_asset_with_sku") as add:
                result = main.claim_task_materials(task_id, ClaimMaterials(request_key="review-test-key",result_urls=[]), user=db.get(User, 1), db=db)
                validate.assert_not_called()
                add.assert_not_called()
            db.refresh(task)
            self.assertEqual(result["claimed"], 0)
            self.assertEqual(task.status, TaskStatus.COMPLETED)
            self.assertIsNone(task.selected_result_url)
            self.assertEqual(task.result_urls, ["https://img.example/discarded.png"])
            self.assertEqual(db.scalar(select(func.count(MaterialAsset.id))), 0)

    def test_partial_review_and_empty_repeat_preserve_adopted_material(self) -> None:
        task_id = self.add_task(status=TaskStatus.AWAITING_SELECTION)
        adopted, discarded = "https://img.example/adopted.png", "https://img.example/discarded.png"
        with self.session_factory() as db:
            task = db.get(PodTask, task_id)
            task.result_urls = [adopted, discarded]
            db.commit()
            result = main.claim_task_materials(task_id, ClaimMaterials(request_key="review-test-key",result_urls=[adopted]), user=db.get(User, 1), db=db)
            self.assertEqual(result["claimed"], 1)
            self.assertEqual(task.status, TaskStatus.COMPLETED)
            self.assertEqual(task.selected_result_url, adopted)
            asset = db.scalar(select(MaterialAsset).where(MaterialAsset.source_task_id == task_id))
            original_sku = asset.sku
            main.claim_task_materials(task_id, ClaimMaterials(request_key="review-test-key",result_urls=[]), user=db.get(User, 1), db=db)
            db.refresh(task)
            assets = db.scalars(select(MaterialAsset).where(MaterialAsset.source_task_id == task_id)).all()
            self.assertEqual([(item.url, item.sku) for item in assets], [(adopted, original_sku)])
            self.assertEqual(task.selected_result_url, adopted)
            self.assertEqual(task.result_urls, [adopted, discarded])

    def test_review_rejects_foreign_images_unauthorized_users_and_unready_tasks(self) -> None:
        task_id = self.add_task(status=TaskStatus.AWAITING_SELECTION)
        with self.session_factory() as db:
            task = db.get(PodTask, task_id)
            task.result_urls = ["https://img.example/own.png"]
            db.commit()
            with self.assertRaises(HTTPException) as invalid:
                main.claim_task_materials(task_id, ClaimMaterials(request_key="review-test-key",result_urls=["https://img.example/foreign.png"]), user=db.get(User, 1), db=db)
            self.assertEqual(invalid.exception.status_code, 400)
            with self.assertRaises(HTTPException) as unauthorized:
                main.claim_task_materials(task_id, ClaimMaterials(request_key="review-test-key",result_urls=[]), user=db.get(User, 3), db=db)
            self.assertEqual(unauthorized.exception.status_code, 404)
            self.assertEqual(task.status, TaskStatus.AWAITING_SELECTION)
            task.status = TaskStatus.QUEUED
            db.commit()
            with self.assertRaises(HTTPException) as unready:
                main.claim_task_materials(task_id, ClaimMaterials(request_key="review-test-key",result_urls=[]), user=db.get(User, 1), db=db)
            self.assertEqual(unready.exception.status_code, 400)
            self.assertEqual(db.scalar(select(func.count(MaterialAsset.id))), 0)

    def test_material_draft_reuses_skus_and_rejects_legacy_assets(self) -> None:
        with self.session_factory() as db:
            current = MaterialAsset(company_id=1, template_id=1, url="https://img.example/current.png", name="current", sku="M05LAA123456", claimed_by=1)
            legacy = MaterialAsset(company_id=1, template_id=1, url="https://img.example/legacy.png", name="legacy", claimed_by=1)
            db.add_all([current, legacy]); db.commit(); db.refresh(current); db.refresh(legacy)
            payload = MaterialDraftCreate(template_id=1, material_asset_ids=[current.id], title="D" * 25)
            draft = main.create_draft_from_material_assets(payload, user=db.get(User, 1), db=db)
            self.assertEqual(draft["sku_items"], [{"image_url": current.url, "size": None, "sku": current.sku}])
            self.assertEqual(draft["status"], "pending_publish")
            self.assertEqual(draft["workflow_stage"], "pending")
            self.assertEqual(db.get(MaterialAsset, current.id).usage_status, "used")
            self.assertIsNone(draft["miaoshou_collect_box_id"])
            self.assertIsNone(draft["tiktok_collect_box_id"])
            with self.assertRaisesRegex(Exception, "无 SKU"):
                main.create_draft_from_material_assets(
                    MaterialDraftCreate(template_id=1, material_asset_ids=[legacy.id], title="L" * 25),
                    user=db.get(User, 1), db=db,
                )

    def test_material_usage_filter_and_batch_draft_creation_are_atomic(self) -> None:
        with self.session_factory() as db:
            assets = [MaterialAsset(company_id=1, template_id=1, url=f"https://img.example/{index}.png", name=str(index), sku=f"M05LAA{index:06d}", claimed_by=1) for index in range(10)]
            db.add_all(assets); db.commit()
            for asset in assets: db.refresh(asset)
            payload = MaterialDraftBatchCreate(template_id=1, groups=[
                {"material_asset_ids": [asset.id for asset in assets[:5]], "title": "A" * 25},
                {"material_asset_ids": [asset.id for asset in assets[5:10]], "title": "B" * 25},
            ])
            result = main.create_drafts_from_material_assets_batch(payload, user=db.get(User, 1), db=db)
            self.assertEqual(result["total"], 2)
            self.assertEqual([item["sku"] for item in result["drafts"][0]["sku_items"]], [asset.sku for asset in assets[:5]])
            self.assertTrue(all(db.get(MaterialAsset, asset.id).usage_status == "used" for asset in assets))
            self.assertEqual(main.list_material_assets(page=1, page_size=20, creator_id=None, template_id=1, usage_status="unused", user=db.get(User, 1), db=db)["total"], 0)
            self.assertEqual(main.list_material_assets(page=1, page_size=20, creator_id=None, template_id=1, usage_status="used", user=db.get(User, 1), db=db)["total"], 10)

            reused = MaterialDraftBatchCreate(template_id=1, groups=[{"material_asset_ids": [asset.id for asset in assets[:5]], "title": "C" * 25}])
            reuse_result = main.create_drafts_from_material_assets_batch(reused, user=db.get(User, 1), db=db)
            self.assertEqual(reuse_result["total"], 1)
            self.assertEqual([item["sku"] for item in reuse_result["drafts"][0]["sku_items"]], [asset.sku for asset in assets[:5]])
            self.assertEqual(db.scalar(select(func.count()).select_from(ProductDraft)), 3)

    def test_pending_drafts_can_be_dispatched_to_each_workflow_stage(self) -> None:
        with self.session_factory() as db:
            drafts = [
                ProductDraft(company_id=1, template_id=1, title=letter * 25, image_urls=[], sku_items=[], created_by=1, updated_by=1)
                for letter in ("A", "B", "C", "D")
            ]
            db.add_all(drafts); db.commit()
            for draft in drafts:
                db.refresh(draft)

            targets = ("carousel_pending", "main_image_pending", "ready_to_publish")
            for draft, target in zip(drafts, targets):
                result = main.dispatch_drafts(
                    DraftDispatchInput(draft_ids=[draft.id], target_stage=target),
                    user=db.get(User, 1), db=db,
                )
                self.assertEqual(result, {"total": 1, "target_stage": target})
                self.assertEqual(db.get(ProductDraft, draft.id).workflow_stage, target)

            with self.assertRaisesRegex(HTTPException, "只能分发待处理"):
                main.dispatch_drafts(
                    DraftDispatchInput(draft_ids=[drafts[0].id, drafts[3].id], target_stage="carousel_pending"),
                    user=db.get(User, 1), db=db,
                )
            self.assertEqual(db.get(ProductDraft, drafts[3].id).workflow_stage, "pending")

            pending_page = main.list_drafts(
                shop_id=None, creator_id=None, tab="pending", user=db.get(User, 1), db=db,
            )
            self.assertEqual([item["id"] for item in pending_page["items"]], [drafts[3].id])

    def test_draft_title_requires_25_to_255_trimmed_characters(self) -> None:
        with self.assertRaisesRegex(ValueError, "at least 25 characters"):
            MaterialDraftCreate(template_id=1, material_asset_ids=[1], title="短标题")
        with self.assertRaisesRegex(ValueError, "at most 255 characters"):
            DraftUpdate(title="T" * 256, product_description=None)
        payload = DraftUpdate(title=f"  {'T' * 25}  ", product_description=None)
        self.assertEqual(payload.title, "T" * 25)

    def test_tiktok_claim_persists_miaoshou_id_before_claiming(self) -> None:
        with self.session_factory() as db:
            draft = ProductDraft(
                company_id=1, template_id=1, title="T" * 25,
                image_urls=["https://img.example/product.png"],
                sku_items=[{"image_url": "https://img.example/product.png", "size": None, "sku": "M05LAA123456"}],
                workflow_stage="ready_to_publish",
                created_by=1, updated_by=1,
            )
            db.add(draft); db.commit(); db.refresh(draft)

            async def create_common(current_draft, _company, _template):
                current_draft.miaoshou_collect_box_id = "123"
                return "123"

            async def fail_claim(current_draft, _company):
                with self.session_factory() as other_db:
                    persisted = other_db.get(ProductDraft, current_draft.id)
                    self.assertEqual(persisted.miaoshou_collect_box_id, "123")
                    self.assertEqual(persisted.status, "published_to_miaoshou")
                    self.assertEqual(persisted.workflow_stage, "ready_to_publish")
                raise HTTPException(502, "认领失败")

            with patch.object(main, "create_common_collect_box_detail", side_effect=create_common), patch.object(main, "claim_common_collect_box_to_tiktok", side_effect=fail_claim):
                with self.assertRaisesRegex(HTTPException, "认领失败"):
                    asyncio.run(main.claim_draft_to_tiktok(draft.id, DraftMiaoshouPublishInput(shop_id=1), user=db.get(User, 1), db=db))

            db.refresh(draft)
            self.assertEqual(draft.workflow_stage, "ready_to_publish")
            self.assertIsNone(draft.tiktok_collect_box_id)

    def test_tiktok_claim_marks_published_only_after_claim_succeeds(self) -> None:
        with self.session_factory() as db:
            draft = ProductDraft(
                company_id=1, template_id=1, title="T" * 25,
                image_urls=["https://img.example/product.png"],
                sku_items=[{"image_url": "https://img.example/product.png", "size": None, "sku": "M05LAA123456"}],
                workflow_stage="ready_to_publish", created_by=1, updated_by=1,
            )
            db.add(draft); db.commit(); db.refresh(draft)

            async def create_common(current_draft, _company, _template):
                current_draft.miaoshou_collect_box_id = "123"
                return "123"

            async def claim_tiktok(current_draft, _company):
                self.assertEqual(current_draft.workflow_stage, "ready_to_publish")
                current_draft.tiktok_collect_box_id = "456"
                return "456"

            with patch.object(main, "create_common_collect_box_detail", side_effect=create_common), patch.object(main, "claim_common_collect_box_to_tiktok", side_effect=claim_tiktok), patch.object(main, "assign_tiktok_collect_box_to_shop") as assign_shop:
                result = asyncio.run(main.claim_draft_to_tiktok(draft.id, DraftMiaoshouPublishInput(shop_id=1), user=db.get(User, 1), db=db))
                assign_shop.assert_awaited_once()

            db.refresh(draft)
            self.assertEqual(result["tiktok_collect_box_detail_id"], "456")
            self.assertEqual(result["shop_id"], 1)
            self.assertEqual(draft.shop_id, 1)
            self.assertEqual(draft.status, "claimed_to_tiktok")
            self.assertEqual(draft.workflow_stage, "published")

    def test_task_draft_route_is_removed(self) -> None:
        route_paths = {route.path for route in main.app.routes}
        self.assertNotIn("/tasks/{task_id}/draft", route_paths)

    def test_members_only_see_and_modify_their_drafts(self) -> None:
        with self.session_factory() as db:
            own = ProductDraft(company_id=1, template_id=1, title="own", image_urls=[], sku_items=[], created_by=1, updated_by=1)
            other = ProductDraft(company_id=1, template_id=1, title="other", image_urls=[], sku_items=[], created_by=3, updated_by=3)
            db.add_all([own, other]); db.commit(); db.refresh(own); db.refresh(other)

            member_drafts = main.list_drafts(shop_id=None, creator_id=None, user=db.get(User, 1), db=db)
            admin_drafts = main.list_drafts(shop_id=None, creator_id=3, user=db.get(User, 2), db=db)
            self.assertEqual([item["id"] for item in member_drafts["items"]], [own.id])
            self.assertEqual([item["id"] for item in admin_drafts["items"]], [other.id])
            self.assertEqual(admin_drafts["items"][0]["created_by_name"], "Other")
            self.assertFalse(main.can_access_draft(other, db.get(User, 1)))
            self.assertTrue(main.can_access_draft(other, db.get(User, 2)))

            with self.assertRaisesRegex(Exception, "商品草稿不存在"):
                main.update_draft(
                    other.id, DraftUpdate(title="Changed product draft title", product_description=None),
                    user=db.get(User, 1), db=db,
                )

    def test_draft_work_status_is_scoped_to_its_image_type(self) -> None:
        """轮播与首图任务必须分别决定各自阶段的列表状态。"""
        with self.session_factory() as db:
            active = ProductDraft(company_id=1, template_id=1, title="A" * 25, image_urls=[], sku_items=[], workflow_stage="carousel_pending", created_by=1, updated_by=1)
            untouched = ProductDraft(company_id=1, template_id=1, title="B" * 25, image_urls=[], sku_items=[], workflow_stage="carousel_pending", created_by=1, updated_by=1)
            carousel_failed = ProductDraft(company_id=1, template_id=1, title="C" * 25, image_urls=[], sku_items=[], workflow_stage="carousel_pending", created_by=1, updated_by=1)
            main_failed = ProductDraft(company_id=1, template_id=1, title="D" * 25, image_urls=[], sku_items=[], workflow_stage="main_image_pending", created_by=1, updated_by=1)
            db.add_all([active, untouched, carousel_failed, main_failed]); db.commit()
            db.refresh(active); db.refresh(untouched); db.refresh(carousel_failed); db.refresh(main_failed)
            db.add_all([
                PodTask(company_id=1, template_id=1, draft_id=active.id, created_by=1, task_type="carousel", status=TaskStatus.PROCESSING_IMAGES),
                PodTask(company_id=1, template_id=1, draft_id=active.id, created_by=1, task_type="carousel", status=TaskStatus.AWAITING_SELECTION),
                PodTask(company_id=1, template_id=1, draft_id=active.id, created_by=1, task_type="main_image", status=TaskStatus.AWAITING_SELECTION, parameters={"draft_id": active.id}, result_urls=["https://img.example/main.png"], result_map=[]),
                PodTask(company_id=1, template_id=1, draft_id=untouched.id, created_by=1, task_type="carousel", status=TaskStatus.FAILED, failure_ignored=True),
                PodTask(company_id=1, template_id=1, draft_id=carousel_failed.id, created_by=1, task_type="carousel", status=TaskStatus.FAILED, failure_reason="轮播图生成失败", parameters={"draft_id": carousel_failed.id}, result_urls=[], result_map=[]),
                PodTask(company_id=1, template_id=1, draft_id=carousel_failed.id, created_by=1, task_type="carousel", status=TaskStatus.QUEUED),
                PodTask(company_id=1, template_id=1, draft_id=main_failed.id, created_by=1, task_type="main_image", status=TaskStatus.FAILED, failure_reason="首图生成失败", parameters={"draft_id": main_failed.id}, result_urls=[], result_map=[]),
            ])
            db.commit()

            all_drafts = main.list_drafts(shop_id=None, creator_id=None, tab="carousel_pending", work_status="all", user=db.get(User, 1), db=db)
            unstarted = main.list_drafts(shop_id=None, creator_id=None, tab="carousel_pending", work_status="not_started", user=db.get(User, 1), db=db)
            carousel_failures = main.list_drafts(shop_id=None, creator_id=None, tab="carousel_pending", work_status="failed", user=db.get(User, 1), db=db)
            main_failures = main.list_drafts(shop_id=None, creator_id=None, tab="main_image_pending", work_status="failed", user=db.get(User, 1), db=db)

        active_view = next(item for item in all_drafts["items"] if item["id"] == active.id)
        self.assertEqual(active_view["carousel_task_summary"]["work_status"], "in_progress")
        self.assertEqual(active_view["main_image_task_summary"]["work_status"], "awaiting_review")
        self.assertEqual(all_drafts["work_status_counts"]["in_progress"], 1)
        self.assertEqual(all_drafts["work_status_counts"]["failed"], 1)
        self.assertEqual([item["id"] for item in unstarted["items"]], [untouched.id])
        self.assertEqual([item["id"] for item in carousel_failures["items"]], [carousel_failed.id])
        self.assertEqual([item["id"] for item in main_failures["items"]], [main_failed.id])

    def test_draft_list_paginates_before_reading_full_drafts_and_task_summaries(self):
        with self.session_factory.begin() as db:
            db.add_all([
                ProductDraft(id=1, company_id=1, created_by=1, title="失败一", workflow_stage="carousel_pending"),
                ProductDraft(id=2, company_id=1, created_by=1, title="失败二", workflow_stage="carousel_pending"),
                ProductDraft(id=3, company_id=1, created_by=1, title="待审核", workflow_stage="carousel_pending"),
                ProductDraft(id=4, company_id=1, created_by=1, title="历史阶段", workflow_stage="PUBLISHED", tiktok_collect_box_id=""),
                ProductDraft(id=5, company_id=1, created_by=1, title="已认领", workflow_stage="main_image_pending", tiktok_collect_box_id="tiktok-1"),
            ])
            db.add_all([
                PodTask(company_id=1, template_id=1, created_by=1, draft_id=identity, task_type="carousel",
                    status=TaskStatus.FAILED, failure_reason="1 张图片处理失败：内部详情")
                for identity in (1, 2)
            ])
            db.add_all([
                PodTask(company_id=1, template_id=1, created_by=1, draft_id=2, task_type="main_image", status=TaskStatus.COMPLETED),
                PodTask(company_id=1, template_id=1, created_by=1, draft_id=3, task_type="carousel", status=TaskStatus.AWAITING_SELECTION),
                PodTask(company_id=1, template_id=1, created_by=1, draft_id=3, task_type="CAROUSEL", status=TaskStatus.FAILED),
            ])

        statements = []
        draft_loads = []
        task_loads = []

        def capture(_conn, _cursor, statement, _params, _context, _executemany):
            statements.append(statement.lower())

        def draft_loaded(draft, _context):
            draft_loads.append(draft.id)

        def task_loaded(task, _context):
            task_loads.append(task.draft_id)

        event.listen(self.engine, "before_cursor_execute", capture)
        event.listen(ProductDraft, "load", draft_loaded)
        event.listen(PodTask, "load", task_loaded)
        try:
            with self.session_factory() as db:
                result = main.list_drafts(creator_id=None, tab="carousel_pending", work_status="failed",
                    page_size=1, user=db.get(User, 1), db=db)
        finally:
            event.remove(self.engine, "before_cursor_execute", capture)
            event.remove(ProductDraft, "load", draft_loaded)
            event.remove(PodTask, "load", task_loaded)

        self.assertEqual(draft_loads, [2])
        self.assertEqual(task_loads, [2, 2])
        self.assertEqual(result["total"], 2)
        self.assertEqual(result["tab_counts"], {
            "all": 5, "pending": 1, "carousel_pending": 3, "main_image_pending": 0, "ready_to_publish": 0, "published": 1,
        })
        self.assertEqual(result["work_status_counts"], {
            "all": 3, "not_started": 0, "in_progress": 0, "awaiting_review": 1, "failed": 2,
        })
        self.assertEqual([item["id"] for item in result["items"]], [2])
        self.assertEqual(result["items"][0]["carousel_task_summary"]["failure_reasons"], [main.PUBLIC_FAILURE])
        self.assertEqual(result["items"][0]["main_image_task_summary"]["completed"], 1)
        full_draft_queries = [sql for sql in statements if "product_drafts.sku_items" in sql]
        self.assertEqual(len(full_draft_queries), 1)
        self.assertIn("limit", full_draft_queries[0])
        self.assertFalse(any(f"pod_tasks.{name}" in sql for sql in statements
                             for name in ("parameters", "result_map", "result_urls", "storage_context")))

        with self.session_factory() as db:
            user = db.get(User, 1)
            second = main.list_drafts(creator_id=None, tab="carousel_pending", work_status="failed", page=2, page_size=1,
                user=user, db=db)
            empty = main.list_drafts(creator_id=None, tab="carousel_pending", work_status="failed", page=3, page_size=1,
                user=user, db=db)
        self.assertEqual([item["id"] for item in second["items"]], [1])
        self.assertEqual(empty, result | {"items": []})

    def test_batch_skip_carousel_advances_all_or_none(self) -> None:
        with self.session_factory() as db:
            first = ProductDraft(company_id=1, template_id=1, title="A" * 25, image_urls=[], sku_items=[], workflow_stage="carousel_pending", created_by=1, updated_by=1)
            second = ProductDraft(company_id=1, template_id=1, title="B" * 25, image_urls=[], sku_items=[], workflow_stage="carousel_pending", created_by=1, updated_by=1)
            already_advanced = ProductDraft(company_id=1, template_id=1, title="C" * 25, image_urls=[], sku_items=[], workflow_stage="main_image_pending", created_by=1, updated_by=1)
            untouched = ProductDraft(company_id=1, template_id=1, title="D" * 25, image_urls=[], sku_items=[], workflow_stage="carousel_pending", created_by=1, updated_by=1)
            db.add_all([first, second, already_advanced, untouched]); db.commit()
            db.refresh(first); db.refresh(second); db.refresh(already_advanced); db.refresh(untouched)

            result = main.batch_skip_draft_carousel(
                BatchCarouselSkipInput(draft_ids=[first.id, second.id]), user=db.get(User, 1), db=db,
            )
            self.assertEqual(result, {"total": 2})
            self.assertEqual(db.get(ProductDraft, first.id).workflow_stage, "main_image_pending")
            self.assertEqual(db.get(ProductDraft, second.id).workflow_stage, "main_image_pending")

            with self.assertRaisesRegex(HTTPException, "不在待制作轮播图阶段"):
                main.batch_skip_draft_carousel(
                    BatchCarouselSkipInput(draft_ids=[already_advanced.id, untouched.id]), user=db.get(User, 1), db=db,
                )
            self.assertEqual(db.get(ProductDraft, already_advanced.id).workflow_stage, "main_image_pending")
            self.assertEqual(db.get(ProductDraft, untouched.id).workflow_stage, "carousel_pending")

    def test_batch_skip_main_image_advances_all_or_none(self) -> None:
        with self.session_factory() as db:
            first = ProductDraft(company_id=1, template_id=1, title="A" * 25, image_urls=[], sku_items=[], workflow_stage="main_image_pending", created_by=1, updated_by=1)
            second = ProductDraft(company_id=1, template_id=1, title="B" * 25, image_urls=[], sku_items=[], workflow_stage="main_image_pending", created_by=1, updated_by=1)
            already_ready = ProductDraft(company_id=1, template_id=1, title="C" * 25, image_urls=[], sku_items=[], workflow_stage="ready_to_publish", created_by=1, updated_by=1)
            untouched = ProductDraft(company_id=1, template_id=1, title="D" * 25, image_urls=[], sku_items=[], workflow_stage="main_image_pending", created_by=1, updated_by=1)
            db.add_all([first, second, already_ready, untouched]); db.commit()
            db.refresh(first); db.refresh(second); db.refresh(already_ready); db.refresh(untouched)

            result = main.batch_skip_draft_main_image(
                BatchMainImageSkipInput(draft_ids=[first.id, second.id]), user=db.get(User, 1), db=db,
            )
            self.assertEqual(result, {"total": 2})
            self.assertEqual(db.get(ProductDraft, first.id).workflow_stage, "ready_to_publish")
            self.assertEqual(db.get(ProductDraft, second.id).workflow_stage, "ready_to_publish")

            with self.assertRaisesRegex(HTTPException, "不在待制作主图阶段"):
                main.batch_skip_draft_main_image(
                    BatchMainImageSkipInput(draft_ids=[already_ready.id, untouched.id]), user=db.get(User, 1), db=db,
                )
            self.assertEqual(db.get(ProductDraft, already_ready.id).workflow_stage, "ready_to_publish")
            self.assertEqual(db.get(ProductDraft, untouched.id).workflow_stage, "main_image_pending")

    def test_batch_create_main_image_tasks_supports_random_and_manual_references(self) -> None:
        with self.session_factory() as db:
            first = ProductDraft(company_id=1, template_id=1, title="A" * 25, image_urls=[], sku_items=[], carousel_items=[
                {"sku": "SKU1", "image_url": "https://img.example/carousel-1.png", "source_type": "carousel"},
                {"sku": "SKU2", "image_url": "https://img.example/carousel-2.png", "source_type": "carousel"},
            ], workflow_stage="main_image_pending", created_by=1, updated_by=1)
            second = ProductDraft(company_id=1, template_id=1, title="B" * 25, image_urls=[], sku_items=[], carousel_items=[
                {"sku": "SKU3", "image_url": "https://img.example/carousel-3.png", "source_type": "carousel"},
            ], workflow_stage="main_image_pending", created_by=1, updated_by=1)
            manual = ProductDraft(company_id=1, template_id=1, title="C" * 25, image_urls=[], sku_items=[], carousel_items=[
                {"sku": "SKU4", "image_url": "https://img.example/carousel-4.png", "source_type": "carousel"},
                {"sku": "SKU5", "image_url": "https://img.example/carousel-5.png", "source_type": "carousel"},
            ], workflow_stage="main_image_pending", created_by=1, updated_by=1)
            ignored_failure = ProductDraft(company_id=1, template_id=1, title="D" * 25, image_urls=[], sku_items=[], carousel_items=[
                {"sku": "SKU6", "image_url": "https://img.example/carousel-6.png", "source_type": "carousel"},
            ], workflow_stage="main_image_pending", created_by=1, updated_by=1)
            db.add_all([first, second, manual, ignored_failure]); db.commit()
            db.refresh(first); db.refresh(second); db.refresh(manual); db.refresh(ignored_failure)
            db.add(PodTask(company_id=1, template_id=1, draft_id=ignored_failure.id, created_by=1, task_type="main_image", status=TaskStatus.FAILED, failure_ignored=True, parameters={"draft_id": ignored_failure.id}, result_urls=[], result_map=[]))
            db.commit()

            random_result = main.create_batch_main_image_tasks(
                BatchMainImageTaskCreate(drafts=[{"draft_id": first.id}, {"draft_id": second.id}], reference_mode="random", provider="grsai", creative_requirement="制作首图"),
                user=db.get(User, 1), db=db,
            )
            manual_result = main.create_batch_main_image_tasks(
                BatchMainImageTaskCreate(drafts=[{"draft_id": manual.id, "reference_urls": ["https://img.example/carousel-5.png"]}], reference_mode="manual", provider="grsai", creative_requirement="制作首图"),
                user=db.get(User, 1), db=db,
            )
            retry_result = main.create_batch_main_image_tasks(
                BatchMainImageTaskCreate(drafts=[{"draft_id": ignored_failure.id}], reference_mode="random", provider="grsai", creative_requirement="重新制作首图"),
                user=db.get(User, 1), db=db,
            )
            tasks = db.scalars(select(PodTask).where(PodTask.task_type == "main_image").order_by(PodTask.id)).all()

        self.assertEqual(random_result, {"draft_total": 2, "total": 2})
        self.assertEqual(tasks[1].parameters["reference_mode"], "random")
        self.assertEqual(set(tasks[1].parameters["reference_urls"]), {"https://img.example/carousel-1.png", "https://img.example/carousel-2.png"})
        self.assertEqual(tasks[2].parameters["reference_urls"], ["https://img.example/carousel-3.png"])
        self.assertEqual(manual_result, {"draft_total": 1, "total": 1})
        self.assertEqual(tasks[3].parameters["reference_urls"], ["https://img.example/carousel-5.png"])
        self.assertEqual(retry_result, {"draft_total": 1, "total": 1})
        self.assertEqual(tasks[4].parameters["reference_urls"], ["https://img.example/carousel-6.png"])

    def test_main_image_reference_modes_use_original_skus_and_fallback(self) -> None:
        sku_items = [{"sku": f"SKU{index}", "image_url": f"https://img.example/sku-{index}.png"} for index in range(4)]
        nine_skus = [{"sku": f"SKU{index}", "image_url": f"https://img.example/manual-{index}.png"} for index in range(8)]
        with self.session_factory() as db:
            no_carousel = ProductDraft(company_id=1, template_id=1, title="A" * 25, image_urls=[], sku_items=sku_items, carousel_items=[], workflow_stage="main_image_pending", created_by=1, updated_by=1)
            with_carousel = ProductDraft(company_id=1, template_id=1, title="B" * 25, image_urls=[], sku_items=sku_items, carousel_items=[{"sku": "SKU0", "image_url": "https://img.example/carousel.png", "source_type": "carousel"}], workflow_stage="main_image_pending", created_by=1, updated_by=1)
            manual_draft = ProductDraft(company_id=1, template_id=1, title="C" * 25, image_urls=[], sku_items=nine_skus, carousel_items=[{"sku": "SKU0", "image_url": "https://img.example/manual-carousel.png", "source_type": "carousel"}], workflow_stage="main_image_pending", created_by=1, updated_by=1)
            db.add_all([no_carousel, with_carousel, manual_draft]); db.commit()
            fallback = main.create_draft_image_tasks(no_carousel.id, DraftImageTaskCreate(task_type="main_image", reference_mode="random_carousel", creative_requirement="制作首图"), user=db.get(User, 1), db=db)
            sku_only = main.create_draft_image_tasks(with_carousel.id, DraftImageTaskCreate(task_type="main_image", reference_mode="random_sku", creative_requirement="制作首图"), user=db.get(User, 1), db=db)
            manual_urls = ["https://img.example/manual-carousel.png", *[item["image_url"] for item in nine_skus]]
            manual = main.create_draft_image_tasks(manual_draft.id, DraftImageTaskCreate(task_type="main_image", reference_mode="manual", reference_urls=manual_urls, creative_requirement="制作首图"), user=db.get(User, 1), db=db)
        self.assertEqual(fallback["items"][0]["parameters"]["reference_mode"], "random_sku")
        self.assertEqual(len(fallback["items"][0]["parameters"]["reference_urls"]), 3)
        self.assertTrue(set(fallback["items"][0]["parameters"]["reference_urls"]).issubset({item["image_url"] for item in sku_items}))
        self.assertEqual(sku_only["items"][0]["parameters"]["reference_mode"], "random_sku")
        self.assertFalse("https://img.example/carousel.png" in sku_only["items"][0]["parameters"]["reference_urls"])
        self.assertEqual(manual["items"][0]["parameters"]["reference_urls"], manual_urls)

    def test_batch_main_image_mixed_sources_and_nine_manual_references(self) -> None:
        sku_items = [{"sku": f"SKU{index}", "image_url": f"https://img.example/sku-{index}.png"} for index in range(8)]
        carousel_url = "https://img.example/carousel.png"
        with self.session_factory() as db:
            carousel = ProductDraft(company_id=1, template_id=1, title="A" * 25, image_urls=[], sku_items=sku_items, carousel_items=[{"sku": "SKU0", "image_url": carousel_url, "source_type": "carousel"}], workflow_stage="main_image_pending", created_by=1, updated_by=1)
            fallback = ProductDraft(company_id=1, template_id=1, title="B" * 25, image_urls=[], sku_items=sku_items, carousel_items=[], workflow_stage="main_image_pending", created_by=1, updated_by=1)
            manual = ProductDraft(company_id=1, template_id=1, title="C" * 25, image_urls=[], sku_items=sku_items, carousel_items=[{"sku": "SKU0", "image_url": carousel_url, "source_type": "carousel"}], workflow_stage="main_image_pending", created_by=1, updated_by=1)
            db.add_all([carousel, fallback, manual]); db.commit()
            main.create_batch_main_image_tasks(BatchMainImageTaskCreate(drafts=[{"draft_id": carousel.id}, {"draft_id": fallback.id}], reference_mode="random_carousel", creative_requirement="制作首图"), user=db.get(User, 1), db=db)
            references = [carousel_url, *[item["image_url"] for item in sku_items]]
            main.create_batch_main_image_tasks(BatchMainImageTaskCreate(drafts=[{"draft_id": manual.id, "reference_urls": references}], reference_mode="manual", creative_requirement="制作首图"), user=db.get(User, 1), db=db)
            tasks = db.scalars(select(PodTask).where(PodTask.task_type == "main_image").order_by(PodTask.id)).all()
        self.assertEqual(tasks[0].parameters["reference_urls"], [carousel_url])
        self.assertEqual(tasks[0].parameters["reference_mode"], "random_carousel")
        self.assertEqual(tasks[1].parameters["reference_mode"], "random_sku")
        self.assertEqual(len(tasks[1].parameters["reference_urls"]), 3)
        self.assertEqual(tasks[2].parameters["reference_urls"], references)

    def test_main_image_manual_rejects_invalid_or_empty_references(self) -> None:
        with self.session_factory() as db:
            draft = ProductDraft(company_id=1, template_id=1, title="A" * 25, image_urls=[], sku_items=[{"sku": "SKU", "image_url": "https://img.example/sku.png"}], carousel_items=[], workflow_stage="main_image_pending", created_by=1, updated_by=1)
            empty = ProductDraft(company_id=1, template_id=1, title="B" * 25, image_urls=[], sku_items=[], carousel_items=[], workflow_stage="main_image_pending", created_by=1, updated_by=1)
            db.add_all([draft, empty]); db.commit()
            for urls in ([], ["https://img.example/other.png"]):
                with self.assertRaises(HTTPException):
                    main.create_draft_image_tasks(draft.id, DraftImageTaskCreate(task_type="main_image", reference_mode="manual", reference_urls=urls, creative_requirement="制作首图"), user=db.get(User, 1), db=db)
            with self.assertRaisesRegex(HTTPException, "缺少可用于制作首图"):
                main.create_draft_image_tasks(empty.id, DraftImageTaskCreate(task_type="main_image", reference_mode="random_carousel", creative_requirement="制作首图"), user=db.get(User, 1), db=db)
            self.assertEqual(db.scalar(select(func.count()).select_from(PodTask)), 0)

    def test_batch_main_image_manual_counts_unique_urls_and_limits_to_nine(self) -> None:
        sku_items = [{"sku": f"SKU{index}", "image_url": f"https://img.example/sku-{index}.png"} for index in range(10)]
        with self.session_factory() as db:
            draft = ProductDraft(company_id=1, template_id=1, title="A" * 25, image_urls=[], sku_items=sku_items, carousel_items=[], workflow_stage="main_image_pending", created_by=1, updated_by=1)
            db.add(draft); db.commit()
            ten_urls = [item["image_url"] for item in sku_items]
            with self.assertRaisesRegex(HTTPException, "最多选择 9 张"):
                main.create_batch_main_image_tasks(BatchMainImageTaskCreate(drafts=[{"draft_id": draft.id, "reference_urls": ten_urls}], reference_mode="manual", creative_requirement="制作首图"), user=db.get(User, 1), db=db)
            self.assertEqual(db.scalar(select(func.count()).select_from(PodTask)), 0)
            repeated_nine = [*ten_urls[:9], ten_urls[0]]
            main.create_batch_main_image_tasks(BatchMainImageTaskCreate(drafts=[{"draft_id": draft.id, "reference_urls": repeated_nine}], reference_mode="manual", creative_requirement="制作首图"), user=db.get(User, 1), db=db)
            task = db.scalar(select(PodTask).where(PodTask.task_type == "main_image"))
        self.assertEqual(task.parameters["reference_urls"], ten_urls[:9])

    def test_manual_retry_resets_failed_task(self) -> None:
        task_id = self.add_task(status=TaskStatus.FAILED, provider_task_id="provider-1")
        with self.session_factory() as db:
            task = db.get(PodTask, task_id)
            task.submit_attempts = 3; task.failure_reason = "rejected"
            db.commit()
            response = main.retry_task(task_id, user=db.get(User, 1), db=db)
            task = db.get(PodTask, task_id)
        self.assertEqual(response["status"], "queued")
        self.assertEqual(task.submit_attempts, 0)
        self.assertIsNone(task.provider_task_id)

    def test_batch_retry_resets_all_failed_tasks(self) -> None:
        first_id = self.add_task(status=TaskStatus.FAILED, provider_task_id="provider-1")
        second_id = self.add_task(status=TaskStatus.FAILED, provider_task_id="provider-2")
        with self.session_factory() as db:
            for task_id in (first_id, second_id):
                task = db.get(PodTask, task_id)
                task.submit_attempts = 3
                task.failure_reason = "rejected"
            db.commit()
            response = main.batch_retry_tasks(
                TaskBatchRetry(task_ids=[first_id, second_id, first_id]),
                user=db.get(User, 1), db=db,
            )
            tasks = [db.get(PodTask, task_id) for task_id in (first_id, second_id)]
        self.assertEqual(response, {"total": 2, "task_ids": [first_id, second_id]})
        self.assertTrue(all(task.status == TaskStatus.QUEUED for task in tasks))
        self.assertTrue(all(task.submit_attempts == 0 for task in tasks))
        self.assertTrue(all(task.provider_task_id is None for task in tasks))
        self.assertTrue(all(task.failure_reason is None for task in tasks))

    def test_batch_retry_api_accepts_1000_and_rejects_empty_or_1001(self) -> None:
        with self.session_factory() as db:
            tasks = [PodTask(
                company_id=1, template_id=1, created_by=1, status=TaskStatus.FAILED,
                parameters={}, result_urls=[], result_map=[], provider="grsai",
                provider_task_id=f"provider-{index}", failure_reason="rejected", submit_attempts=3,
            ) for index in range(1000)]
            db.add_all(tasks)
            db.commit()
            task_ids = [task.id for task in tasks]

        def fake_user():
            with self.session_factory() as db:
                yield db.get(User, 1)

        async def exercise_api():
            transport = httpx.ASGITransport(app=main.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                for selection in ([], [*task_ids, task_ids[-1] + 1]):
                    response = await client.post("/tasks/batch-retry", json={"task_ids": selection})
                    self.assertEqual(response.status_code, 422, response.text)
                    with self.session_factory() as db:
                        self.assertEqual(db.scalar(select(func.count()).select_from(PodTask).where(
                            PodTask.status == TaskStatus.FAILED)), 1000)
                response = await client.post("/tasks/batch-retry", json={"task_ids": task_ids})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json(), {"total": 1000, "task_ids": task_ids})

        with patch.dict(main.app.dependency_overrides, {main.get_db: self.fake_get_db, main.creative_user: fake_user}):
            asyncio.run(exercise_api())
        with self.session_factory() as db:
            tasks = db.scalars(select(PodTask)).all()
            self.assertTrue(all(task.status == TaskStatus.QUEUED for task in tasks))
            self.assertTrue(all(task.submit_attempts == 0 for task in tasks))
            self.assertTrue(all(task.provider_task_id is None for task in tasks))
            self.assertTrue(all(task.failure_reason is None for task in tasks))

    def test_batch_retry_is_atomic_when_selection_contains_non_failed_task(self) -> None:
        failed_id = self.add_task(status=TaskStatus.FAILED, provider_task_id="provider-1")
        queued_id = self.add_task(status=TaskStatus.QUEUED)
        with self.session_factory() as db:
            with self.assertRaisesRegex(HTTPException, "只有失败任务可以重试"):
                main.batch_retry_tasks(
                    TaskBatchRetry(task_ids=[failed_id, queued_id]),
                    user=db.get(User, 1), db=db,
                )
            failed = db.get(PodTask, failed_id)
        self.assertEqual(failed.status, TaskStatus.FAILED)
        self.assertEqual(failed.provider_task_id, "provider-1")

    def test_batch_retry_rejects_inaccessible_tasks(self) -> None:
        task_id = self.add_task(status=TaskStatus.FAILED, provider_task_id="provider-1")
        with self.session_factory() as db:
            other_task = PodTask(company_id=1, template_id=1, created_by=3, status=TaskStatus.FAILED,
                                 parameters={}, result_urls=[], result_map=[], provider="grsai")
            db.add(other_task); db.commit()
            other_task_id = other_task.id
        with self.session_factory() as db:
            with self.assertRaises(HTTPException) as raised:
                main.batch_retry_tasks(
                    TaskBatchRetry(task_ids=[other_task_id, task_id]),
                    user=db.get(User, 3), db=db,
                )
            task = db.get(PodTask, task_id)
            self.assertEqual(db.get(PodTask, other_task_id).status, TaskStatus.FAILED)
        self.assertEqual(raised.exception.status_code, 404)
        self.assertEqual(task.status, TaskStatus.FAILED)
        self.assertEqual(task.provider_task_id, "provider-1")

    def test_carousel_generation_creates_one_task_per_sku(self) -> None:
        sku_items = [
            {"image_url": f"https://img.example/sku-{index}.png", "sku": f"M05LAA{index:06d}", "size": None}
            for index in range(6)
        ]
        with self.session_factory() as db:
            draft = ProductDraft(company_id=1, template_id=1, title="T" * 25, image_urls=[item["image_url"] for item in sku_items], sku_items=sku_items, workflow_stage="carousel_pending", created_by=1, updated_by=1)
            db.add(draft); db.commit(); db.refresh(draft)
            response = main.create_draft_image_tasks(
                draft.id,
                DraftImageTaskCreate(task_type="carousel", source_skus=[item["sku"] for item in sku_items], creative_requirement="生成轮播图"),
                user=db.get(User, 1), db=db,
            )
            tasks = db.scalars(select(PodTask).where(PodTask.task_type == "carousel").order_by(PodTask.id)).all()
        self.assertEqual(response["total"], 6)
        self.assertEqual([task.parameters["source_sku"] for task in tasks], [item["sku"] for item in sku_items])
        self.assertTrue(all(len(task.parameters["reference_urls"]) == 1 for task in tasks))

    def test_task_list_uses_three_separate_task_types(self) -> None:
        with self.session_factory() as db:
            db.add_all([
                PodTask(company_id=1, template_id=1, created_by=1, task_type="sku_image", status=TaskStatus.QUEUED, parameters={}, result_urls=[], result_map=[]),
                PodTask(company_id=1, template_id=1, created_by=1, task_type="carousel", status=TaskStatus.QUEUED, parameters={}, result_urls=[], result_map=[]),
                PodTask(company_id=1, template_id=1, created_by=1, task_type="main_image", status=TaskStatus.QUEUED, parameters={}, result_urls=[], result_map=[]),
            ])
            db.commit()
            carousel_page = main.list_tasks(page=1, page_size=20, task_type="carousel", creator_id=None, user=db.get(User, 1), db=db)
        self.assertEqual([item["task_type"] for item in carousel_page["items"]], ["carousel"])
        self.assertEqual(carousel_page["task_type_counts"], {"sku_image": 1, "carousel": 1, "main_image": 1})

    def test_first_image_can_reference_unconfirmed_carousel_task_result(self) -> None:
        with self.session_factory() as db:
            draft = ProductDraft(company_id=1, template_id=1, title="T" * 25, image_urls=[], carousel_items=[], sku_items=[{"sku": "SKU1", "image_url": "https://img.example/sku.png"}], workflow_stage="carousel_pending", created_by=1, updated_by=1)
            db.add(draft); db.commit(); db.refresh(draft)
            carousel_task = PodTask(
                company_id=1, template_id=1, created_by=1, task_type="carousel",
                status=TaskStatus.AWAITING_SELECTION,
                parameters={"draft_id": draft.id, "source_sku": "SKU1"},
                result_urls=["https://img.example/unconfirmed-carousel.png"], result_map=[],
            )
            db.add(carousel_task); db.commit()
            result = main.create_draft_image_tasks(
                draft.id,
                DraftImageTaskCreate(task_type="main_image", reference_mode="random", reference_urls=["https://img.example/unconfirmed-carousel.png"], creative_requirement="生成主图"),
                user=db.get(User, 1), db=db,
            )
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["items"][0]["parameters"]["reference_urls"], ["https://img.example/unconfirmed-carousel.png"])

    def test_first_image_uses_sku_fallback_when_carousel_was_not_generated(self) -> None:
        with self.session_factory() as db:
            draft = ProductDraft(
                company_id=1, template_id=1, title="T" * 25, image_urls=[], carousel_items=[],
                sku_items=[{"sku": "SKU1", "image_url": "https://img.example/sku.png"}],
                workflow_stage="carousel_pending",
                created_by=1, updated_by=1,
            )
            db.add(draft); db.commit(); db.refresh(draft)
            workspace = main.get_draft_image_workspace(draft.id, user=db.get(User, 1), db=db)
            result = main.create_draft_image_tasks(
                draft.id,
                DraftImageTaskCreate(task_type="main_image", reference_mode="random", creative_requirement="生成首图"),
                user=db.get(User, 1), db=db,
            )
        self.assertTrue(workspace["using_sku_fallback"])
        self.assertEqual(workspace["carousel_items"][0]["image_url"], "https://img.example/sku.png")
        self.assertEqual(workspace["published_image_urls"], ["https://img.example/sku.png"])
        self.assertEqual(result["items"][0]["parameters"]["reference_urls"], ["https://img.example/sku.png"])

    def test_main_image_requires_explicit_carousel_removal_at_nine_images(self) -> None:
        carousel = [{"sku": f"SKU{index}", "image_url": f"https://img.example/carousel-{index}.png", "task_id": index} for index in range(9)]
        with self.session_factory() as db:
            draft = ProductDraft(company_id=1, template_id=1, title="T" * 25, image_urls=[item["image_url"] for item in carousel], carousel_items=carousel, sku_items=[{"sku": "BASE", "image_url": "https://img.example/sku.png"}], created_by=1, updated_by=1)
            task = PodTask(company_id=1, template_id=1, created_by=1, task_type="main_image", status=TaskStatus.AWAITING_SELECTION, parameters={"draft_id": 1, "reference_urls": [carousel[0]["image_url"]]}, result_urls=["https://img.example/main.png"], result_map=[])
            db.add_all([draft, task]); db.commit(); db.refresh(draft); db.refresh(task)
            task.parameters = {**task.parameters, "draft_id": draft.id}; db.commit()
            with self.assertRaisesRegex(HTTPException, "请选择移除"):
                main.apply_draft_image_result(draft.id, task.id, DraftImageApply(result_url=task.result_urls[0]), user=db.get(User, 1), db=db)
            result = main.apply_draft_image_result(draft.id, task.id, DraftImageApply(result_url=task.result_urls[0], remove_carousel_sku="SKU8"), user=db.get(User, 1), db=db)
            confirmed = main.confirm_draft_images(draft.id, user=db.get(User, 1), db=db)
        self.assertEqual(result["carousel_items"][0]["image_url"], "https://img.example/main.png")
        self.assertEqual(result["carousel_items"][0]["source_type"], "main_image")
        self.assertEqual(len(result["carousel_items"]), 9)
        self.assertEqual(len(result["published_image_urls"]), 9)
        self.assertEqual(confirmed["image_urls"], result["published_image_urls"])

    def test_confirm_images_applies_staged_selection_in_one_request(self) -> None:
        with self.session_factory() as db:
            draft = ProductDraft(
                company_id=1, template_id=1, title="T" * 25,
                image_urls=["https://img.example/original.png"], carousel_items=[],
                sku_items=[{"sku": "SKU1", "image_url": "https://img.example/sku.png"}],
                created_by=1, updated_by=1,
            )
            db.add(draft); db.commit(); db.refresh(draft)
            carousel_task = PodTask(
                company_id=1, template_id=1, created_by=1, task_type="carousel",
                status=TaskStatus.AWAITING_SELECTION,
                parameters={"draft_id": draft.id, "source_sku": "SKU1"},
                result_urls=["https://img.example/carousel.png"], result_map=[],
            )
            main_task = PodTask(
                company_id=1, template_id=1, created_by=1, task_type="main_image",
                status=TaskStatus.AWAITING_SELECTION,
                parameters={"draft_id": draft.id},
                result_urls=["https://img.example/main.png"], result_map=[],
            )
            db.add_all([carousel_task, main_task]); db.commit(); db.refresh(carousel_task); db.refresh(main_task)
            carousel_task_id = carousel_task.id
            result = main.confirm_draft_images(
                draft.id,
                DraftImagesConfirm(image_items=[
                    DraftOrderedImageSelection(result_url=main_task.result_urls[0], task_id=main_task.id),
                    DraftOrderedImageSelection(sku="SKU1", result_url=carousel_task.result_urls[0], task_id=carousel_task.id),
                ]),
                user=db.get(User, 1), db=db,
            )
        self.assertEqual(result["image_urls"], ["https://img.example/main.png", "https://img.example/carousel.png"])
        self.assertEqual(result["carousel_items"][1]["task_id"], carousel_task_id)
        self.assertEqual(result["carousel_items"][0]["source_type"], "main_image")

    def test_confirm_carousel_can_go_directly_to_ready_to_publish(self) -> None:
        with self.session_factory() as db:
            draft = ProductDraft(
                company_id=1, template_id=1, title="T" * 25,
                image_urls=[], carousel_items=[],
                sku_items=[{"sku": "SKU1", "image_url": "https://img.example/sku.png"}],
                workflow_stage="carousel_pending", created_by=1, updated_by=1,
            )
            db.add(draft); db.commit(); db.refresh(draft)
            result = main.confirm_draft_images(
                draft.id,
                DraftImagesConfirm(
                    image_items=[DraftOrderedImageSelection(result_url="https://img.example/sku.png", sku="SKU1")],
                    next_stage="ready_to_publish",
                ),
                user=db.get(User, 1), db=db,
            )
        self.assertEqual(result["workflow_stage"], "ready_to_publish")

    def test_batch_review_carousel_accepts_all_results_and_advances(self) -> None:
        with self.session_factory() as db:
            draft = ProductDraft(company_id=1, template_id=1, title="T" * 25, image_urls=[], carousel_items=[], sku_items=[{"sku": "SKU1", "image_url": "https://img.example/sku.png"}], workflow_stage="carousel_pending", created_by=1, updated_by=1)
            db.add(draft); db.commit(); db.refresh(draft)
            task = PodTask(company_id=1, template_id=1, draft_id=draft.id, created_by=1, task_type="carousel", status=TaskStatus.AWAITING_SELECTION, parameters={"draft_id": draft.id, "source_sku": "SKU1"}, result_urls=["https://img.example/one.png", "https://img.example/two.png"], result_map=[])
            db.add(task); db.commit(); db.refresh(task)
            result = main.confirm_batch_image_review(BatchImageReviewConfirm(task_type="carousel", next_stage="ready_to_publish", selections=[BatchImageReviewTaskSelection(draft_id=draft.id, task_id=task.id, result_urls=task.result_urls)]), user=db.get(User, 1), db=db)
            db.refresh(draft); db.refresh(task)
        self.assertEqual(result["advanced_drafts"], 1)
        self.assertEqual(draft.workflow_stage, "ready_to_publish")
        self.assertEqual(draft.image_urls, ["https://img.example/one.png", "https://img.example/two.png"])
        self.assertEqual(task.status, TaskStatus.COMPLETED)

    def test_batch_review_main_image_partial_selection_advances(self) -> None:
        with self.session_factory() as db:
            draft = ProductDraft(company_id=1, template_id=1, title="T" * 25, image_urls=[], carousel_items=[], sku_items=[{"sku": "SKU1", "image_url": "https://img.example/sku.png"}], workflow_stage="main_image_pending", created_by=1, updated_by=1)
            db.add(draft); db.commit(); db.refresh(draft)
            selected = PodTask(company_id=1, template_id=1, draft_id=draft.id, created_by=1, task_type="main_image", status=TaskStatus.AWAITING_SELECTION, parameters={"draft_id": draft.id}, result_urls=["https://img.example/main.png"], result_map=[])
            remaining = PodTask(company_id=1, template_id=1, draft_id=draft.id, created_by=1, task_type="main_image", status=TaskStatus.AWAITING_SELECTION, parameters={"draft_id": draft.id}, result_urls=["https://img.example/other.png"], result_map=[])
            db.add_all([selected, remaining]); db.commit(); db.refresh(selected); db.refresh(remaining)
            result = main.confirm_batch_image_review(BatchImageReviewConfirm(task_type="main_image", selections=[BatchImageReviewTaskSelection(draft_id=draft.id, task_id=selected.id, result_urls=[selected.result_urls[0]])]), user=db.get(User, 1), db=db)
            db.refresh(draft); db.refresh(selected); db.refresh(remaining)
        self.assertEqual(result["advanced_drafts"], 1)
        self.assertEqual(draft.workflow_stage, "ready_to_publish")
        self.assertEqual(selected.status, TaskStatus.COMPLETED)
        self.assertEqual(remaining.status, TaskStatus.AWAITING_SELECTION)

    def test_batch_review_can_confirm_previously_adopted_task(self) -> None:
        with self.session_factory() as db:
            draft = ProductDraft(company_id=1, template_id=1, title="T" * 25, image_urls=["https://img.example/carousel.png"], carousel_items=[{"sku": "SKU1", "image_url": "https://img.example/carousel.png", "task_id": 1, "source_type": "carousel"}], sku_items=[{"sku": "SKU1", "image_url": "https://img.example/sku.png"}], workflow_stage="carousel_pending", created_by=1, updated_by=1)
            db.add(draft); db.commit(); db.refresh(draft)
            task = PodTask(company_id=1, template_id=1, draft_id=draft.id, created_by=1, task_type="carousel", status=TaskStatus.COMPLETED, selected_result_url="https://img.example/carousel.png", parameters={"draft_id": draft.id, "source_sku": "SKU1"}, result_urls=["https://img.example/carousel.png"], result_map=[])
            db.add(task); db.commit(); db.refresh(task)
            draft.carousel_items[0]["task_id"] = task.id; db.commit()
            result = main.confirm_batch_image_review(BatchImageReviewConfirm(task_type="carousel", next_stage="main_image_pending", selections=[BatchImageReviewTaskSelection(draft_id=draft.id, task_id=task.id, result_urls=[task.selected_result_url])]), user=db.get(User, 1), db=db)
            db.refresh(draft)
        self.assertEqual(result["advanced_drafts"], 1)
        self.assertEqual(draft.workflow_stage, "main_image_pending")
        self.assertEqual(draft.image_urls, ["https://img.example/carousel.png"])

    def test_confirm_images_preserves_dragged_final_order(self) -> None:
        with self.session_factory() as db:
            draft = ProductDraft(
                company_id=1, template_id=1, title="T" * 25,
                image_urls=[], carousel_items=[],
                sku_items=[
                    {"sku": "SKU1", "image_url": "https://img.example/sku-1.png"},
                    {"sku": "SKU2", "image_url": "https://img.example/sku-2.png"},
                ],
                created_by=1, updated_by=1,
            )
            db.add(draft); db.commit(); db.refresh(draft)
            main_task = PodTask(
                company_id=1, template_id=1, created_by=1, task_type="main_image",
                status=TaskStatus.AWAITING_SELECTION,
                parameters={"draft_id": draft.id},
                result_urls=["https://img.example/ai-main.png"], result_map=[],
            )
            db.add(main_task); db.commit(); db.refresh(main_task)
            result = main.confirm_draft_images(
                draft.id,
                DraftImagesConfirm(image_items=[
                    DraftOrderedImageSelection(result_url="https://img.example/sku-2.png", sku="SKU2"),
                    DraftOrderedImageSelection(result_url=main_task.result_urls[0], task_id=main_task.id),
                    DraftOrderedImageSelection(result_url="https://img.example/sku-1.png", sku="SKU1"),
                ]),
                user=db.get(User, 1), db=db,
            )
            workspace = main.get_draft_image_workspace(draft.id, user=db.get(User, 1), db=db)
        expected = [
            "https://img.example/sku-2.png",
            "https://img.example/ai-main.png",
            "https://img.example/sku-1.png",
        ]
        self.assertEqual(result["image_urls"], expected)
        self.assertEqual(workspace["working_image_urls"], expected)
        self.assertEqual([item["image_url"] for item in result["carousel_items"]], expected)

    def test_multiple_images_from_the_same_sku_can_be_adopted_and_confirmed(self) -> None:
        with self.session_factory() as db:
            draft = ProductDraft(
                company_id=1, template_id=1, title="T" * 25,
                image_urls=[], carousel_items=[],
                sku_items=[{"sku": "SKU1", "image_url": "https://img.example/sku.png"}],
                created_by=1, updated_by=1,
            )
            db.add(draft); db.commit(); db.refresh(draft)
            tasks = [PodTask(
                company_id=1, template_id=1, created_by=1, task_type="carousel",
                status=TaskStatus.AWAITING_SELECTION,
                parameters={"draft_id": draft.id, "source_sku": "SKU1"},
                result_urls=[f"https://img.example/carousel-{index}.png"], result_map=[],
            ) for index in range(2)]
            db.add_all(tasks); db.commit()
            for task in tasks:
                db.refresh(task)

            first = main.apply_draft_image_result(
                draft.id, tasks[0].id, DraftImageApply(result_url=tasks[0].result_urls[0]),
                user=db.get(User, 1), db=db,
            )
            second = main.apply_draft_image_result(
                draft.id, tasks[1].id, DraftImageApply(result_url=tasks[1].result_urls[0]),
                user=db.get(User, 1), db=db,
            )
            result = main.confirm_draft_images(
                draft.id,
                DraftImagesConfirm(image_items=[
                    DraftOrderedImageSelection(result_url=item["image_url"], sku=item.get("sku"), task_id=item.get("task_id"))
                    for item in second["carousel_items"]
                ]),
                user=db.get(User, 1), db=db,
            )

        self.assertEqual(len(first["carousel_items"]), 1)
        self.assertEqual(len(second["carousel_items"]), 2)
        self.assertEqual([item.get("sku") for item in result["carousel_items"]], ["SKU1", "SKU1"])

    def test_adopting_carousel_replaces_its_sku_fallback_image(self) -> None:
        with self.session_factory() as db:
            draft = ProductDraft(
                company_id=1, template_id=1, title="T" * 25,
                image_urls=[], carousel_items=[],
                sku_items=[
                    {"sku": "SKU1", "image_url": "https://img.example/sku-1.png"},
                    {"sku": "SKU2", "image_url": "https://img.example/sku-2.png"},
                ],
                created_by=1, updated_by=1,
            )
            db.add(draft); db.commit(); db.refresh(draft)
            task = PodTask(
                company_id=1, template_id=1, created_by=1, draft_id=draft.id,
                task_type="carousel", status=TaskStatus.AWAITING_SELECTION,
                parameters={"draft_id": draft.id, "source_sku": "SKU1"},
                result_urls=["https://img.example/carousel-1.png"], result_map=[],
            )
            db.add(task); db.commit(); db.refresh(task)
            result = main.apply_draft_image_result(
                draft.id, task.id, DraftImageApply(result_url=task.result_urls[0]),
                user=db.get(User, 1), db=db,
            )

        self.assertEqual(
            [item["image_url"] for item in result["carousel_items"]],
            ["https://img.example/carousel-1.png", "https://img.example/sku-2.png"],
        )
        self.assertFalse(any(item["image_url"] == "https://img.example/sku-1.png" for item in result["carousel_items"]))

    def test_confirm_images_can_remove_an_individual_sku_fallback_image(self) -> None:
        with self.session_factory() as db:
            draft = ProductDraft(
                company_id=1, template_id=1, title="T" * 25,
                image_urls=[], carousel_items=[],
                sku_items=[
                    {"sku": "SKU1", "image_url": "https://img.example/sku-1.png"},
                    {"sku": "SKU2", "image_url": "https://img.example/sku-2.png"},
                ],
                created_by=1, updated_by=1,
            )
            db.add(draft); db.commit(); db.refresh(draft)
            result = main.confirm_draft_images(
                draft.id,
                DraftImagesConfirm(image_items=[
                    DraftOrderedImageSelection(result_url="https://img.example/sku-2.png", sku="SKU2"),
                ]),
                user=db.get(User, 1), db=db,
            )

        self.assertEqual(result["image_urls"], ["https://img.example/sku-2.png"])
        self.assertEqual([item["sku"] for item in result["carousel_items"]], ["SKU2"])

    def test_published_draft_images_remain_editable(self) -> None:
        with self.session_factory() as db:
            draft = ProductDraft(
                company_id=1, template_id=1, title="T" * 25,
                image_urls=["https://img.example/sku-1.png", "https://img.example/sku-2.png"],
                carousel_items=[],
                sku_items=[
                    {"sku": "SKU1", "image_url": "https://img.example/sku-1.png"},
                    {"sku": "SKU2", "image_url": "https://img.example/sku-2.png"},
                ],
                tiktok_collect_box_id="published-1",
                created_by=1, updated_by=1,
            )
            db.add(draft); db.commit(); db.refresh(draft)
            workspace = main.get_draft_image_workspace(draft.id, user=db.get(User, 1), db=db)
            generated = main.create_draft_image_tasks(
                draft.id,
                DraftImageTaskCreate(task_type="carousel", source_skus=["SKU1"], creative_requirement="重新制作已发布商品图片"),
                user=db.get(User, 1), db=db,
            )
            result = main.confirm_draft_images(
                draft.id,
                DraftImagesConfirm(image_items=[
                    DraftOrderedImageSelection(result_url="https://img.example/sku-2.png", sku="SKU2"),
                    DraftOrderedImageSelection(result_url="https://img.example/sku-1.png", sku="SKU1"),
                ]),
                user=db.get(User, 1), db=db,
            )

        self.assertTrue(workspace["published"])
        self.assertEqual(generated["total"], 1)
        self.assertEqual(result["image_urls"], [
            "https://img.example/sku-2.png",
            "https://img.example/sku-1.png",
        ])

    def test_empty_custom_layout_restores_sku_images(self) -> None:
        with self.session_factory() as db:
            draft = ProductDraft(
                company_id=1, template_id=1, title="T" * 25,
                image_urls=["https://img.example/published.png"],
                carousel_items=[{"sku": "SKU1", "image_url": "https://img.example/carousel.png", "task_id": 1}],
                sku_items=[{"sku": "SKU1", "image_url": "https://img.example/sku.png"}],
                created_by=1, updated_by=1,
            )
            db.add(draft); db.commit(); db.refresh(draft)
            result = main.confirm_draft_images(
                draft.id,
                DraftImagesConfirm(image_items=[]),
                user=db.get(User, 1), db=db,
            )
        self.assertEqual(result["image_urls"], ["https://img.example/sku.png"])
        self.assertEqual(result["carousel_items"], [])

    def test_legacy_batch_migration_clears_tasks_and_preserves_assets(self) -> None:
        task_id = self.add_task()
        with self.session_factory() as db:
            db.add(MaterialAsset(company_id=1, source_task_id=task_id, url="https://img.example/material.png", name="material", claimed_by=1))
            db.add(ProductDraft(company_id=1, title="draft", image_urls=[], sku_items=[]))
            db.commit()
        with self.engine.begin() as connection:
            connection.execute(text("CREATE TABLE pod_task_batches (id INTEGER PRIMARY KEY)"))
        with patch.object(main, "engine", self.engine):
            main.ensure_schema()
        with self.session_factory() as db:
            self.assertEqual(db.scalar(select(PodTask.id)), None)
            self.assertIsNone(db.scalar(select(MaterialAsset.source_task_id)))
        self.assertNotIn("pod_task_batches", inspect(self.engine).get_table_names())


if __name__ == "__main__":
    unittest.main()
