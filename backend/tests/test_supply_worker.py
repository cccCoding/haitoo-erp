"""货盘租约恢复、最终图片检查、兜底与文件完成的行为测试。"""
import asyncio
import copy
import hashlib
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
import random
import unittest
from collections import Counter
from unittest.mock import AsyncMock, patch

from openpyxl import load_workbook
from sqlalchemy import event, select

from app.ai_providers import ProviderError
from app.credentials import encrypt_secret
from app.models import (Company, MaterialAsset, MaterialStyle, SupplyJob, SupplyPersonalTitle,
                        SupplyJobMaterial, SupplyStrategy, TiktokCategoryCatalog, User, UserTemplateWhiteImage)
from app.supply_common import normalize_title
from app.supply_quota import sku_use_counts
from app.title_models import TitleRecord
if __package__:
    from .test_supply_catalog import SupplyFixture
else:
    from test_supply_catalog import SupplyFixture


class SupplyStyleSamplingTests(unittest.TestCase):
    def candidates(self, counts):
        items = []
        for style_id, count in counts:
            for _ in range(count):
                identity = len(items) + 1
                items.append({"id": identity, "sku": f"SKU{identity}", "url": f"https://img/{identity}",
                              "style_id": style_id, "name": "同名风格"})
        return items

    def test_complete_styles_are_kept_separate_and_ungrouped_are_not_used(self):
        from app.supply_worker import style_sample
        candidates = self.candidates([(1, 6), (2, 7), (None, 10)])
        original = copy.deepcopy(candidates)
        chosen_styles = set()
        for seed in range(20):
            group = style_sample(candidates, 5, random.Random(seed))
            self.assertEqual(len(group), 5)
            self.assertEqual(len({item['style_id'] for item in group}), 1)
            self.assertIsNotNone(group[0]['style_id'])
            chosen_styles.add(group[0]['style_id'])
        self.assertEqual(chosen_styles, {1, 2})
        self.assertEqual(candidates, original)
        group[0]['sku'] = 'changed'
        self.assertEqual(candidates, original)

    def test_shortfall_uses_largest_styles_before_ungrouped(self):
        from app.supply_worker import style_sample
        for counts, expected in [([(1, 3), (2, 2), (3, 1), (None, 9)], {1: 3, 2: 2}),
                                 ([(1, 2), (2, 1), (None, 9)], {1: 2, 2: 1, None: 2})]:
            for seed in range(10):
                group = style_sample(self.candidates(counts), 5, random.Random(seed))
                self.assertEqual(Counter(item['style_id'] for item in group), expected)

    def test_remaining_groups_are_recounted_after_url_conflicts(self):
        from app.supply_worker import style_sample
        candidates = self.candidates([(1, 3), (2, 2), (3, 2), (None, 6)])
        candidates[3]['url'] = candidates[0]['url']
        for seed in range(10):
            group = style_sample(candidates, 5, random.Random(seed))
            self.assertEqual(Counter(item['style_id'] for item in group), {1: 3, 3: 2})

    def test_raw_group_size_does_not_bypass_deduplication(self):
        from app.supply_worker import style_sample
        for field in ('id', 'sku', 'url'):
            candidates = self.candidates([(1, 6), (2, 5)])
            for item in candidates[:6]:
                item[field] = candidates[0][field]
            group = style_sample(candidates, 5, random.Random(3))
            self.assertEqual({item['style_id'] for item in group}, {2})
            for unique_field in ('id', 'sku', 'url'):
                self.assertEqual(len({item[unique_field] for item in group}), 5)

    def test_conflicts_can_fall_back_to_original_sampler(self):
        from app import supply_worker as worker
        candidates = [
            {'id': 1, 'sku': 'a', 'url': 'x', 'style_id': 1},
            {'id': 2, 'sku': 'b', 'url': 'y', 'style_id': 1},
            {'id': 3, 'sku': 'c', 'url': 'x', 'style_id': 2},
            {'id': 4, 'sku': 'd', 'url': 'y', 'style_id': 2},
            {'id': 5, 'sku': 'a', 'url': 'z', 'style_id': None},
        ]
        with patch.object(worker, 'distinct_sample', wraps=worker.distinct_sample) as sample:
            group = worker.style_sample(candidates, 3, random.Random(4))
        self.assertTrue(any(call.args[0] is candidates for call in sample.call_args_list))
        for field in ('id', 'sku', 'url'):
            self.assertEqual(len({item[field] for item in group}), 3)

    def test_legacy_and_unassigned_snapshots_keep_original_rng_sequence(self):
        from app.supply_worker import distinct_sample, style_sample
        for legacy in (False, True):
            candidates = self.candidates([(None, 12)])
            if legacy:
                for item in candidates:
                    item.pop('style_id')
            expected_rng, actual_rng = random.Random('seed'), random.Random('seed')
            for _ in range(10):
                self.assertEqual(style_sample(candidates, 5, actual_rng),
                                 distinct_sample(candidates, 5, expected_rng))
            self.assertEqual(actual_rng.getstate(), expected_rng.getstate())

    def test_styled_sampling_is_seeded_and_reports_true_shortfalls(self):
        from app.supply_worker import style_sample
        candidates = self.candidates([(1, 3), (2, 2), (3, 2)])
        self.assertEqual(style_sample(candidates, 5, random.Random('seed')),
                         style_sample(candidates, 5, random.Random('seed')))
        self.assertLess(len(style_sample(candidates[:3], 5, random.Random(0))), 5)


