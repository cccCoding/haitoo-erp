"""上架素材数量快照和列表只读汇总的回归。"""
from datetime import datetime, timedelta
import unittest
from unittest.mock import patch

from sqlalchemy import event, select

from app.models import MaterialAsset, ProductTemplate, SupplyTemplateCount, SupplyUserExhaustedCount
from app.supply_count_worker import refresh_company, run_cycle
from tests.test_supply_catalog import SupplyFixture


class SupplyCountTests(SupplyFixture, unittest.TestCase):
    def refresh(self):
        with self.sessions.begin() as db:
            refresh_company(db, 1)

    def counts(self, uid=4):
        response = self.request("GET", "/supply/templates", uid=uid)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()[0]

    def test_initial_zero_invalid_and_unpublished_templates(self):
        self.assertIsNone(self.counts()["material_count"])
        self.assertNotIn("my_available_count", self.counts())
        self.assertIsNone(self.counts()["counts_updated_at"])
        with self.sessions.begin() as db:
            db.get(MaterialAsset, 1).supply_listed = False
            db.get(MaterialAsset, 2).sku = "\t \n"
            db.get(MaterialAsset, 3).url = "\n\t"
            db.add(ProductTemplate(id=3, company_id=1, name="空模板", supply_public=False))
        self.refresh()
        self.assertEqual(self.counts()["material_count"], 17)
        manager = self.request("GET", "/supply/templates").json()
        self.assertEqual(manager[1]["material_count"], 0)
        self.assertIsNotNone(manager[1]["counts_updated_at"])
        self.assertEqual(len(self.request("GET", "/supply/templates", uid=4).json()), 1)

    def test_list_and_refresh_ignore_legacy_personal_counts(self):
        with self.sessions.begin() as db:
            db.add(SupplyUserExhaustedCount(company_id=1, user_id=4, template_id=1, exhausted_count=5))
        self.refresh()
        self.assertEqual(self.counts()["material_count"], 20)
        self.assertEqual(self.counts(uid=7)["material_count"], 20)
        self.assertNotIn("my_available_count", self.counts())
        with self.sessions() as db:
            self.assertEqual(db.get(SupplyUserExhaustedCount, (1, 4, 1)).exhausted_count, 5)

    def test_reimport_and_listing_changes_update_totals(self):
        self.refresh()
        with self.sessions.begin() as db:
            db.delete(db.get(MaterialAsset, 1))
            db.flush()
            db.add(MaterialAsset(id=100, company_id=1, template_id=1, claimed_by=2,
                name="重新导入", sku="\tSOURCE001 ", url="https://img/new", supply_listed=True))
        self.refresh()
        self.assertEqual(self.counts()["material_count"], 20)
        with self.sessions.begin() as db:
            db.get(MaterialAsset, 100).supply_listed = False
        self.refresh()
        self.assertEqual(self.counts()["material_count"], 19)

    def test_failed_publish_keeps_previous_snapshot(self):
        self.refresh()
        before = self.counts()
        with self.sessions.begin() as db:
            db.get(MaterialAsset, 2).supply_listed = False
        def fail_insert(conn, cursor, statement, parameters, context, executemany):
            if statement.startswith("INSERT INTO supply_template_counts"):
                raise RuntimeError("模拟发布失败")
        event.listen(self.engine, "before_cursor_execute", fail_insert)
        try:
            with self.assertRaisesRegex(RuntimeError, "模拟发布失败"):
                self.refresh()
        finally:
            event.remove(self.engine, "before_cursor_execute", fail_insert)
        self.assertEqual(self.counts(), before)

    def test_list_reads_only_summary_and_worker_skips_fresh_snapshots(self):
        statements = []
        def record(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement.lower())
        event.listen(self.engine, "before_cursor_execute", record)
        try:
            run_cycle(self.engine)
            self.assertTrue(any("material_assets" in sql for sql in statements))
            self.assertFalse(any("supply_jobs" in sql or "supply_job_materials" in sql
                                 or "supply_user_exhausted_counts" in sql for sql in statements))
            statements.clear()
            self.assertEqual(self.counts()["material_count"], 20)
            self.assertEqual(self.counts(uid=5)["material_count"], 1)
            self.assertFalse(any("material_assets" in sql or "supply_job_materials" in sql
                                 or "supply_user_exhausted_counts" in sql or "image_files" in sql for sql in statements))
        finally:
            event.remove(self.engine, "before_cursor_execute", record)
        with patch("app.supply_count_worker.refresh_company") as refresh:
            run_cycle(self.engine)
            refresh.assert_not_called()
        with self.sessions.begin() as db:
            for item in db.scalars(select(SupplyTemplateCount)):
                item.updated_at = datetime.utcnow() - timedelta(minutes=6)
        with patch("app.supply_count_worker.refresh_company", wraps=refresh_company) as refresh:
            run_cycle(self.engine)
            self.assertEqual(refresh.call_count, 2)
