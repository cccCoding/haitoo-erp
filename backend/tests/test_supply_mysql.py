"""可选真实 MySQL 回归；只允许专用临时数据库，不操作业务库。"""
import asyncio
import hashlib
import json
import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import BytesIO
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import create_engine, inspect, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.models import Company, Role, SupplyJob, SupplyJobMaterial, SupplyStrategy, User
from app.supply_common import now


@unittest.skipUnless(os.getenv("SUPPLY_TEST_DATABASE_URL"), "需要专用 MySQL 测试连接")
class SupplyMysqlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = make_url(os.environ["SUPPLY_TEST_DATABASE_URL"])
        if url.get_backend_name() not in {"mysql", "mariadb"} or not (url.database or "").startswith("haitoo_supply_validation_"):
            raise RuntimeError("货盘 MySQL 测试仅允许 haitoo_supply_validation_ 前缀的临时数据库")
        cls.engine = create_engine(url, pool_pre_ping=True)
        cls.sessions = sessionmaker(bind=cls.engine, autoflush=False)
        from app.db_migrate import upgrade_database
        with cls.engine.begin() as connection:
            upgrade_database(connection)

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()

    def setUp(self):
        self.extra_company_ids = []
        key = uuid4().hex
        with self.sessions() as db:
            company = Company(name=f"Supply test {key}")
            db.add(company); db.flush()
            self.company_id = company.id
            members = [User(company_id=company.id, role=Role.MEMBER, supply_admin=True,
                name="Worker", email=f"{key}-{index}@example.com", password_hash="test") for index in range(3)]
            db.add_all(members); db.flush()
            self.user_ids = [member.id for member in members]
            db.commit()

    def tearDown(self):
        with self.sessions() as db:
            db.execute(update(SupplyJob).where(SupplyJob.company_id.in_(
                [self.company_id, *self.extra_company_ids])).values(state="cancelled"))
            db.commit()

    def job(self, index=0):
        with self.sessions() as db:
            item = SupplyJob(company_id=self.company_id, user_id=self.user_ids[index], strategy_id=1,
                template_id=1, category_catalog_id=1, idempotency_key=uuid4().hex, request_hash="a" * 64,
                snapshot={}, checkpoint={}, progress={})
            db.add(item); db.commit()
            return item.id

    def test_real_migration_and_external_role(self):
        with self.sessions() as db:
            user = User(company_id=self.company_id, name="Supply", email=f"{uuid4().hex}@example.com",
                password_hash="test", role=Role.SUPPLY_USER, supply_expires_at=now() + timedelta(days=30))
            db.add(user); db.commit()
            self.assertEqual(db.execute(text("SELECT role FROM users WHERE id=:id"), {"id": user.id}).scalar_one(), "SUPPLY_USER")
            from app.schema_version import schema_heads
            with self.engine.connect() as connection:
                current, expected = schema_heads(connection)
                self.assertEqual(current, expected)
        columns = {column["name"]: column for column in inspect(self.engine).get_columns("supply_jobs")}
        self.assertNotIn("download_revoked", columns)
        self.assertNotIn("category_blob", columns)
        self.assertEqual(str(columns["export_blob"]["type"]), "MEDIUMBLOB")
        self.assertNotIn("matrix_allocations", inspect(self.engine).get_table_names())
        material_columns = {column["name"] for column in inspect(self.engine).get_columns("supply_job_materials")}
        self.assertIn("sku", material_columns)

    def test_overlapping_personal_title_imports_save_one_copy(self):
        from app.models import ProductTemplate, SupplyPersonalTitle
        from app.supply_catalog import PersonalTitleBatch, add_personal_titles

        with self.sessions.begin() as db:
            template = ProductTemplate(company_id=self.company_id, name="个人标题并发测试", supply_public=True)
            db.add(template)
            db.flush()
            template_id = template.id
        barrier = threading.Barrier(2)
        payload = PersonalTitleBatch(rows=[{"row": 2, "title": "Gaun Wanita Lengan Panjang Motif Bunga"}])

        def import_title(_):
            with self.sessions() as db:
                user = db.get(User, self.user_ids[0])
                barrier.wait(timeout=10)
                return add_personal_titles(template_id, "MY", payload, user, db)["added"]

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(import_title, range(2))), [0, 1])
        with self.sessions() as db:
            titles = db.scalars(select(SupplyPersonalTitle).where(SupplyPersonalTitle.template_id == template_id)).all()
            self.assertEqual(len(titles), 1)

    def test_concurrent_template_import_and_streaming_selection(self):
        from app.models import ProductTemplate
        from app.supply_catalog import (SyncInput, PersonalTitleBatch, CopyTitlesInput, add_shared, copy_shared,
                                        shared_titles, sync_titles)
        from app.supply_personal_titles import choose_titles

        with self.sessions.begin() as db:
            template = ProductTemplate(company_id=self.company_id, name="模板标题测试", supply_public=True)
            db.add(template)
            db.flush()
            key = template.id
        with self.sessions() as db:
            user = db.get(User, self.user_ids[0])
            add_shared(key, "MY", PersonalTitleBatch(rows=[
                {"row": i, "title": f"Gaun Wanita Lengan Panjang Motif Bunga {i}"} for i in range(1, 512)
            ]), user, db)
            version = shared_titles(key, "MY", page=1, page_size=20, user=user, db=db)["version"]
            sync_titles(SyncInput(template_ids=[key], site="MY", enabled=True), user, db)
        barrier = threading.Barrier(2)

        def copy_titles(_):
            with self.sessions() as db:
                user = db.get(User, self.user_ids[0])
                barrier.wait(timeout=10)
                return copy_shared(key, "MY", CopyTitlesInput(all_version=version), user, db)["added"]

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(copy_titles, range(2))), [0, 511])
        with self.sessions() as db:
            user = db.get(User, self.user_ids[0])
            result = choose_titles(db, user, dict(template_id=key, title_mode="my_titles", link_count=30))
            self.assertEqual(result["available_count"], 511)
            self.assertEqual({t["title_origin"] for t in result["titles"]}, {"personal"})

    def test_concurrent_personal_additions_respect_last_slot(self):
        from app.models import ProductTemplate
        from app.supply_catalog import PersonalTitleBatch, add_personal_titles

        with self.sessions.begin() as db:
            template = ProductTemplate(company_id=self.company_id, name="标题上限并发测试", supply_public=True)
            db.add(template)
            db.flush()
            key = template.id
        barrier = threading.Barrier(2)

        def attempt(index):
            with self.sessions() as db:
                user = db.get(User, self.user_ids[0])
                payload = PersonalTitleBatch(rows=[{"row": 1, "title": f"Gaun Wanita Motif Lengan Panjang {index}"}])
                barrier.wait(timeout=10)
                try:
                    return add_personal_titles(key, "MY", payload, user, db)["added"]
                except HTTPException as exc:
                    return exc.status_code

        with patch("app.supply_personal_titles.PERSONAL_LIMIT", 1), ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(attempt, range(2))), [1, 422])

    def test_parallel_matrix_and_manual_submissions_allow_one_active_task(self):
        from app.hub_v5 import listing
        from app.hub_v5.models import MatrixCompany, MatrixItem, MatrixRun
        from app.supply_catalog import JobInput, submit_job

        user_id = self.user_ids[0]
        with self.sessions.begin() as db:
            db.get(User, user_id).role = Role.COMPANY_ADMIN
            db.add(MatrixCompany(company_id=self.company_id, enabled=True, listing_enabled=True))
            parameters = {"sku_count": 5, "link_count": 10, "template_id": 1, "category_catalog_id": 1}
            strategy = SupplyStrategy(company_id=self.company_id, user_id=user_id, name="Quota", parameters=parameters)
            db.add(strategy)
            db.flush()
            strategy_id = strategy.id
            run = MatrixRun(company_id=self.company_id, owner_id=user_id, agent_id=1, plan_revision=1,
                idempotency_key="matrix-quota", request_hash="a" * 64, frozen={
                    "config": {"tasks": ["listing.catalog"]},
                    "strategies": {"MY": {"strategy_id": strategy.id, "name": strategy.name, "parameters": parameters}},
                    "environments": [{"id": 1, "site": "MY", "shop_type": "cross_border"}],
                })
            db.add(run)
            db.flush()
            item = MatrixItem(company_id=self.company_id, run_id=run.id, environment_id=1, agent_id=1,
                              shop_id=1, status="running")
            db.add(item)
            db.flush()
            run_id, item_id = run.id, item.id

        barrier = threading.Barrier(2)

        def enqueue(source):
            with self.sessions() as db:
                actor = db.get(User, user_id)
                barrier.wait(timeout=10)
                if source == "manual":
                    try:
                        return submit_job(JobInput(strategy_id=strategy_id, idempotency_key="manual-quota"), actor, db)["id"]
                    except HTTPException as exc:
                        self.assertEqual(exc.status_code, 409)
                        return None
                job = listing.enqueue(db, db.get(MatrixItem, item_id), db.get(MatrixRun, run_id))
                db.commit()
                return job.id if job else None

        with ThreadPoolExecutor(max_workers=2) as pool:
            identities = [result for result in pool.map(enqueue, ("manual", "matrix")) if result is not None]
        self.assertEqual(len(identities), 1, identities)
        with self.sessions.begin() as db:
            jobs = db.scalars(select(SupplyJob).where(SupplyJob.company_id == self.company_id)).all()
            self.assertEqual([job.id for job in jobs], identities)
            self.assertEqual(jobs[0].checkpoint, {})
            jobs[0].state = "retry_wait"

        with self.sessions() as db:
            with self.assertRaises(HTTPException) as blocked:
                submit_job(JobInput(strategy_id=strategy_id, idempotency_key="while-retrying"), db.get(User, user_id), db)
            self.assertEqual(blocked.exception.status_code, 409)
            db.rollback()
            row = db.get(MatrixItem, item_id)
            if not row.supply_job_id:
                self.assertIsNone(listing.enqueue(db, row, db.get(MatrixRun, run_id)))
                self.assertEqual(row.stage, "waiting_supply")

    def test_00_cutover_replays_legacy_history(self):
        from alembic import command
        from contextlib import redirect_stdout
        from io import StringIO
        from sqlalchemy import MetaData, Table
        from app.hub_v5.models import MatrixItem, MatrixPreview, MatrixRun
        from app.schema_version import alembic_config
        from app.supply_catalog import download
        from app.supply_quota import sku_use_counts
        from scripts.clear_completed_supply_snapshots import cutover

        content = b"historical Excel bytes"
        with self.engine.begin() as connection:
            command.downgrade(alembic_config(connection), "20261127_92")
            connection.execute(text("""INSERT INTO supply_jobs
                (company_id,user_id,idempotency_key,request_hash,template_id,category_catalog_id,category_blob,
                 snapshot,checkpoint,progress,state,stage,created_at,output_key)
                VALUES (:company,:owner,'old-live-test','hash',1,1,:blob,:snapshot,:checkpoint,'{}',
                        'completed','completed',UTC_TIMESTAMP(),'retained-file')"""),
                {"company": self.company_id, "owner": self.user_ids[0], "blob": b"old",
                 "snapshot": json.dumps({"candidates": [{"sku": "S1"}], "title_profile": {"keywords": []},
                                         "strategy": {"name": "原策略", "link_count": 1}}),
                 "checkpoint": json.dumps({"quota_version": 1, "links": [{"index": 0, "combination_hash": "old"}]})})
            identity = connection.scalar(text("SELECT LAST_INSERT_ID()"))
            key = f"supply-exports/company/{self.company_id}/jobs/{identity}/1/{'a' * 32}.xlsx"
            connection.execute(text("""UPDATE supply_jobs SET output_key=:key, output_size=:size,
                output_sha256=:sha, output_expires_at=:expires WHERE id=:id"""),
                {"key": key, "size": len(content), "sha": hashlib.sha256(content).hexdigest(),
                 "expires": now() + timedelta(days=1), "id": identity})
            connection.execute(text("""INSERT INTO supply_job_materials
                (company_id,job_id,material_id,sku,version_hash,link_index,successful)
                VALUES (:company,:job,1,'S1','a',0,1), (:company,:job,2,'S2','a',0,0),
                       (:company,:job,1,'S1','a',-1,0), (:company,:job+1000000,3,'S3','a',-1,0),
                       (:company,:job,4,'S4','a',-1,0)"""),
                {"company": self.company_id, "job": identity})
            payload = {"config": {"tasks": ["listing.catalog"]}, "strategies": {"MY": {
                "strategy_id": 1, "name": "旧策略", "parameters": {"template_id": 1},
                "candidates": [{"sku": "S1"}], "category_blob": "b2xk"}}}
            run = connection.execute(MatrixRun.__table__.insert().values(company_id=self.company_id,
                owner_id=self.user_ids[0], agent_id=1, plan_revision=1, idempotency_key="old-cutover",
                request_hash="old", frozen=payload, status="succeeded")).inserted_primary_key[0]
            item = connection.execute(MatrixItem.__table__.insert().values(company_id=self.company_id,
                run_id=run, environment_id=1, agent_id=1, shop_id=1, status="succeeded", submission="confirmed",
                supply_job_id=identity, result={"listing": {"accepted": [0]}})).inserted_primary_key[0]
            connection.execute(MatrixPreview.__table__.insert().values(company_id=self.company_id,
                owner_id=self.user_ids[0], revision=1, token_hash="old-cutover", payload=payload,
                expires_at=now() + timedelta(minutes=5)))
            allocations = Table("matrix_allocations", MetaData(), autoload_with=connection)
            connection.execute(allocations.insert().values(company_id=self.company_id, shop_id=1, item_id=item,
                combination_hash="old", state="confirmed", payload={"index": 0}))

        with self.sessions.begin() as db:
            db.get(MatrixItem, item).result = {}
        with self.assertRaisesRegex(RuntimeError, "缺少对应回执"):
            cutover(self.sessions, apply=True)
        with self.sessions.begin() as db:
            db.get(MatrixItem, item).result = {"listing": {"accepted": [0]}}

        expected = {"jobs": 1, "matrix_runs": 1, "matrix_previews": 1, "candidate_links": 2}
        self.assertEqual(cutover(self.sessions), expected)
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(cutover(self.sessions, apply=True, batch_size=1, candidate_batch_size=2), expected)
        self.assertIn("旧候选关联已提交 0/2 条", output.getvalue())
        self.assertIn("旧候选关联已提交 2/2 条（100.0%）", output.getvalue())
        self.assertTrue(all(value == 0 for value in cutover(self.sessions).values()))
        with self.engine.begin() as connection:
            command.upgrade(alembic_config(connection), "head")
            self.assertNotIn("category_blob", {c["name"] for c in inspect(connection).get_columns("supply_jobs")})
            self.assertFalse(inspect(connection).has_table("matrix_allocations"))
        with self.sessions() as db:
            job = db.get(SupplyJob, identity)
            self.assertEqual(job.output_key, key)
            self.assertEqual(job.snapshot, {"strategy": {"name": "原策略", "link_count": 1}})
            self.assertEqual(job.checkpoint["links"], [{"index": 0}])
            self.assertEqual(sku_use_counts(db, self.company_id, self.user_ids[0], ["S1"]), {"S1": 1})
            materials = db.execute(select(SupplyJobMaterial.sku, SupplyJobMaterial.successful).where(
                SupplyJobMaterial.company_id == self.company_id).order_by(SupplyJobMaterial.id)).all()
            self.assertEqual(materials, [("S1", True), ("S2", False), ("S3", False)])
            strategy = db.get(MatrixRun, run).frozen["strategies"]["MY"]
            self.assertEqual(set(strategy), {"strategy_id", "name", "parameters"})
            self.assertEqual(db.get(MatrixItem, item).result["listing"]["accepted"], [0])
            storage = Mock()
            storage.get_object.return_value = {"Body": BytesIO(content)}
            with patch("app.supply_files._location", return_value=(storage, "fixture-bucket")):
                response = download(identity, db.get(User, self.user_ids[0]), db)
            self.assertEqual(response.body, content)
            storage.get_object.assert_called_once_with(Bucket="fixture-bucket", Key=key)

    def test_live_worker_generates_workbook_on_mysql(self):
        from openpyxl import load_workbook
        from app.models import MaterialAsset, ProductTemplate, TiktokCategoryCatalog
        from app.supply_catalog import JobInput, StrategyInput, submit_job
        from app.supply_quota import sku_use_counts
        from app.supply_worker import claim_job, run_job
        from app.tiktok_export import TEMPLATE_PATH, listing_options
        from app.title_dictionary import category_values
        from app.title_models import TitleTemplateProfile
        from app.title_service import get_market
        from tests.image_file_helpers import index_urls

        sku_prefix = f"L{uuid4().hex[:8]}"
        with self.sessions() as db:
            template = ProductTemplate(company_id=self.company_id, name="实时货盘模板", cover_url="https://img.test/cover",
                product_description="Printed long sleeve dress", supply_public=True,
                supply_fallback_title="Printed Long Sleeve Nursing Maxi Dress", package_weight=.3,
                package_length=30, package_width=20, package_height=2, size_chart_url="https://img.test/chart.png",
                sku_specifications={"size": {"options": ["S", "M"]}})
            catalog = TiktokCategoryCatalog(company_id=self.company_id, name="实时类目", source_filename=TEMPLATE_PATH.name,
                template_type="tiktok_local", template_blob=TEMPLATE_PATH.read_bytes(), parsed_options=listing_options())
            db.add_all([template, catalog])
            db.flush()
            actor = db.get(User, self.user_ids[0])
            params = StrategyInput(name="实时策略", template_id=template.id, category_catalog_id=catalog.id,
                category_name="女士上装/女士衬衫", price="19.99", sku_count=5, link_count=10,
                attributes={"product_property/100198": "花朵"}).model_dump(mode="json")
            strategy = SupplyStrategy(company_id=self.company_id, user_id=actor.id, name=params["name"], parameters=params)
            db.add(strategy)
            market = get_market(db, self.company_id, create=True)
            category_values(db, market, ["连衣裙"])
            db.add(TitleTemplateProfile(market_id=market.id, template_id=template.id, category="连衣裙",
                gender="女", age_group="成人"))
            assets = [MaterialAsset(company_id=self.company_id, template_id=template.id, claimed_by=actor.id,
                name=f"素材{index}", sku=f"{sku_prefix}{index}", url=f"https://img.test/{index}.png", supply_listed=True)
                for index in range(20)]
            db.add_all(assets)
            index_urls(db, self.company_id, [template.size_chart_url, *(asset.url for asset in assets)])
            identity = submit_job(JobInput(strategy_id=strategy.id, idempotency_key="live-workbook"), actor, db)["id"]
            assets[0].supply_listed = False
            strategy.parameters = {**strategy.parameters, "price": "29.99"}
            db.commit()

        def upload(company_id, job_id, epoch, filename, content):
            exported.append(content)
            return {"key": f"supply-exports/company/{company_id}/jobs/{job_id}/{epoch}/{'a' * 32}.xlsx",
                    "sha256": hashlib.sha256(content).hexdigest(), "size": len(content)}

        exported = []
        with patch("app.supply_worker.upload_supply_export", side_effect=upload):
            lease = claim_job(self.sessions)
            self.assertEqual(lease[0], identity)
            asyncio.run(run_job(*lease, session_factory=self.sessions))
        with self.sessions() as db:
            job = db.get(SupplyJob, identity)
            self.assertEqual(job.state, "completed", job.error)
            self.assertNotIn("title_profile", job.snapshot)
            self.assertNotIn("candidates", job.snapshot)
            self.assertEqual(job.snapshot["strategy"]["price"], "29.99")
            counts = sku_use_counts(db, self.company_id, self.user_ids[0], [f"{sku_prefix}{index}" for index in range(20)])
            self.assertEqual(sum(counts.values()), 50)
            self.assertNotIn(f"{sku_prefix}0", counts)
        workbook = load_workbook(BytesIO(exported[0]), read_only=True)
        self.assertIn("Template", workbook.sheetnames)
        workbook.close()

    def test_statistics_with_large_snapshots_and_small_sort_buffer(self):
        from app.supply_catalog import statistics
        with self.sessions() as db:
            for index, (agent_id, state, links) in enumerate((
                (1, "completed", 10), (1, "completed", 3), (1, "failed", 7),
                (None, "completed", 2), (None, "running", 8), (2, "cancelled", 6),
            )):
                db.add(SupplyJob(company_id=self.company_id, user_id=self.user_ids[index % 3],
                    agent_id=agent_id, agent_name=f"历史代理{index}", template_id=1, category_catalog_id=1,
                    idempotency_key=uuid4().hex, request_hash="a" * 64,
                    state=state, snapshot={"strategy": {"link_count": links},
                        "candidates": [{"description": "x" * 524288}]}))
            db.commit()
        with self.sessions() as db:
            previous = db.scalar(text("SELECT @@SESSION.sort_buffer_size"))
            try:
                db.execute(text("SET SESSION sort_buffer_size = 32768"))
                result = statistics(user=db.get(User, self.user_ids[0]), db=db)
                agents = {row["agent_id"]: row for row in result["agents"]}
                self.assertEqual(result["summary"]["job_count"], 6)
                self.assertEqual(agents[1], {"agent_id": 1, "agent_name": "历史代理2", "job_count": 3,
                    "success_count": 2, "user_count": 2, "link_count": 13, "download_count": 0})
                self.assertEqual(agents[None]["link_count"], 2)
                self.assertEqual(agents[2]["link_count"], 0)
            finally:
                db.execute(text("SET SESSION sort_buffer_size = :size"), {"size": previous})

    def test_parallel_claims_respect_company_limit(self):
        from app.supply_worker import claim_job
        for index in range(3):
            self.job(index)
        barrier = threading.Barrier(3)
        def claim(index):
            barrier.wait(timeout=10)
            return claim_job(self.sessions, owner=f"mysql-worker-{index}")
        with ThreadPoolExecutor(max_workers=3) as pool:
            claims = list(pool.map(claim, range(3)))
        claimed = [value for value in claims if value]
        self.assertEqual(len(claimed), 2)
        self.assertEqual(len({value[0] for value in claimed}), 2)

    def test_one_claim_and_stale_epoch_is_fenced(self):
        from app.supply_worker import LostLease, claim_job, mutate
        identity = self.job()
        barrier = threading.Barrier(2)
        def claim(index):
            barrier.wait(timeout=10)
            return claim_job(self.sessions, owner=f"single-{index}")
        with ThreadPoolExecutor(max_workers=2) as pool:
            claims = [value for value in pool.map(claim, range(2)) if value]
        self.assertEqual(len(claims), 1)
        with self.sessions() as db:
            db.get(SupplyJob, identity).lease_expires_at = now() - timedelta(seconds=1)
            db.commit()
        replacement = claim_job(self.sessions, owner="replacement")
        self.assertEqual(replacement[0], identity)
        with self.assertRaises(LostLease):
            mutate(*claims[0], lambda db, job: setattr(job, "stage", "stale"), self.sessions)
        mutate(*replacement, lambda db, job: setattr(job, "stage", "current"), self.sessions)

    def test_large_full_company_backlog_does_not_starve_other_company(self):
        from app.supply_worker import claim_job
        self.job(0); self.job(1)
        self.assertIsNotNone(claim_job(self.sessions, owner="busy-1"))
        self.assertIsNotNone(claim_job(self.sessions, owner="busy-2"))
        with self.sessions() as db:
            for index in range(101):
                user = User(company_id=self.company_id, role=Role.MEMBER, name="Queued",
                    email=f"{uuid4().hex}@example.com", password_hash="test")
                db.add(user); db.flush()
                db.add(SupplyJob(company_id=self.company_id, user_id=user.id, strategy_id=1,
                    template_id=1, category_catalog_id=1, idempotency_key=uuid4().hex,
                    request_hash="a" * 64, snapshot={}, checkpoint={}, progress={}))
            company = Company(name=f"Other {uuid4().hex}")
            db.add(company); db.flush()
            self.extra_company_ids.append(company.id)
            user = User(company_id=company.id, role=Role.MEMBER, name="Other",
                email=f"{uuid4().hex}@example.com", password_hash="test")
            db.add(user); db.flush()
            job = SupplyJob(company_id=company.id, user_id=user.id, strategy_id=1,
                template_id=1, category_catalog_id=1, idempotency_key=uuid4().hex,
                request_hash="a" * 64, snapshot={}, checkpoint={}, progress={})
            db.add(job); db.commit()
            target = job.id
        self.assertEqual(claim_job(self.sessions, owner="other-company")[0], target)

    def test_manager_revoke_refreshes_repeatable_read_snapshot(self):
        from app.supply_catalog import lock_actor
        authenticated = threading.Event()
        def old_request():
            with self.sessions() as db:
                actor = db.get(User, self.user_ids[0])
                actor._supply_token_version = actor.token_version
                self.assertTrue(actor.supply_admin)
                authenticated.set()
                try:
                    lock_actor(db, actor, manager=True)
                except HTTPException as exc:
                    return exc.status_code
                return 200
        with self.sessions() as db:
            db.scalar(select(Company).where(Company.id == self.company_id).with_for_update())
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(old_request)
                self.assertTrue(authenticated.wait(timeout=10))
                db.get(User, self.user_ids[0]).supply_admin = False
                db.commit()
                self.assertEqual(future.result(timeout=10), 403)