class SupplyWorkerTests(SupplyFixture, unittest.TestCase):
    def test_bothplatforms_worker_writes_selected_and_legacy_default_insurance(self):
        from app.tiktok_export import parse_listing_options

        content = (Path(__file__).parent / "fixtures/tiktok/indonesia/bothplatforms_menswear_20261026.xlsx").read_bytes()
        options = parse_listing_options(content, "tiktok_local")
        with self.sessions() as db:
            catalog = db.get(TiktokCategoryCatalog, 1)
            catalog.template_blob, catalog.parsed_options = content, options
            db.commit()
        for insurance in (None, "Mandatory"):
            with self.subTest(insurance=insurance):
                job_id = self.make_job(uid=4 if insurance is None else 7)
                with self.sessions() as db:
                    job = db.get(SupplyJob, job_id)
                    strategy = db.get(SupplyStrategy, job.strategy_id)
                    parameters = {**strategy.parameters, "category_name": options["categories"][0]["name"],
                                  "attributes": {"product_property/100198": "Embroidery"}}
                    if insurance is not None:
                        parameters["shipping_insurance"] = insurance
                    else:
                        parameters.pop("shipping_insurance", None)
                    strategy.parameters = parameters
                    db.commit()
                self.run_job(job_id)
                self.assert_completed(job_id)
                rows = self.export_rows()
                self.assertEqual(len(rows), 100)
                self.assertEqual({row["shipping_insurance"] for row in rows}, {insurance or "Optional"})

    def test_each_generated_link_uses_current_filter_flags(self):
        self.add_more_materials()
        for mode, uid in (("exclude", 4), ("include", 7), ("only", 2)):
            with self.sessions() as db:
                for asset in db.scalars(select(MaterialAsset).where(MaterialAsset.company_id == 1)):
                    asset.is_infringing = asset.id <= 20
                db.commit()
            identity = self.submit(self.create_strategy(uid=uid, infringement_filter=mode), uid=uid,
                                   key=f"filter-{mode}-job")
            # 排队期间反转侵权标记，执行时使用当前结果。
            with self.sessions() as db:
                for asset in db.scalars(select(MaterialAsset).where(MaterialAsset.company_id == 1)):
                    asset.is_infringing = not asset.is_infringing
                db.commit()
            self.run_job(identity)
            checkpoint = self.assert_completed(identity)
            for link in checkpoint["links"]:
                self.assertEqual(len(link["materials"]), 5)
                for item in link["materials"]:
                    self.assertEqual(item["is_infringing"], item["id"] > 20)
                    if mode != "include":
                        self.assertEqual(item["is_infringing"], mode == "only")

    def setUp(self):
        super().setUp()
        self.configure_supply_titles()
        self.title = AsyncMock(return_value=(
            "Gaun Wanita Lengan Panjang dengan Corak Bunga dan Potongan Longgar untuk Pemakaian Harian, "
            "Garis Leher Bulat, Labuh hingga Buku Lali, Kain Ringan dengan Lipatan Lembut dan Kemasan Jahitan Rapi"
        ))

        async def answer(api_key, instructions, data, **kwargs):
            if 'manual' in data:
                return {'attributes': [{'tag': '品类', 'value': '连衣裙', 'localized_value': 'Gaun Wanita',
                                        'evidence': '模板已确认品类', 'source': 'manual'}]}
            return {'title': await self.title()}

        self.enterContext(patch('app.title_service.ask_json', side_effect=answer))
        from app import supply_worker
        self.worker = supply_worker
        settings = supply_worker.get_settings().model_copy(update={"supply_heartbeat_seconds": 3600})
        self.enterContext(patch("app.supply_worker.get_settings", return_value=settings))
        self.enterContext(patch("app.supply_worker.RETRY_DELAYS", (0, 0, 0)))
        self.image = self.image_mock
        self.contents = []
        def upload(company, job, epoch, filename, content):
            self.contents.append(content)
            return {"key": f"supply-exports/company/{company}/jobs/{job}/{epoch}/" + "a" * 32 + ".xlsx",
                    "sha256": hashlib.sha256(content).hexdigest(), "size": len(content)}
        self.upload = self.enterContext(patch("app.supply_worker.upload_supply_export", side_effect=upload))
        self.delete = self.enterContext(patch("app.supply_worker.delete_supply_export"))
        self.enterContext(patch("app.supply_worker.list_supply_exports", return_value=[]))
        with self.sessions() as db:
            db.get(Company, 1).supply_ai_secret_encrypted = encrypt_secret("test-deepseek-key")
            db.commit()

    def assign_styles(self):
        with self.sessions() as db:
            for identity in (1, 2):
                db.add(UserTemplateWhiteImage(id=identity, company_id=1, template_id=1, user_id=2,
                    name=f'白底图{identity}', image_url=f'https://img.example/white{identity}.png'))
                db.add(MaterialStyle(id=identity, company_id=1, template_id=1, created_by=2,
                    source_white_image_id=identity, name='同名风格'))
            for asset in db.scalars(select(MaterialAsset).where(MaterialAsset.company_id == 1)):
                asset.style_id = 1 if asset.id <= 10 else 2
            db.commit()

    def make_job(self, uid=4, *, link_count=10):
        with self.sessions.begin() as db:
            parameters = self.strategy_input(link_count=link_count, stock=999, cod="Y")
            strategy = SupplyStrategy(company_id=1, user_id=uid, name=parameters["name"], parameters=parameters)
            db.add(strategy)
            db.flush()
            job = SupplyJob(company_id=1, user_id=uid, strategy_id=strategy.id, agent_id=1,
                agent_name="原代理", template_id=1, category_catalog_id=1,
                idempotency_key=f"job-{random.random()}", request_hash="a" * 64,
                snapshot={"strategy": {"name": strategy.name}, "user_name": "用户"})
            db.add(job)
            db.flush()
            return job.id

    def run_job(self, identity):
        claimed = self.worker.claim_job(self.sessions, owner="test-worker")
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed[0], identity)
        asyncio.run(self.worker.run_job(*claimed, session_factory=self.sessions))

    def assert_completed(self, identity):
        with self.sessions() as db:
            job = db.get(SupplyJob, identity)
            self.assertEqual(job.state, "completed", job.error)
            self.assertNotIn("candidates", job.snapshot)
            self.assertNotIn("title_profile", job.snapshot)
            self.assertIsNone(job.export_blob)
            self.assertEqual(job.output_size, len(self.contents[-1]))
            self.assertIsNone(job.lease_owner)
            self.assertEqual(db.query(SupplyJobMaterial).filter_by(job_id=identity, successful=True).count(), 50)
            return copy.deepcopy(job.checkpoint)

    def export_rows(self):
        book = load_workbook(BytesIO(self.contents[-1]), read_only=True, data_only=False)
        sheet = book["Template"]
        iterator = sheet.iter_rows(values_only=True)
        headers = next(iterator)
        fields = {str(value): index for index, value in enumerate(headers) if value}
        rows = [dict((field, row[index]) for field, index in fields.items())
                for row in sheet.iter_rows(min_row=7, max_row=106, values_only=True)]
        book.close()
        return rows

    def test_personal_titles_are_required_and_exported_verbatim_from_the_snapshot(self):
        from app.title_models import TitleTemplateProfile
        from app.tiktok_export import FIELD_PRODUCT_NAME

        path = "/supply/templates/1/my-titles"
        config = {"uid": 4, "params": {"site": "MY"}}
        strategy = self.create_strategy(title_mode="my_titles")
        titles = [f"Gaun Wanita  Lengan Panjang Motif Bunga {index}" for index in range(11)]
        titles[0] = "=Gaun Wanita  Lengan Panjang Motif Bunga"
        rows = [{"row": index, "title": title} for index, title in enumerate(titles, 1)]
        self.assertEqual(self.request("POST", path, json={"rows": rows[:9]}, **config).json()["added"], 9)
        request = {"strategy_id": strategy, "idempotency_key": "personal-snapshot-test"}
        blocked = self.request("POST", "/supply/jobs", uid=4, json=request)
        self.assertEqual(blocked.status_code, 422, blocked.text)
        self.assertIn("还需补充 1 条", blocked.json()["detail"])
        self.assertEqual(self.request("POST", path, json={"rows": rows[9:]}, **config).json()["added"], 2)
        response = self.request("POST", "/supply/jobs", uid=4, json=request)
        self.assertEqual(response.status_code, 200, response.text)
        identity = response.json()["id"]
        with self.sessions.begin() as db:
            selection = db.get(SupplyJob, identity).snapshot["title_selection"]
            selected = [row["title"] for row in selection["titles"]]
            self.assertEqual(len(set(selected)), 10)
            self.assertTrue(set(selected) < set(titles))
            db.delete(db.scalar(select(TitleTemplateProfile)))
            db.get(Company, 1).supply_ai_secret_encrypted = None
            for row in db.scalars(select(SupplyPersonalTitle)):
                db.delete(row)
        repeated = self.request("POST", "/supply/jobs", uid=4, json=request)
        self.assertEqual(repeated.status_code, 200, repeated.text)
        self.assertEqual(repeated.json()["id"], identity)
        upload = self.upload.side_effect
        self.upload.side_effect = ValueError("暂时无法上传")
        self.run_job(identity)
        with self.sessions() as db:
            job = db.get(SupplyJob, identity)
            self.assertEqual(job.state, "retry_wait", job.error)
            first_bytes = bytes(job.export_blob)
        self.upload.side_effect = upload
        self.run_job(identity)
        self.assertEqual(self.contents[-1], first_bytes)
        links = self.assert_completed(identity)["links"]
        self.assertEqual([link["title"] for link in links], selected)
        self.assertEqual({link["title_source"] for link in links}, {"my_titles"})
        self.assertEqual([row[FIELD_PRODUCT_NAME] for row in self.export_rows()],
                         [title for title in selected for _ in range(10)])
        self.title.assert_not_awaited()
        with patch("app.supply_files.read_supply_export", return_value=self.contents[-1]):
            download = self.request("GET", f"/supply/jobs/{identity}/download", uid=4)
        self.assertEqual(download.status_code, 200, download.text if download.status_code != 200 else "")
        self.assertEqual(download.content, self.contents[-1])

    def test_personal_title_job_requires_resubmission_if_link_count_changes(self):
        path = "/supply/templates/1/my-titles"
        rows = [{"row": index, "title": f"Gaun Wanita Lengan Panjang Motif Bunga {index}"} for index in range(1, 11)]
        self.assertEqual(self.request("POST", path, json={"rows": rows}, uid=4, params={"site": "MY"}).json()["added"], 10)
        strategy = self.create_strategy(title_mode="my_titles")
        identity = self.submit(strategy)
        with self.sessions.begin() as db:
            item = db.get(SupplyStrategy, strategy)
            item.parameters = {**item.parameters, "link_count": 11}
        self.run_job(identity)
        with self.sessions() as db:
            job = db.get(SupplyJob, identity)
            self.assertEqual(job.state, "failed")
            self.assertIn("请重新提交", job.error)
        self.upload.assert_not_called()

    def test_lease_reclaim_and_fencing_prevent_old_worker_from_committing(self):
        identity = self.make_job()
        first = self.worker.claim_job(self.sessions, owner="worker-a")
        self.assertIsNone(self.worker.claim_job(self.sessions, owner="worker-b"))
        with self.sessions() as db:
            db.get(SupplyJob, identity).lease_expires_at = datetime.utcnow() - timedelta(seconds=1)
            db.commit()
        second = self.worker.claim_job(self.sessions, owner="worker-b")
        self.assertEqual(second[0], identity)
        self.assertGreater(second[1], first[1])
        with self.assertRaises(self.worker.LostLease):
            self.worker.mutate(*first, lambda db, job: setattr(job, "state", "completed"), session_factory=self.sessions)
        self.worker.mutate(*second, lambda db, job: setattr(job, "stage", "new-owner"), session_factory=self.sessions)
        with self.sessions() as db:
            self.assertEqual(db.get(SupplyJob, identity).stage, "new-owner")

    def test_company_concurrency_and_ineligible_accounts(self):
        first, second, third = self.make_job(), self.make_job(uid=7), self.make_job(uid=2)
        self.assertEqual(self.worker.claim_job(self.sessions, owner="worker-a")[0], first)
        self.assertEqual(self.worker.claim_job(self.sessions, owner="worker-b")[0], second)
        self.assertIsNone(self.worker.claim_job(self.sessions, owner="worker-c"))
        with self.sessions() as db:
            db.get(User, 4).supply_expires_at = datetime.utcnow() - timedelta(seconds=1)
            db.get(User, 7).is_active = False
            db.get(SupplyJob, first).export_blob = b"unfinished-export"
            db.get(SupplyJob, second).export_blob = b"unfinished-export"
            db.commit()
        self.worker.cancel_ineligible_jobs(self.sessions)
        with self.sessions() as db:
            self.assertEqual(db.get(SupplyJob, first).state, "cancelled")
            self.assertEqual(db.get(SupplyJob, second).state, "cancelled")
            self.assertIsNone(db.get(SupplyJob, first).export_blob)
            self.assertIsNone(db.get(SupplyJob, second).export_blob)
        self.assertEqual(self.worker.claim_job(self.sessions, owner="worker-c")[0], third)

    def test_worker_reads_large_job_fields_only_for_the_stage_that_needs_them(self):
        identity, cancelled = self.make_job(), self.make_job(uid=7)
        large_value = "x" * (512 * 1024)
        with self.sessions() as db:
            job = db.get(SupplyJob, identity)
            job.snapshot = {**job.snapshot, "projection_probe": large_value}
            db.get(User, 7).is_active = False
            db.get(SupplyJob, cancelled).export_blob = large_value.encode()
            db.commit()

        reads = []
        large_columns = {"snapshot", "category_blob", "checkpoint", "export_blob"}

        def capture(_conn, cursor, statement, _params, _context, _executemany):
            if "\nFROM supply_jobs" in statement and cursor.description:
                reads.append({column[0].removeprefix("supply_jobs_") for column in cursor.description})

        event.listen(self.engine, "after_cursor_execute", capture)
        try:
            self.worker.cancel_ineligible_jobs(self.sessions)
            lease = self.worker.claim_job(self.sessions, owner="projection-test")
            self.assertIsNotNone(lease)
            self.assertEqual(lease[0], identity)
            extended_until = self.worker.now() + timedelta(seconds=60)
            self.worker.mutate(*lease, lambda db, job: setattr(job, "lease_expires_at", extended_until), self.sessions)
            self.assertIn({"id", "user_id", "lease_epoch"}, reads)
            self.assertIn({"id", "user_id", "state", "lease_epoch", "lease_expires_at", "available_at"}, reads)
            self.assertTrue(all(not columns & large_columns for columns in reads), reads)

            reads.clear()
            self.worker.checkpoint(*lease, lambda value, db, job: value.update(projection_probe=True), self.sessions)
            self.assertEqual([columns & large_columns for columns in reads], [set(), {"checkpoint"}])

            reads.clear()
            asyncio.run(self.worker.run_job(*lease, session_factory=self.sessions))
        finally:
            event.remove(self.engine, "after_cursor_execute", capture)

        self.assertEqual(sum("snapshot" in columns for columns in reads), 1)
        self.assertEqual(sum("export_blob" in columns for columns in reads), 1)
        self.assertTrue(all("category_blob" not in columns for columns in reads))
        self.assertIn({"state", "lease_epoch"}, reads)
        self.assert_completed(identity)
        with self.sessions() as db:
            job = db.get(SupplyJob, cancelled)
            self.assertEqual(job.state, "cancelled")
            self.assertIsNone(job.export_blob)

    def test_execution_reads_updated_strategy_and_excludes_unlisted_material(self):
        identity = self.make_job()
        with self.sessions.begin() as db:
            job = db.get(SupplyJob, identity)
            strategy = db.get(SupplyStrategy, job.strategy_id)
            strategy.parameters = {**strategy.parameters, "price": "29.99"}
            db.get(MaterialAsset, 1).supply_listed = False
        self.run_job(identity)
        state = self.assert_completed(identity)
        self.assertNotIn(1, {item["id"] for link in state["links"] for item in link["materials"]})
        self.assertEqual({str(row["price"]) for row in self.export_rows()}, {"29.99"})

    def test_existing_link_checkpoint_is_exported_without_resampling(self):
        self.assign_styles()
        identity = self.submit()
        self.prepare_supply(identity)
        with self.sessions.begin() as db:
            links = copy.deepcopy(db.get(SupplyJob, identity).checkpoint["links"])
            for asset in db.scalars(select(MaterialAsset).where(MaterialAsset.company_id == 1)):
                asset.style_id = None
                asset.supply_listed = False
        with patch.object(self.worker, "eligible_materials", side_effect=AssertionError("不应重新选图")):
            self.run_job(identity)
        state = self.assert_completed(identity)
        self.assertEqual([link["materials"] for link in state["links"]], [link["materials"] for link in links])

    def test_missing_sources_fail_without_upload_or_usage(self):
        for source, expected in ((SupplyStrategy, "货盘策略已删除"), (TiktokCategoryCatalog, "类目模板已删除")):
            identity = self.make_job()
            if source is TiktokCategoryCatalog:
                self.prepare_supply(identity)
            with self.sessions.begin() as db:
                job = db.get(SupplyJob, identity)
                db.delete(db.get(source, job.strategy_id if source is SupplyStrategy else job.category_catalog_id))
            self.run_job(identity)
            with self.sessions() as db:
                job = db.get(SupplyJob, identity)
                self.assertEqual(job.state, "failed")
                self.assertIn(expected, job.error)
                self.assertNotIn("title_profile", job.snapshot)
                self.assertEqual(db.query(SupplyJobMaterial).filter_by(job_id=identity).count(), 0)
        self.upload.assert_not_called()

    def test_completion_only_counts_quota_at_first_selection(self):
        identity = self.submit()
        with patch.object(self.worker, "sku_use_counts", wraps=sku_use_counts) as counts:
            self.run_job(identity)
        self.assert_completed(identity)
        counts.assert_called_once()
        with self.sessions() as db:
            self.assertEqual(db.query(SupplyJobMaterial).filter_by(job_id=identity).count(), 50)

    def test_title_failure_has_durable_four_call_budget_then_fallback(self):
        identity = self.make_job()
        self.title.side_effect = ProviderError("provider failed")
        self.run_job(identity)
        state = self.assert_completed(identity)
        self.assertEqual(self.title.call_count, 40)
        with self.sessions() as db:
            records = [db.get(TitleRecord, link['generation_id']) for link in state['links']]
            self.assertTrue(all(record.attempts == 4 and record.source == 'fallback' for record in records))
        self.assertEqual([link["title"] for link in state["links"]], [
            f"Printed Long Sleeve Nursing Maxi Dress - L{index:02d}" for index in range(1, 11)])
        self.assertEqual(len({normalize_title(link["title"]) for link in state["links"]}), 10)










    def test_upload_retry_reuses_excel_without_regenerating_or_rechecking(self):
        self.assign_styles()
        identity = self.make_job()
        upload = self.upload.side_effect
        self.upload.side_effect = ValueError("storage outage")
        self.run_job(identity)
        first_titles, first_images = self.title.call_count, self.image.call_count
        with self.sessions() as db:
            job = db.get(SupplyJob, identity)
            self.assertEqual(job.state, "retry_wait", job.error)
            snapshot = copy.deepcopy(job.snapshot)
            self.assertNotIn("candidates", snapshot)
            self.assertTrue(snapshot.pop("title_profile"))
            self.assertIsNotNone(job.export_blob)
            self.assertEqual(job.upload_attempts, 1)
            first_bytes = bytes(job.export_blob)
            first_links = copy.deepcopy(job.checkpoint['links'])
            job.available_at = datetime.utcnow() - timedelta(seconds=1)
            db.delete(db.get(TiktokCategoryCatalog, job.category_catalog_id))
            db.commit()
        self.upload.side_effect = upload
        with patch.object(self.worker, 'sku_use_counts', side_effect=AssertionError('重试不能重新查额度')):
            self.run_job(identity)
        state = self.assert_completed(identity)
        self.assertEqual(state['links'], first_links)
        self.assertEqual(self.contents[-1], first_bytes)
        self.assertEqual(self.title.call_count, first_titles)
        self.assertEqual(self.image.call_count, first_images)
        with self.sessions() as db:
            job = db.get(SupplyJob, identity)
            self.assertEqual(job.snapshot, snapshot)
            self.assertEqual(job.upload_attempts, 2)
            counts = sku_use_counts(db, 1, 4, [item['sku'] for link in state['links'] for item in link['materials']])
            self.assertEqual(sum(counts.values()), 50)
            self.assertLessEqual(max(counts.values()), 3)

    def test_four_upload_failures_end_task_without_success_statistics(self):
        identity = self.make_job()
        self.upload.side_effect = ValueError("storage outage")
        for attempt in range(4):
            self.run_job(identity)
            with self.sessions() as db:
                job = db.get(SupplyJob, identity)
                self.assertEqual(job.upload_attempts, attempt + 1)
                self.assertEqual(job.state, "failed" if attempt == 3 else "retry_wait")
                self.assertEqual(db.query(SupplyJobMaterial).filter_by(job_id=identity, successful=True).count(), 0)
        self.assertEqual(self.upload.call_count, 4)
        self.assertEqual(self.title.call_count, 10)
        urls = [call.args[0] for call in self.image.call_args_list]
        self.assertEqual(len(urls), len(set(urls)))
        with self.sessions() as db:
            self.assertIsNone(db.get(SupplyJob, identity).export_blob)

    def test_user_cancellation_after_upload_prevents_completion_and_deletes_orphan(self):
        identity = self.make_job()
        upload = self.upload.side_effect
        def cancel_after_upload(company, job_id, epoch, filename, content):
            result = upload(company, job_id, epoch, filename, content)
            response = self.request("POST", f"/supply/jobs/{job_id}/cancel", uid=4)
            self.assertEqual(response.status_code, 200, response.text)
            return result
        self.upload.side_effect = cancel_after_upload
        self.run_job(identity)
        with self.sessions() as db:
            job = db.get(SupplyJob, identity)
            self.assertEqual(job.state, "cancelled")
            self.assertIsNone(job.output_key)
            self.assertEqual(db.query(SupplyJobMaterial).filter_by(job_id=identity, successful=True).count(), 0)
        self.delete.assert_called_once()


    def test_file_cleanup_keeps_task_metadata_and_skips_live_referenced_files(self):
        expired, retained = self.make_job(), self.make_job(uid=7)
        expired_key = f"supply-exports/company/1/jobs/{expired}/1/" + "a" * 32 + ".xlsx"
        retained_key = f"supply-exports/company/1/jobs/{retained}/1/" + "b" * 32 + ".xlsx"
        orphan_key = "supply-exports/company/1/jobs/999/1/" + "c" * 32 + ".xlsx"
        with self.sessions() as db:
            for identity, key, delta in ((expired, expired_key, -1), (retained, retained_key, 1)):
                job = db.get(SupplyJob, identity)
                job.state, job.output_key = "completed", key
                job.output_expires_at = datetime.utcnow() + timedelta(days=delta)
            db.commit()
        with patch("app.supply_worker.list_supply_exports", return_value=[retained_key, orphan_key]):
            self.worker.cleanup_exports(self.sessions)
        self.assertEqual({call.args[0] for call in self.delete.call_args_list}, {expired_key, orphan_key})
        with self.sessions() as db:
            job = db.get(SupplyJob, expired)
            self.assertEqual(job.state, "completed")
            self.assertIsNotNone(job.output_deleted_at)
            self.assertTrue(job.snapshot)
            self.assertIsNone(db.get(SupplyJob, retained).output_deleted_at)

if __name__ == "__main__":
    unittest.main()
