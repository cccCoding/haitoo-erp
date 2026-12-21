import unittest
from unittest.mock import patch

from sqlalchemy import select

from app.models import ProductTemplate, SupplyPersonalTitle, SupplyTemplateTitle, User
from app.supply_personal_titles import choose_titles, selection_still_current, title_workbook
from tests.test_supply_catalog import SupplyFixture


class SharedTitlesTests(SupplyFixture, unittest.TestCase):
    shared = "/supply/templates/1/template-titles"
    mine = "/supply/templates/1/my-titles"
    sync = "/supply/title-sync-settings"
    info = "/supply/templates/1/title-availability"
    copy = mine + "/import-template-titles"

    def call(self, method, path, uid=4, site="MY", status=200, params=None, **kwargs):
        response = self.request(method, path, uid=uid, params={"site": site, **(params or {})}, **kwargs)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def rows(self, start, stop):
        return [{"row": i + 1, "title": f"Gaun Wanita Lengan Panjang Motif Bunga {i}"} for i in range(start, stop)]

    def enable(self, enabled=True, ids=(1,), status=200):
        return self.call("PUT", self.sync, json={"site": "MY", "template_ids": ids, "enabled": enabled}, status=status)

    def test_personal_batch_delete_scope_search_and_conflict(self):
        self.call("POST", self.mine, json={"rows": self.rows(0, 3)})
        items = self.call("GET", self.mine, params={"search": "Bunga"})["items"]
        self.assertEqual(self.call("GET", self.mine, params={"search": "Bunga 1"})["total"], 1)
        refs = [{k: r[k] for k in ("id", "version")} for r in items]
        path = self.mine + "/batch-delete"
        self.call("POST", path, json={"selected": []}, status=422)
        self.call("POST", path, uid=7, json={"selected": refs}, status=409)
        self.call("POST", path, site="ID", json={"selected": refs}, status=409)
        self.call("PATCH", f"{self.mine}/{refs[-1]['id']}", json={"title": items[-1]["title"] + " New"})
        self.call("POST", path, json={"selected": refs}, status=409)
        self.assertEqual(self.call("GET", self.mine)["total"], 3)
        self.assertEqual(self.call("POST", path, json={"selected": refs[:2] + refs[:1]}), {"deleted": 2})
        self.assertEqual(self.call("GET", self.mine)["total"], 1)

    def test_shared_batch_delete_permission_version_and_copies(self):
        self.call("POST", self.shared, uid=3, json={"rows": self.rows(0, 501)})
        self.call("POST", self.mine, json={"rows": self.rows(0, 2)})
        before = self.call("GET", self.shared, params={"page_size": 500})
        last = self.call("GET", self.shared, params={"page_size": 500, "page": 2})
        refs = [{k: r[k] for k in ("id", "version")} for r in before["items"] + last["items"]]
        path = self.shared + "/batch-delete"
        self.call("POST", path, json={"selected": refs}, status=403)
        stale = refs[:-1] + [dict(refs[-1], version="0" * 64)]
        self.call("POST", path, uid=3, json={"selected": stale}, status=409)
        self.assertEqual(self.call("GET", self.shared)["total"], 501)
        self.assertEqual(self.call("POST", path, uid=3, json={"selected": refs}), {"deleted": 501})
        after = self.call("GET", self.shared)
        self.assertNotEqual(before["version"], after["version"])
        self.assertEqual(after["total"], 0)
        self.assertEqual(self.call("GET", self.mine)["total"], 2)

    def test_manager_import_scope_and_audit(self):
        rows = self.rows(0, 2)
        self.call("POST", self.shared, uid=2, json={"rows": rows}, status=403)
        self.call("GET", self.shared + "/export", status=403)
        self.call("GET", self.shared, uid=5, status=404)
        self.call("POST", self.shared, uid=3, json={"rows": rows + rows}, status=200)
        preview = self.call("POST", self.shared + "/import-preview", uid=3,
                            files={"file": ("titles.xlsx", title_workbook([rows[0]["title"], "bad"]))})
        self.assertEqual([r["status"] for r in preview["rows"]], ["duplicate", "invalid"])
        item = self.call("GET", self.shared)["items"][0]
        path = f"{self.shared}/{item['id']}"
        self.call("PATCH", path, json={"title": item["title"]}, status=403)
        self.call("DELETE", path, uid=3, site="ID", status=404)
        self.call("PATCH", path, uid=3, json={"title": rows[0]["title"]}, status=409)
        self.call("DELETE", path, uid=3)
        report = self.request("GET", "/supply/templates", uid=1, params={"include_title_counts": True}).json()[0]
        self.assertEqual(report["title_changes"]["MY"]["updated_by"], "用户3")
        self.assertEqual(report["title_stats"]["MY"]["template_count"], 1)
        self.request("PATCH", "/supply/templates/1", json={"supply_public": False})
        self.call("GET", self.shared, status=404)
        self.enable(status=404)

    def test_copy_all_and_selected_revalidate_and_preserve_personal(self):
        rows = self.rows(0, 4)
        self.call("POST", self.shared, uid=1, json={"rows": rows})
        original = rows[0]["title"].replace("Gaun ", "ＧＡＵＮ   ")
        self.call("POST", self.mine, json={"rows": [{"row": 1, "title": original}]})
        before = self.call("GET", self.shared)
        self.assertEqual(before["overlap"], 1)
        self.assertTrue(before["items"][-1]["owned"])
        self.assertEqual(self.call("GET", self.shared, params={"hide_owned": True, "search": "Bunga"})["total"], 3)
        selected = [{k: r[k] for k in ("id", "version")} for r in before["items"]]
        self.call("DELETE", self.shared + "/" + str(selected[0]["id"]), uid=1)
        self.call("PATCH", self.shared + "/" + str(selected[1]["id"]), uid=1, json={"title": rows[2]["title"] + " new"})
        self.call("POST", self.copy, json={"all_version": before["version"]}, status=409)
        self.assertEqual(self.call("POST", self.copy, json={"selected": selected}), dict(added=1, duplicate=1, invalid=2))
        current = self.call("GET", self.shared)
        payload = {"all_version": current["version"]}
        self.assertEqual(self.call("POST", self.copy, json=payload)["added"], 1)
        self.assertEqual(self.call("POST", self.copy, json=payload)["duplicate"], 3)
        self.assertFalse(self.call("GET", self.info)["sync_enabled"])
        self.assertEqual(self.call("GET", self.mine)["items"][-1]["title"], original)

    def test_batch_switch_and_mixed_selection(self):
        with self.sessions.begin() as db:
            db.add(ProductTemplate(id=3, company_id=1, name="另一个模板", supply_public=True))
        self.call("POST", self.mine, json={"rows": self.rows(0, 15)})
        self.call("POST", self.shared, uid=3, json={"rows": self.rows(9, 29)})
        self.enable(ids=[1, 2], status=404)
        self.assertEqual(self.call("GET", self.info)["available_count"], 15)
        self.assertEqual(self.enable(ids=[1, 3])["changed"], 2)
        self.assertEqual(self.enable(ids=[1, 3])["changed"], 0)
        self.enable(False, [3])
        self.assertFalse(self.call("GET", self.info, site="ID")["sync_enabled"])
        self.assertFalse(self.call("GET", self.info, uid=7)["sync_enabled"])
        self.assertEqual(self.call("GET", self.info)["available_count"], 29)
        self.call("POST", self.shared, uid=1, json={"rows": self.rows(29, 30)})
        with self.sessions() as db:
            user = db.get(User, 4)
            selection = choose_titles(db, user, dict(template_id=1, link_count=30, title_mode="my_titles"))
            self.assertTrue(selection_still_current(db, user, selection))
            picked = selection["titles"]
            self.assertEqual(len(set(t["title"] for t in picked)), 30)
            self.assertEqual(sum(t["title_origin"] == "personal" for t in picked), 15)
            self.assertLess(len(set(t["id"] for t in picked)), 30)
        self.enable(False)
        with self.sessions() as db:
            self.assertFalse(selection_still_current(db, db.get(User, 4), selection))
        self.assertEqual(self.call("GET", self.info)["available_count"], 15)

    def test_late_candidates_and_old_snapshot(self):
        self.call("POST", self.shared, uid=1, json={"rows": self.rows(0, 1020)})
        self.enable()
        with self.sessions() as db, patch("app.supply_personal_titles.random.randrange", return_value=0) as draw:
            user = db.get(User, 4)
            selection = choose_titles(db, user, dict(template_id=1, link_count=50, title_mode="my_titles"))
            self.assertEqual(draw.call_count, 970)
            self.assertEqual(len({r["title"] for r in selection["titles"]}), 50)
            self.assertEqual(selection["available_count"], 1020)
        self.enable(False)
        self.call("POST", self.copy, json={"all_version": self.call("GET", self.shared)["version"]})
        with self.sessions() as db:
            item = db.scalar(select(SupplyPersonalTitle))
            legacy = dict(template_id=1, site="MY", titles=[dict(id=item.id, title=item.title)])
            self.assertTrue(selection_still_current(db, db.get(User, 4), legacy))
            self.assertIsNotNone(db.scalar(select(SupplyTemplateTitle)))

    def test_capacity_is_per_site_owner_and_library_after_deduplication(self):
        self.call("POST", self.shared, uid=1, json={"rows": self.rows(0, 4999)})
        rejected = self.call("POST", self.shared, uid=3, status=422, json={"rows": self.rows(4998, 5001)})
        self.assertIn("还可添加 1 条", rejected["detail"])
        self.assertEqual(self.call("POST", self.shared, uid=3, json={"rows": self.rows(4998, 5000)})["added"], 1)
        self.call("POST", self.shared, uid=1, site="ID", json={"rows": self.rows(0, 1)})
        self.call("POST", self.mine, json={"rows": self.rows(5000, 6999)})
        self.call("POST", self.mine, status=422, json={"rows": self.rows(6998, 7001)})
        preview = self.call("POST", self.mine + "/import-preview", files={
            "file": ("titles.xlsx", title_workbook([r["title"] for r in self.rows(6998, 7001)]))})
        self.assertEqual(preview["valid"], 2)
        self.assertEqual(preview["capacity"], {"limit": 2000, "used": 1999, "remaining": 1})
        shared = self.call("GET", self.shared)
        self.call("POST", self.copy, status=422, json={"all_version": shared["version"]})
        refs = [{k: r[k] for k in ("id", "version")} for r in shared["items"][:2]]
        self.call("POST", self.copy, status=422, json={"selected": refs})
        self.assertEqual(self.call("GET", self.mine)["total"], 1999)
        self.call("POST", self.copy, json={"selected": refs[:1]})
        self.assertEqual(self.call("POST", self.copy, json={"selected": refs[:1]})["duplicate"], 1)
        self.call("POST", self.mine, uid=7, json={"rows": self.rows(0, 1)})
        self.call("POST", self.mine, site="ID", json={"rows": self.rows(0, 1)})
        self.enable()
        self.assertEqual(self.call("GET", self.info)["available_count"], 6999)
        row = self.call("GET", self.mine)["items"][0]
        self.call("PATCH", f"{self.mine}/{row['id']}", json={"title": row["title"] + " Baru"})
        self.assertEqual(self.call("GET", self.info)["available_count"], 7000)
        with patch("app.supply_personal_titles.PERSONAL_LIMIT", 100):
            self.call("POST", self.mine, status=422, json={"rows": self.rows(9000, 9001)})
            self.assertEqual(self.call("GET", self.mine)["total"], 2000)
            self.call("DELETE", f"{self.mine}/{row['id']}")
