"""离线覆盖一次编码、原图回退、R2 检查点恢复和审核门禁。"""
import asyncio
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch
from urllib.parse import quote

from botocore.exceptions import ClientError
from fastapi import HTTPException
import httpx
from PIL import Image
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app import ai_image_conversion as conversion, ai_images, image_convert_worker as worker, main, print_fit, result_worker, task_jobs
from app.ai_providers import ProviderEmptyResultError, ProviderTaskTerminalError
from app.config import Settings
from app.credentials import encrypt_secret
from app.database import Base
from app.models import (AIImageCandidate, AIImageConversion, AIProviderSetting, Company, ImageFile, PodTask,
                        ProductTemplate, Role, TaskStatus, User, UserAIProviderCredential)
from app.schemas import ClaimMaterials, TaskBatchRetry


def png(color):
    target = BytesIO()
    Image.new("RGBA", (64, 80), color).save(target, format="PNG")
    return target.getvalue()


class R2:
    def __init__(self):
        self.objects = {}
        self.transfers = []
        self.interrupt_after_put = False

    def put(self, bucket, key, content, mime, sha=None):
        self.objects[bucket, key] = content, {"ContentType": mime, "ContentLength": len(content),
            "Metadata": {"sha256": sha}, "ETag": f'"{len(self.objects)}"', "LastModified": datetime.now(timezone.utc)}

    def head_object(self, Bucket, Key):
        if (Bucket, Key) not in self.objects:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        return self.objects[Bucket, Key][1]

    def generate_presigned_url(self, operation, Params, ExpiresIn):
        return f"https://r2.example/{Params['Bucket']}/{quote(Params['Key'], safe='/')}"

    async def http(self, request):
        bucket, key = request.url.path.lstrip("/").split("/", 1)
        self.transfers.append((request.method, bucket, key))
        if request.method == "GET":
            if (bucket, key) not in self.objects:
                return httpx.Response(404)
            content, info = self.objects[bucket, key]
            if request.headers["if-match"] != info["ETag"]:
                return httpx.Response(412)
            return httpx.Response(200, content=content)
        assert request.headers["if-none-match"] == "*"
        if (bucket, key) in self.objects:
            return httpx.Response(412)
        content = await request.aread()
        assert len(content) == int(request.headers["content-length"])
        self.put(bucket, key, content, request.headers["content-type"], request.headers["x-amz-meta-sha256"])
        if self.interrupt_after_put:
            raise httpx.ReadTimeout("lost response", request=request)
        return httpx.Response(200)


class ConversionTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        engine = create_engine(f"sqlite:///{Path(temporary.name) / 'conversion.db'}")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.sessions = sessionmaker(bind=engine, autoflush=False)
        self.r2 = R2()
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(self.r2.http))
        self.addAsyncCleanup(self.http.aclose)
        self.download, self.upload = conversion.BandwidthLimit(1000), conversion.BandwidthLimit(1000)
        self.settings = Settings(_env_file=None, r2_endpoint="https://r2.example", r2_bucket="formal",
            r2_public_base_url="https://formal.example", r2_access_key_id="key", r2_secret_access_key="secret",
            r2_ai_pending_bucket="pending", r2_ai_pending_public_base_url="https://pending.example",
            r2_ai_storage_access_key_id="key", r2_ai_storage_secret_access_key="secret")
        self.enterContext(patch.object(conversion, "get_settings", return_value=self.settings))
        self.enterContext(patch.object(conversion.formal_storage, "_r2_client", return_value=self.r2))
        self.enterContext(patch.object(conversion.pending_storage, "_r2_client", return_value=self.r2))

    def create_task(self, urls=None, *, direct=False):
        with self.sessions() as db:
            task = PodTask(company_id=1, template_id=1, created_by=1, provider="grsai", provider_task_id="grsai-1",
                parameters={"print_url": "https://example.org/print.png"}, status=TaskStatus.RUNNING)
            db.add(task)
            db.flush()
            if direct:
                path = f"pending/company/1/user/1/tasks/{task.id}/run"
                task.storage_context = {"mode": "direct", "run_id": "run", "path": path,
                    "public_base_url": "https://pending.example", "bucket": "pending"}
                urls = [f"https://pending.example/{path}/{i}.png" for i in range(2)]
                for i, color in enumerate(((15, 30, 50, 90), (60, 90, 0, 140))):
                    self.r2.put("pending", f"{path}/{i}.png", png(color), "image/png")
            worker.enqueue(db, task, urls)
            db.commit()
            return task.id, urls

    async def run_next(self):
        identity, work = worker.claim_one(self.sessions)
        return await worker.process_one(identity, work, self.http, self.download, self.upload, self.sessions)

    def print_fit_task(self, *, direct):
        def get_db():
            with self.sessions() as db:
                yield db

        self.settings.grsai_direct_storage_enabled = direct
        for module in (ai_images, print_fit):
            self.enterContext(patch.object(module, "get_settings", return_value=self.settings))
        self.enterContext(patch.object(task_jobs, "get_db", get_db))
        submit = self.enterContext(patch.object(task_jobs, "submit_async_generation", new_callable=AsyncMock))
        submit.side_effect = [({"id": f"provider-{index}"}, None, None) for index in range(1, 5)]
        poll = self.enterContext(patch.object(task_jobs, "poll_async_generation", new_callable=AsyncMock))
        with self.sessions() as db:
            db.add_all([
                Company(id=1, name="测试公司", grsai_storage_id="test-storage"),
                User(id=1, company_id=1, email="fit@example.org", name="试用人", password_hash="x", user_code="AA",
                     role=Role.MEMBER),
                UserAIProviderCredential(company_id=1, user_id=1, provider="grsai", secret_encrypted=encrypt_secret("fake")),
                AIProviderSetting(provider="grsai", display_name="Grsai", model="nano", credential_provider="grsai"),
                ProductTemplate(id=1, company_id=1, name="POLO"),
            ])
            task = PodTask(company_id=1, created_by=1, template_id=1, provider="grsai", provider_model="nano",
                status=TaskStatus.QUEUED, parameters={
                    "white_image_url": "https://formal.example/white.png", "print_urls": ["https://formal.example/print.png"],
                    "creative_requirement": "将印花贴合到商品上", "ratio": "3:4",
                    "second_stage": {"prompt": "制作街拍效果", "references": [
                        {"library": library, "url": f"https://formal.example/{library}.png"}
                        for library in ("models", "backgrounds", "poses")
                    ]},
                })
            db.add(task)
            db.commit()
            return task.id, submit, poll

    async def exercise_two_stage_pipeline(self, *, direct):
        task_id, submit, poll = self.print_fit_task(direct=direct)
        self.assertEqual(await task_jobs.submit_task_once(task_id), "done")
        first = submit.await_args.args[1]
        self.assertEqual(first.template_url, "https://formal.example/white.png")
        self.assertEqual(first.print_urls, ["https://formal.example/print.png"])
        self.assertIn("将印花贴合到商品上", first.prompt)
        old_context = result_worker.read_context(task_id)
        path = old_context.storage_context["path"]
        self.assertTrue(path.startswith(f"print-fit-intermediate/company/1/tasks/{task_id}/"))
        with self.sessions() as db:
            detail = main.get_task_detail(task_id, user=db.get(User, 1), db=db)
            self.assertEqual(detail["first_stage_result"], {"provider_task_id": "provider-1", "image_url": None})
        content = png((25, 30, 50, 90))
        paths = [f"{path}/bad.png", f"{path}/valid.png", f"{path}/later.png"]
        if direct:
            self.r2.put("pending", paths[0], b"corrupt", "image/png")
            self.r2.put("pending", paths[1], content, "application/octet-stream")
            poll.return_value = [f"https://pending.example/{key}" for key in paths]
        else:
            poll.return_value = [f"https://origin.example/{key}" for key in paths]
        self.assertEqual(await result_worker.process_result(task_id), "queued_conversion")
        with patch.object(conversion, "_download_once", side_effect=[b"corrupt", content]) as download:
            if direct:
                self.assertEqual(await self.run_next(), "intermediate")
                self.assertEqual(self.r2.transfers, [("GET", "pending", key) for key in paths[:2]])
                download.assert_not_awaited()
            else:
                identity, work = worker.claim_one(self.sessions)
                storage = conversion.ConversionStorage(work.context, work.company_id, self.http, self.download, self.upload)
                await worker.produce_intermediate(identity, work, storage, self.sessions)
                worker.checkpoint(identity, {"lease_expires_at": datetime.utcnow() - timedelta(seconds=1)}, self.sessions)
                self.assertEqual(await self.run_next(), "intermediate")
                self.assertEqual(download.await_count, 2)
        with self.sessions() as db:
            task = db.get(PodTask, task_id)
            self.assertEqual((task.status, task.result_urls, task.provider_task_id), (TaskStatus.QUEUED, [], None))
            self.assertEqual(print_fit.generation_stage(task), "final")
            temporary = task.storage_context["intermediate"]
            self.assertTrue(temporary["key"].startswith(path + "/"))
            self.assertEqual(temporary["provider_task_id"], "provider-1")
            self.assertEqual(self.r2.objects[temporary["bucket"], temporary["key"]][0], content)
            self.assertIsNone(db.scalar(select(AIImageCandidate)))
            self.assertIsNone(db.scalar(select(ImageFile)))
            with self.assertRaisesRegex(HTTPException, "中间图无法采用"):
                main.ingest_url(db, 1, temporary["url"])

        self.assertEqual(await task_jobs.submit_task_once(task_id), "done")
        self.assertEqual(submit.await_count, 2)
        second = submit.await_args.args[1]
        self.assertNotEqual(first.idempotency_key, second.idempotency_key)
        self.assertEqual(second.template_url, temporary["url"])
        self.assertEqual(second.print_urls, [f"https://formal.example/{library}.png" for library in ("models", "backgrounds", "poses")])
        self.assertEqual((second.model, second.ratio, second.quality), (first.model, first.ratio, first.quality))
        self.assertIn("图 2 是人模参考图。图 3 是背景参考图。图 4 是姿势参考图。", second.prompt)
        self.assertIn("制作街拍效果", second.prompt)
        self.assertEqual(result_worker.write_result(old_context, urls=["https://stale.example/old.png"]), "skipped")

        poll.side_effect = ProviderTaskTerminalError("服务商失败")
        self.assertEqual(await result_worker.process_result(task_id), "failed")
        with self.sessions() as db:
            user = db.get(User, 1)
            if direct:
                main.batch_retry_tasks(TaskBatchRetry(task_ids=[task_id]), user, db)
            else:
                main.retry_task(task_id, user, db)
        self.assertEqual(await task_jobs.submit_task_once(task_id), "done")
        resumed = submit.await_args.args[1]
        self.assertEqual(resumed.template_url, temporary["url"])
        self.assertNotEqual(resumed.idempotency_key, second.idempotency_key)
        poll.side_effect = None
        poll.return_value = ["https://origin.example/final.png"]
        if direct:
            key = f"{resumed.storage_path}/final.png"
            self.r2.put("pending", key, content, "image/png")
            poll.return_value = [f"https://pending.example/{key}"]
        poll.return_value.insert(0, temporary["url"])
        self.assertEqual(await result_worker.process_result(task_id), "queued_conversion")
        with patch.object(conversion, "_download_once", return_value=content):
            self.assertEqual(await self.run_next(), "converted")
        with self.sessions() as db:
            task = db.get(PodTask, task_id)
            final, = task.result_urls
            self.assertEqual(task.status, TaskStatus.AWAITING_SELECTION)
            self.assertNotEqual(final, temporary["url"])
            owner = db.get(User, 1)
            detail = main.get_task_detail(task_id, user=owner, db=db)
            self.assertEqual(detail["provider_task_id"], "provider-3")
            self.assertEqual(detail["first_stage_result"],
                             {"provider_task_id": "provider-1", "image_url": temporary["url"]})
            self.assertNotIn("first_stage_result", main.serialize_task_view(
                task, "试用人", "POLO", owner, include_details=False))
            other_member = User(id=2, company_id=1, role=Role.MEMBER)
            self.assertNotIn("first_stage_result", main.serialize_task_view(
                task, "试用人", "POLO", other_member, include_details=True))
            self.assertEqual(task.result_map, [{"print_url": first.print_urls[0], "result_urls": [final]}])
            if direct:
                self.assertEqual(db.scalar(select(AIImageCandidate)).source_url, final)
            else:
                claimed = main.claim_task_materials(task_id, ClaimMaterials(request_key="two-stages", result_urls=[final]),
                                                    db.get(User, 1), db)
                self.assertEqual(claimed["claimed"], 1)
                self.assertEqual(task.status, TaskStatus.COMPLETED)

    async def test_two_stage_direct_storage_then_batch_retry(self):
        await self.exercise_two_stage_pipeline(direct=True)

    async def test_two_stage_legacy_storage_resumes_checkpoint_and_adopts_final(self):
        await self.exercise_two_stage_pipeline(direct=False)

    async def test_two_stage_restarts_fit_after_expiration_but_not_on_r2_failure(self):
        task_id, submit, poll = self.print_fit_task(direct=False)
        await task_jobs.submit_task_once(task_id)
        poll.return_value = ["https://origin.example/fit.png"]
        await result_worker.process_result(task_id)
        with patch.object(conversion, "_download_once", return_value=b"corrupt"):
            self.assertEqual(await self.run_next(), "failed")
        with self.sessions() as db:
            task = db.get(PodTask, task_id)
            self.assertEqual(task.result_urls, [])
            self.assertIn("未生成可用的中间图", task.failure_reason)
            main.retry_task(task_id, db.get(User, 1), db)

        await task_jobs.submit_task_once(task_id)
        await result_worker.process_result(task_id)
        with patch.object(conversion, "_download_once", return_value=png((25, 30, 50, 90))):
            self.assertEqual(await self.run_next(), "intermediate")
        with patch.object(self.r2, "head_object", side_effect=ClientError({"Error": {"Code": "503"}}, "HeadObject")):
            self.assertEqual(await task_jobs.submit_task_once(task_id), "retry")
        with self.sessions() as db:
            task = db.get(PodTask, task_id)
            self.assertEqual(print_fit.generation_stage(task), "final")
            self.assertEqual(task.storage_context["fit_restarts"], 0)
            saved = task.storage_context["intermediate"]
        self.r2.objects[saved["bucket"], saved["key"]][1]["Expiration"] = 'expiry-date="Sat, 01 Jan 2000 00:00:00 GMT"'
        self.assertEqual(await task_jobs.submit_task_once(task_id), "retry")
        self.assertEqual(submit.await_count, 2)
        self.assertEqual(await task_jobs.submit_task_once(task_id), "done")
        self.assertEqual(submit.await_args.args[1].template_url, "https://formal.example/white.png")
        self.assertNotEqual(submit.await_args.args[1].idempotency_key, submit.await_args_list[1].args[1].idempotency_key)

    async def exercise_two_stage_deleted_intermediate(self, *, direct):
        task_id, submit, poll = self.print_fit_task(direct=direct)
        content = png((25, 30, 50, 90))
        for attempt in (1, 2):
            self.assertEqual(await task_jobs.submit_task_once(task_id), "done")
            self.assertEqual(submit.await_count, attempt)
            request = submit.await_args.args[1]
            self.assertEqual(request.template_url, "https://formal.example/white.png")
            if direct:
                key = f"{request.storage_path}/fit.png"
                self.r2.put("pending", key, content, "image/png")
                poll.return_value = [f"https://pending.example/{key}"]
            else:
                poll.return_value = ["https://origin.example/fit.png"]
            self.assertEqual(await result_worker.process_result(task_id), "queued_conversion")
            with patch.object(conversion, "_download_once", return_value=content):
                self.assertEqual(await self.run_next(), "intermediate")
            with self.sessions() as db:
                saved = db.get(PodTask, task_id).storage_context["intermediate"]
                del self.r2.objects[saved["bucket"], saved["key"]]
            outcome = "retry" if attempt == 1 else "done"
            self.assertEqual(await task_jobs.submit_task_once(task_id), outcome)
            self.assertEqual(submit.await_count, attempt)

        with self.sessions() as db:
            task = db.get(PodTask, task_id)
            self.assertEqual(task.status, TaskStatus.FAILED)
            self.assertIn("已达到自动重跑上限", task.failure_reason)
            self.assertEqual(task.storage_context["fit_restarts"], 1)
            main.retry_task(task_id, db.get(User, 1), db)
        self.assertEqual(await task_jobs.submit_task_once(task_id), "retry")
        self.assertEqual(await task_jobs.submit_task_once(task_id), "done")
        self.assertEqual(submit.await_count, 3)
        self.assertEqual(submit.await_args.args[1].template_url, "https://formal.example/white.png")

    async def test_two_stage_direct_storage_restarts_fit_once_after_object_deletion(self):
        await self.exercise_two_stage_deleted_intermediate(direct=True)

    async def test_two_stage_legacy_storage_restarts_fit_once_after_object_deletion(self):
        await self.exercise_two_stage_deleted_intermediate(direct=False)

    async def test_two_stage_fails_when_provider_reports_success_without_images(self):
        task_id, _, poll = self.print_fit_task(direct=False)
        await task_jobs.submit_task_once(task_id)
        poll.side_effect = ProviderEmptyResultError("服务商未返回图片地址")
        self.assertEqual(await result_worker.process_result(task_id), "failed")
        with self.sessions() as db:
            task = db.get(PodTask, task_id)
            self.assertEqual(task.status, TaskStatus.FAILED)
            self.assertEqual(task.result_urls, [])
            self.assertIn("未返回图片地址", task.failure_reason)

    async def test_direct_one_attempt_falls_back_without_upload_and_preserves_order(self):
        task_id, urls = self.create_task(direct=True)
        first, second = worker.claim_one(self.sessions), worker.claim_one(self.sessions)
        with patch.object(worker, "encode_webp", side_effect=[ValueError("encoding failed"),
                conversion.encode_webp(png((15, 30, 50, 90)), 5 * 1024 * 1024)]) as encoder:
            self.assertEqual(await worker.process_one(*second, self.http, self.download, self.upload, self.sessions), "original")
            with self.sessions() as db:
                task = db.get(PodTask, task_id)
                self.assertEqual(task.status, TaskStatus.PROCESSING_IMAGES)
                self.assertEqual(task.result_urls, [])
                self.assertIsNone(ai_images.source_result_url(db, task, urls[1]))
                self.assertEqual(ai_images.candidate_views(task), [])
            self.assertEqual(await worker.process_one(*first, self.http, self.download, self.upload, self.sessions), "converted")
            self.assertEqual(encoder.call_count, 2)
        with self.sessions() as db:
            task = db.get(PodTask, task_id)
            self.assertEqual(task.status, TaskStatus.AWAITING_SELECTION)
            self.assertEqual(task.result_urls[1], urls[1])
            self.assertEqual(task.result_map[0]["result_urls"], task.result_urls)
            candidates = list(db.scalars(select(AIImageCandidate).order_by(AIImageCandidate.position)))
            self.assertEqual([item.mime_type for item in candidates], ["image/webp", "image/png"])
            data = self.r2.objects["pending", candidates[0].object_key][0]
            with Image.open(BytesIO(data)) as image:
                self.assertEqual((image.format, image.size, image.getpixel((0, 0))[3]), ("WEBP", (64, 80), 90))
        self.assertEqual([method for method, _, _ in self.r2.transfers], ["GET", "GET", "PUT"])

    async def test_legacy_fallback_uploads_original_once_and_registers_for_adoption(self):
        url = "https://origin.example/item.png"
        content = png((25, 30, 50, 90))
        task_id, _ = self.create_task([url, url])
        async def download(raw_url, *, pace):
            self.assertEqual(raw_url, url)
            await pace(len(content))
            return content
        with patch.object(conversion, "_download_once", side_effect=download) as fetch, \
                patch.object(worker, "encode_webp", side_effect=OSError()) as encoder:
            self.assertEqual(await self.run_next(), "original")
        fetch.assert_awaited_once()
        encoder.assert_called_once()
        self.assertIsNone(worker.claim_one(self.sessions))
        with self.sessions() as db:
            task = db.get(PodTask, task_id)
            image = db.scalar(select(ImageFile))
            self.assertEqual(task.result_urls, [image.url, image.url])
            self.assertEqual(image.mime_type, "image/png")
            self.assertEqual(main.ingest_url(db, 1, image.url).id, image.id)
        self.assertEqual(self.upload.total_bytes, len(content))

    async def test_reclaims_saved_output_without_another_encode_or_body_transfer(self):
        task_id, _ = self.create_task(["https://origin.example/item.png"])
        identity, work = worker.claim_one(self.sessions)
        storage = conversion.ConversionStorage(work.context, work.company_id, self.http, self.download, self.upload)
        self.r2.interrupt_after_put = True
        with patch.object(conversion, "_download_once", return_value=png((15, 30, 50, 90))), \
                patch.object(worker, "encode_webp", wraps=conversion.encode_webp) as encoder:
            output = await worker.produce(identity, work, storage, self.sessions)
            self.assertEqual(output["kind"], "converted")
            worker.checkpoint(identity, {"lease_expires_at": datetime.utcnow() - timedelta(seconds=1)}, self.sessions)
            self.assertEqual(await self.run_next(), "converted")
            encoder.assert_called_once()
        self.assertEqual(len(self.r2.transfers), 1)
        with self.sessions() as db:
            self.assertEqual(db.get(PodTask, task_id).result_urls, [output["url"]])

    async def test_crash_after_reserving_encode_opportunity_uses_original(self):
        self.create_task(["https://origin.example/item.png"])
        identity, _ = worker.claim_one(self.sessions)
        worker.checkpoint(identity, {"original_only": True}, self.sessions)
        worker.checkpoint(identity, {"lease_expires_at": datetime.utcnow() - timedelta(seconds=1)}, self.sessions)
        with patch.object(conversion, "_download_once", return_value=png((25, 0, 0, 10))), \
                patch.object(worker, "encode_webp") as encoder:
            self.assertEqual(await self.run_next(), "original")
            encoder.assert_not_called()

    async def test_invalid_original_requires_regeneration_and_never_enters_review(self):
        task_id, _ = self.create_task(["https://origin.example/item.png"])
        with patch.object(conversion, "_download_once", return_value=b"not an image"), \
                patch.object(worker, "encode_webp") as encoder:
            self.assertEqual(await self.run_next(), "failed")
            encoder.assert_not_called()
        with self.sessions() as db:
            task = db.get(PodTask, task_id)
            self.assertEqual(task.status, TaskStatus.FAILED)
            self.assertEqual(task.result_urls, [])
            self.assertEqual(task.failure_reason, worker.PUBLIC_FAILURE)
            self.assertEqual(worker.failed_conversion_tasks(db, [task]), {task_id})
            self.assertIn("原图损坏", main.admin_image_conversion_issues(page=1, db=db)["items"][0]["reason"])
            with self.assertRaises(HTTPException) as raised:
                main.requeue_failed_tasks(db, [task], regenerate=False)
            self.assertEqual(raised.exception.status_code, 409)

    async def test_legacy_uses_provider_original_when_both_uploads_fail(self):
        task_id, urls = self.create_task(["https://origin.example/item.png"])
        content = png((15, 30, 50, 90))
        with patch.object(conversion, "_download_once", return_value=content), \
                patch.object(conversion.ConversionStorage, "store", new=AsyncMock(side_effect=OSError())), \
                patch.object(worker, "encode_webp", wraps=conversion.encode_webp) as encoder:
            self.assertEqual(await self.run_next(), "original")
            encoder.assert_called_once()
        with self.sessions() as db:
            task = db.get(PodTask, task_id)
            self.assertEqual((task.status, task.result_urls, task.failure_reason), (TaskStatus.AWAITING_SELECTION, urls, None))
            self.assertIsNone(db.scalar(select(ImageFile)))
            issue = main.admin_image_conversion_issues(page=1, db=db)["items"][0]
            self.assertIn("保存 WebP", issue["reason"])
            self.assertIn("保存原图", issue["reason"])

    async def test_direct_download_errors_publish_original_without_reencoding_or_upload(self):
        task_id, urls = self.create_task(direct=True)
        with patch.object(conversion.ConversionStorage, "read", new=AsyncMock(side_effect=[TimeoutError(), httpx.ConnectError("network")])), \
                patch.object(worker, "encode_webp") as encoder:
            self.assertEqual([await self.run_next(), await self.run_next()], ["original", "original"])
            encoder.assert_not_called()
        self.assertEqual(self.r2.transfers, [])
        with self.sessions() as db:
            task = db.get(PodTask, task_id)
            self.assertEqual((task.status, task.result_urls, task.failure_reason), (TaskStatus.AWAITING_SELECTION, urls, None))
            candidate_urls = list(db.scalars(select(AIImageCandidate.source_url).order_by(AIImageCandidate.position)))
            self.assertEqual(candidate_urls, urls)
            issues = main.admin_image_conversion_issues(page=1, db=db)["items"]
            self.assertEqual({item["reason"] for item in issues}, {"下载原图：TimeoutError", "下载原图：ConnectError"})
            self.assertTrue(all(item["outcome"] == "original" and item["task_id"] == task_id for item in issues))

    async def test_legacy_download_timeout_reuses_public_provider_url(self):
        task_id, urls = self.create_task(["https://origin.example/item.png"])
        with patch.object(conversion, "_download_once", side_effect=conversion.ImageDownloadError("连接超时", True)):
            self.assertEqual(await self.run_next(), "original")
        with self.sessions() as db:
            task = db.get(PodTask, task_id)
            self.assertEqual((task.status, task.result_urls), (TaskStatus.AWAITING_SELECTION, urls))

    async def test_direct_original_removed_at_download_cannot_be_published(self):
        task_id, _ = self.create_task(direct=True)
        with patch.object(conversion.ConversionStorage, "read", new=AsyncMock(
                side_effect=conversion.ProcessingError("原图已不存在", source_unavailable=True))):
            self.assertEqual([await self.run_next(), await self.run_next()], ["failed", "failed"])
        with self.sessions() as db:
            task = db.get(PodTask, task_id)
            self.assertEqual((task.status, task.result_urls), (TaskStatus.FAILED, []))

    async def test_worker_startup_repairs_historical_direct_failure_once(self):
        task_id, urls = self.create_task(direct=True)
        with self.sessions() as db:
            task = db.get(PodTask, task_id)
            storage = conversion.ConversionStorage(task.storage_context, task.company_id, self.http, self.download, self.upload)
            for image in db.scalars(select(AIImageConversion).where(AIImageConversion.task_id == task_id)):
                image.source = await storage.source_metadata(urls[image.position])
                image.state, image.error, image.finished_at = "failed", worker.LEGACY_TRANSFER_ERROR, datetime.utcnow()
            task.status, task.failure_reason = TaskStatus.FAILED, worker.LEGACY_TRANSFER_ERROR
            db.commit()
        self.assertEqual(worker.restore_direct_fallbacks(self.sessions), 1)
        self.assertEqual(worker.restore_direct_fallbacks(self.sessions), 0)
        self.assertEqual(self.r2.transfers, [])
        with self.sessions() as db:
            task = db.get(PodTask, task_id)
            self.assertEqual((task.status, task.result_urls, task.failure_reason), (TaskStatus.AWAITING_SELECTION, urls, None))
            self.assertEqual(len(main.admin_image_conversion_issues(page=1, db=db)["items"]), 2)

    async def test_transfers_share_bandwidth_and_wait_excludes_network_timeout(self):
        limit = conversion.BandwidthLimit(1)
        starting = asyncio.get_running_loop().time()
        await asyncio.gather(limit.take(2500), limit.take(2500))
        self.assertGreaterEqual(asyncio.get_running_loop().time() - starting, .038)
        self.assertEqual(limit.total_bytes, 5000)
        async with asyncio.timeout(.05) as deadline:
            body = await conversion.read_image_body(httpx.Response(200, content=b"sample"), 100, deadline,
                lambda size: asyncio.sleep(.08))
        self.assertEqual(body, b"sample")
