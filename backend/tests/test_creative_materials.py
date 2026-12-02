"""Company isolation, folder invariants, image upload and atomic batch operations."""

from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
import time
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine, delete, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.credentials import encrypt_secret
from app.creative_materials import router
from app.creative_tasks import router as tasks_router
from app.database import Base, get_db
from app.image_files import digest, file_ticket, finish_upload
from app.models import Company, CreativeMaterialFolder, CreativeMaterialImage, ImageFile, Role, User
from app.security import create_access_token


FOLDERS = "/creative-materials/folders"
IMAGES = "/creative-materials/images"


class CreativeMaterialsTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(self.engine.dispose)
        event.listen(self.engine, "connect", lambda connection, _: connection.execute("PRAGMA foreign_keys=ON"))
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine, autoflush=False)
        roles = [Role.COMPANY_ADMIN, Role.MEMBER, Role.TEAM_LEADER, Role.DESIGNER, Role.DESIGN_LEADER,
                 Role.SUPPLY_USER, Role.COMPANY_ADMIN, Role.SUPER_ADMIN]
        with self.sessions() as db:
            db.add_all([Company(id=1, name="主体"), Company(id=2, name="其他公司")])
            self.tokens = {}
            for uid, role in enumerate(roles, 1):
                user = User(id=uid, name=f"成员{uid}", email=f"member{uid}@example.com", password_hash="unused",
                            company_id=None if uid == 8 else 2 if uid == 7 else 1, role=role,
                            supply_expires_at=datetime.utcnow() + timedelta(days=1) if uid == 6 else None)
                db.add(user)
                db.flush()
                self.tokens[uid] = create_access_token(user)
            db.commit()
        app = FastAPI()
        app.include_router(router)
        app.include_router(tasks_router)

        def test_db():
            with self.sessions() as db:
                yield db

        app.dependency_overrides[get_db] = test_db
        self.client = self.enterContext(TestClient(app))
        self.root = self.folder("花纹")
        self.branch = self.folder("花卉", self.root)
        self.source = self.folder("玫瑰", self.branch)
        self.destination = self.folder("兰花", self.branch)

    def request(self, method, path, uid=1, **kwargs):
        return self.client.request(method, path, headers={"Authorization": f"Bearer {self.tokens[uid]}"}, **kwargs)

    def folder(self, name, parent_id=None, uid=1, **params):
        response = self.request("POST", FOLDERS, uid, params=params, json={"name": name, "parent_id": parent_id})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["id"]

    def test_creative_assignment_permissions_claim_and_folder_lifecycle(self):
        endpoint = "/creative-tasks"
        payload = {"folder_id": self.source, "target_count": 2, "name": "  春季玫瑰  "}
        self.assertEqual(self.request("POST", endpoint, 2, json=payload).status_code, 403)
        self.assertEqual(self.request("POST", endpoint, 7, json=payload).status_code, 404)
        self.assertEqual(self.request("POST", endpoint, json=payload | {"folder_id": self.branch}).status_code, 422)
        self.assertEqual(self.request("POST", endpoint, json={"folder_id": self.source, "target_count": 2}).status_code, 422)
        for name in (" ", "花" * 101):
            self.assertEqual(self.request("POST", endpoint, json=payload | {"name": name}).status_code, 422)
        for target in (0, -1, 1.5, True):
            with self.subTest(target=target):
                self.assertEqual(self.request("POST", endpoint, json=payload | {"target_count": target}).status_code, 422)
        created = self.request("POST", endpoint, json=payload)
        self.assertEqual(created.status_code, 201, created.text)
        task = created.json()
        self.assertEqual((task["status"], task["folder_path"]), ("unclaimed", "花纹 / 花卉 / 玫瑰"))
        self.assertEqual(task["name"], "春季玫瑰")
        self.assertFalse(task["can_continue"])
        self.request("POST", endpoint, json=payload).raise_for_status()
        page = self.request("GET", endpoint, 5, params={"page": 2, "page_size": 1}).json()
        self.assertEqual((page["total"], page["items"][0]["id"]), (2, task["id"]))
        self.assertEqual(self.request("GET", endpoint, 7).json()["items"], [])
        self.assertEqual(self.request("GET", endpoint, 6).status_code, 403)
        self.assertEqual(self.request("GET", endpoint, 8).status_code, 403)
        claim_path = f"{endpoint}/{task['id']}/claim"
        self.assertEqual(self.request("POST", claim_path, 7).status_code, 404)
        claimed = self.request("POST", claim_path, 4).json()
        self.assertEqual((claimed["status"], claimed["claimed_by_name"]), ("in_progress", "成员4"))
        self.assertTrue(claimed["can_continue"])
        self.assertFalse(self.request("GET", endpoint, 1, params={"page": 2, "page_size": 1}).json()["items"][0]["can_continue"])
        self.assertEqual(self.request("POST", claim_path, 4).json(), claimed)
        self.assertEqual(self.request("POST", claim_path, 2).status_code, 409)
        scoped = self.request("GET", endpoint, 2, params={"claimant_id": 4, "status": "in_progress",
                                                          "page": 2, "page_size": 1}).json()
        self.assertEqual((scoped["total"], scoped["page"], [item["id"] for item in scoped["items"]]),
                         (1, 1, [task["id"]]))
        self.assertEqual(scoped["claimants"], [{"id": 4, "name": "成员4"}])
        unclaimed = self.request("GET", endpoint, 2, params={"status": "unclaimed"}).json()
        self.assertEqual(unclaimed["total"], 1)
        self.assertNotEqual(unclaimed["items"][0]["id"], task["id"])
        self.assertEqual(unclaimed["claimants"], scoped["claimants"])
        self.assertEqual(self.request("GET", endpoint, 7, params={"claimant_id": 4}).json()["claimants"], [])
        self.assertEqual(self.request("GET", endpoint, 2, params={"claimant_id": 4, "status": "unclaimed"}).json()["total"], 0)
        self.assertEqual(self.request("GET", endpoint, 2, params={"status": "invalid"}).status_code, 422)
        params = {"folder_id": self.source}
        self.assertEqual(self.request("GET", f"{endpoint}/options", 2, params=params).json()["items"], [])
        options = self.request("GET", f"{endpoint}/options", 4, params=params).json()["items"]
        self.assertEqual([option["id"] for option in options], [task["id"]])
        self.assertEqual(options[0]["name"], "春季玫瑰")
        self.assertEqual(self.request("DELETE", f"{FOLDERS}/{self.source}").status_code, 409)
        self.request("PATCH", f"{FOLDERS}/{self.source}", json={"name": "重命名"}).raise_for_status()
        options = self.request("GET", f"{endpoint}/options", 4, params=params).json()["items"]
        self.assertEqual(options[0]["folder_path"], "花纹 / 花卉 / 重命名")

    def test_creative_management_can_be_granted_and_revoked(self):
        grants = "/creative-materials/grants"
        task_payload = {"folder_id": self.source, "name": "试做印花", "target_count": 2}
        self.assertEqual(self.request("POST", FOLDERS, 2, json={"name": "新目录"}).status_code, 403)
        self.assertEqual(self.request("DELETE", f"{FOLDERS}/{self.destination}", 2).status_code, 403)
        self.assertEqual(self.request("POST", f"{grants}/2", 2, json={"enabled": True}).status_code, 403)
        self.assertEqual(self.request("POST", f"{grants}/2", 7, json={"enabled": True}).status_code, 404)
        self.assertEqual(self.request("POST", f"{grants}/6", 1, json={"enabled": True}).status_code, 400)
        for member_id in (2, 3, 4, 5):
            with self.subTest(member_id=member_id):
                grant = self.request("POST", f"{grants}/{member_id}", json={"enabled": True})
                self.assertEqual(grant.json(), {"id": member_id, "creative_admin": True})
                self.assertEqual(self.request("POST", "/creative-tasks", member_id, json=task_payload).status_code, 201)
        extra_branch = self.folder("新分类", self.root, uid=2)
        leaf = self.folder("新目录", self.branch, uid=2)
        updated = self.request("PATCH", f"{FOLDERS}/{leaf}", 2, json={"name": "新目录调整", "parent_id": extra_branch})
        self.assertEqual((updated.json()["name"], updated.json()["parent_id"]), ("新目录调整", extra_branch))
        self.assertEqual(self.request("DELETE", f"{FOLDERS}/{extra_branch}", 2).status_code, 409)
        blocked = self.request("DELETE", f"{FOLDERS}/{self.source}", 2)
        self.assertEqual(blocked.status_code, 409)
        self.assertIn("未完成创作任务", blocked.json()["detail"])
        self.assertEqual(self.request("DELETE", f"{FOLDERS}/{leaf}", 2).json(), {"deleted": True})
        foreign_root = self.folder("其他公司目录", uid=7)
        self.assertEqual(self.request("PATCH", f"{FOLDERS}/{foreign_root}", 2, json={"name": "越权"}).status_code, 404)
        self.assertEqual(self.request("DELETE", f"{FOLDERS}/{foreign_root}", 2).status_code, 404)
        self.assertEqual(self.request("POST", f"{grants}/4", 2, json={"enabled": False}).status_code, 403)
        revoked = self.request("POST", f"{grants}/2", json={"enabled": False})
        self.assertEqual(revoked.json(), {"id": 2, "creative_admin": False})
        self.assertEqual(self.request("PATCH", f"{FOLDERS}/{extra_branch}", 2, json={"name": "再次修改"}).status_code, 403)
        self.assertEqual(self.request("DELETE", f"{FOLDERS}/{extra_branch}", 2).status_code, 403)
        self.assertEqual(self.request("POST", "/creative-tasks", 2, json=task_payload).status_code, 403)

    def add_file(self, company_id=1, size=24, sha256=None):
        with self.sessions() as db:
            image = ImageFile(company_id=company_id, object_key="test", url="https://img.example/render.png",
                              mime_type="image/png", size_bytes=size, sha256=sha256)
            db.add(image)
            db.flush()
            identity = image.id
            db.commit()
            return identity

    def ticket(self, file_id, uid):
        with self.sessions() as db:
            return file_ticket(db.get(User, uid), db.get(ImageFile, file_id))

    def import_file(self, folder, file_id, uid=2, name="图片.png", **params):
        return self.request("POST", IMAGES, uid, params=params,
                            json={"folder_id": folder, "name": name, "file_token": self.ticket(file_id, uid)})

    def images(self, folder, uid=1, **params):
        result = self.request("GET", IMAGES, uid, params={"folder_id": folder, **params})
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    def test_folder_image_counts_roll_up_and_are_scoped_to_company_and_library(self):
        def assert_counts(total, counts, uid=1, library="materials"):
            response = self.request("GET", FOLDERS, uid, params={"library": library})
            self.assertEqual(response.status_code, 200, response.text)
            payload = response.json()
            self.assertEqual(payload["total_images"], total)
            self.assertEqual({item["id"]: item["image_count"] for item in payload["items"]}, counts)

        assert_counts(0, dict.fromkeys([self.root, self.branch, self.source, self.destination], 0))
        assert_counts(0, {}, uid=7)
        assert_counts(0, {}, library="poses")

        file_id = self.add_file()
        image_id = self.import_file(self.source, file_id).json()["id"]
        self.import_file(self.source, self.add_file(), uid=3).raise_for_status()
        self.assertEqual(self.images(self.source, creator_id=2, page_size=1)["total"], 1)
        assert_counts(2, {self.root: 2, self.branch: 2, self.source: 2, self.destination: 0})

        for library in ("models", "backgrounds", "poses"):
            root = self.folder("参考图", library=library)
            leaf = self.folder("正面", root, library=library)
            self.import_file(leaf, file_id, library=library).raise_for_status()
            foreign_root = self.folder("其他公司", uid=7, library=library)
            foreign_leaf = self.folder("参考图", foreign_root, uid=7, library=library)
            self.import_file(foreign_leaf, self.add_file(company_id=2), uid=7, library=library).raise_for_status()
            assert_counts(1, {root: 1, leaf: 1}, uid=2, library=library)
            assert_counts(1, {foreign_root: 1, foreign_leaf: 1}, uid=7, library=library)

        other_root = self.folder("另一个根目录")
        self.request("PATCH", f"{FOLDERS}/{self.branch}", json={"parent_id": other_root}).raise_for_status()
        self.request("POST", f"{IMAGES}/copy", json={"source_folder_id": self.source,
                     "folder_id": self.destination, "image_ids": [image_id]}).raise_for_status()
        assert_counts(3, {self.root: 0, other_root: 3, self.branch: 3, self.source: 2, self.destination: 1})

        copied_id = self.images(self.destination)["items"][0]["id"]
        self.request("POST", f"{IMAGES}/batch-delete", json={"image_ids": [copied_id]}).raise_for_status()
        self.request("PATCH", IMAGES, json={"folder_id": self.destination, "image_ids": [image_id]}).raise_for_status()
        assert_counts(2, {self.root: 0, other_root: 2, self.branch: 2, self.source: 1, self.destination: 1})

    def test_image_list_includes_creation_metadata_and_preserves_historical_rows(self):
        image_id = self.import_file(self.source, self.add_file(), uid=2).json()["id"]
        created_at = datetime(2026, 11, 23, 8, 49, 53, tzinfo=timezone.utc)
        with self.sessions.begin() as db:
            db.get(CreativeMaterialImage, image_id).created_at = created_at.replace(tzinfo=None)

        item, = self.images(self.source)["items"]
        self.assertEqual(item["created_at"], int(created_at.timestamp() * 1000))
        self.assertEqual(item["created_by"], 2)
        self.assertEqual(item["created_by_name"], "成员2")

        with self.sessions.begin() as db:
            db.get(User, 2).company_id = 2
        item, = self.images(self.source)["items"]
        self.assertEqual(item["id"], image_id)
        self.assertIsNone(item["created_by_name"])
        historical = self.images(self.source, creator_id=2)
        self.assertEqual(historical["creators"], [{"id": 2, "name": "历史成员 #2"}])
        self.assertEqual([item["id"] for item in historical["items"]], [image_id])

    def test_image_creator_filter_applies_before_pagination(self):
        older = self.import_file(self.source, self.add_file(), uid=2).json()["id"]
        newer = self.import_file(self.source, self.add_file(), uid=2).json()["id"]
        other = self.import_file(self.source, self.add_file(), uid=3).json()["id"]
        self.import_file(self.destination, self.add_file(), uid=4).raise_for_status()
        with self.sessions.begin() as db:
            db.get(User, 3).name = "成员2"

        all_images = self.images(self.source, uid=4, page_size=1)
        self.assertEqual(all_images["total"], 3)
        self.assertEqual([item["id"] for item in all_images["items"]], [other])
        self.assertEqual(all_images["creators"], [{"id": 2, "name": "成员2 #2"}, {"id": 3, "name": "成员2 #3"}])

        for page, image_id in ((1, newer), (2, older)):
            with self.subTest(page=page):
                filtered = self.images(self.source, uid=4, creator_id=2, page=page, page_size=1)
                self.assertEqual(filtered["total"], 2)
                self.assertEqual([item["id"] for item in filtered["items"]], [image_id])
                self.assertEqual(filtered["creators"], all_images["creators"])

        empty = self.images(self.source, creator_id=4)
        self.assertEqual((empty["total"], empty["items"]), (0, []))
        self.assertEqual(empty["creators"], all_images["creators"])
        invalid = self.request("GET", IMAGES, params={"folder_id": self.source, "creator_id": 0})
        self.assertEqual(invalid.status_code, 422)

    def test_full_image_page_can_be_moved_and_deleted_as_one_selection(self):
        with self.sessions.begin() as db:
            files = [
                ImageFile(company_id=1, sha256=digest(str(index)), object_key=f"test/{index}.png",
                          url=f"https://img.example/{index}.png", mime_type="image/png", size_bytes=24)
                for index in range(1000)
            ]
            db.add_all(files)
            db.flush()
            db.add_all(CreativeMaterialImage(company_id=1, folder_id=self.source, image_file_id=file.id,
                                             name=f"{file.id}.png", created_by=2) for file in files)

        items = self.images(self.source, 2, page_size=1000)["items"]
        self.assertEqual(len(items), 1000)
        selection = {"image_ids": [item["id"] for item in items]}
        response = self.request("PATCH", IMAGES, 2, json=selection | {"folder_id": self.destination})
        self.assertEqual(response.json(), {"count": 1000})
        self.assertEqual(self.images(self.source)["total"], 0)
        response = self.request("POST", f"{IMAGES}/batch-delete", 2, json=selection)
        self.assertEqual(response.json(), {"count": 1000})
        self.assertEqual(self.images(self.destination)["total"], 0)

    def test_company_and_role_permissions(self):
        image_file = self.add_file()
        for uid in (2, 3, 4, 5):
            self.assertEqual(self.request("GET", FOLDERS, uid).status_code, 200)
            self.assertEqual(self.request("POST", FOLDERS, uid, json={"name": "目录"}).status_code, 403)
            self.assertEqual(self.request("PATCH", f"{FOLDERS}/{self.root}", uid, json={"name": "目录"}).status_code, 403)
            self.assertEqual(self.request("DELETE", f"{FOLDERS}/{self.root}", uid).status_code, 403)
            self.assertEqual(self.import_file(self.source, image_file, uid).status_code, 200)
        for uid in (6, 8):
            self.assertEqual(self.request("GET", FOLDERS, uid).status_code, 403)
            self.assertEqual(self.import_file(self.source, image_file, uid).status_code, 403)
        self.assertEqual(self.request("GET", FOLDERS, 7).json()["items"], [])
        self.assertEqual(self.request("GET", IMAGES, 7, params={"folder_id": self.source}).status_code, 404)
        self.assertEqual(self.import_file(self.source, image_file, 7).status_code, 404)
        foreign_root = self.folder("其他目录", uid=7)
        self.assertEqual(self.request("POST", FOLDERS, json={"name": "目录", "parent_id": foreign_root}).status_code, 404)
        foreign_file = self.add_file(company_id=2)
        self.assertEqual(self.import_file(self.source, foreign_file).status_code, 400)
        self.assertEqual(self.images(self.source, 2)["items"][0]["can_manage"], True)
        self.assertEqual(self.images(self.source, 4)["items"][0]["can_manage"], False)

    def test_reference_libraries_have_two_independent_levels(self):
        for library in ("models", "backgrounds", "poses"):
            with self.subTest(library=library):
                scope = {"library": library}
                self.assertEqual(self.request("GET", FOLDERS, params=scope).json()["items"], [])
                self.assertEqual(self.request("POST", FOLDERS, 2, params=scope, json={"name": "花纹"}).status_code, 403)
                root = self.folder("花纹", **scope)
                leaf = self.folder("花卉", root, **scope)
                self.assertEqual(self.request("POST", FOLDERS, params=scope,
                                              json={"name": "三级", "parent_id": leaf}).status_code, 422)
                self.assertEqual(self.request("POST", FOLDERS, params=scope,
                                              json={"name": "跨图库", "parent_id": self.root}).status_code, 404)
                self.assertEqual(self.request("PATCH", f"{FOLDERS}/{leaf}", params=scope,
                                              json={"parent_id": self.root}).status_code, 404)
                self.assertEqual(self.request("DELETE", f"{FOLDERS}/{leaf}").status_code, 404)
                folders = self.request("GET", FOLDERS, 2, params=scope).json()["items"]
                self.assertEqual([(item["id"], item["depth"]) for item in folders], [(root, 1), (leaf, 2)])
                self.assertEqual(self.request("GET", FOLDERS, 7, params=scope).json()["items"], [])
                self.assertEqual(self.request("GET", IMAGES, 7, params=scope | {"folder_id": leaf}).status_code, 404)
                self.assertEqual(self.request("POST", "/creative-tasks",
                                              json={"folder_id": leaf, "target_count": 1, "name": "图库"}).status_code, 404)
                self.assertEqual(self.import_file(root, self.add_file(), **scope).status_code, 422)
        self.assertEqual([item["id"] for item in self.request("GET", FOLDERS).json()["items"]],
                         [self.root, self.branch, self.source, self.destination])
        self.assertEqual(self.request("GET", FOLDERS, params={"library": "unknown"}).status_code, 422)

    def test_reference_library_image_operations_scope_sources_and_destinations(self):
        scope = {"library": "models"}
        root = self.folder("人模", **scope)
        source = self.folder("正面", root, **scope)
        target = self.folder("侧面", root, **scope)
        other_root = self.folder("背景", library="backgrounds")
        other = self.folder("室内", other_root, library="backgrounds")
        foreign_root = self.folder("其他公司人模", uid=7, **scope)
        foreign = self.folder("其他公司目录", foreign_root, uid=7, **scope)
        sha256 = digest("reference")
        file_id = self.add_file(sha256=sha256)
        payload = {"folder_ids": [source, root, other, foreign, self.source], "name": "人模.png",
                   "file_token": self.ticket(file_id, 2)}
        path = f"{IMAGES}/import-to-folders"
        results = self.request("POST", path, 2, params=scope, json=payload).json()["results"]
        self.assertEqual({int(folder_id): result["outcome"] for folder_id, result in results.items()},
                         {source: "created", root: "error", other: "error", foreign: "error", self.source: "error"})
        image = results[str(source)]["id"]
        self.assertEqual(self.import_file(source, file_id, **scope).json()["outcome"], "duplicate")
        duplicates = self.request("POST", f"{IMAGES}/check-duplicates", 2, params=scope,
                                  json={"folder_id": source, "sha256s": [sha256]})
        self.assertEqual(duplicates.json(), {"duplicate_sha256s": [sha256]})
        self.assertEqual(self.images(source, 2, **scope)["items"][0]["id"], image)
        move = {"image_ids": [image], "folder_id": target}
        copy = move | {"source_folder_id": source}
        for invalid in (other, foreign, self.source):
            self.assertEqual(self.request("POST", f"{IMAGES}/check-move", 2, params=scope,
                                          json=move | {"folder_id": invalid}).status_code, 404)
            self.assertEqual(self.request("PATCH", IMAGES, 2, params=scope,
                                          json=move | {"folder_id": invalid}).status_code, 404)
            self.assertEqual(self.request("POST", f"{IMAGES}/copy", 2, params=scope,
                                          json=copy | {"source_folder_id": invalid}).status_code, 404)
            self.assertEqual(self.request("POST", f"{IMAGES}/copy", 2, params=scope,
                                          json=copy | {"folder_id": invalid}).status_code, 404)
        deletion = f"{IMAGES}/batch-delete"
        selection = {"image_ids": [image]}
        self.assertEqual(self.request("POST", deletion, 2, json=selection).status_code, 404)
        self.assertEqual(self.request("POST", deletion, 7, params=scope, json=selection).status_code, 404)
        self.assertEqual(self.request("POST", deletion, 4, params=scope, json=selection).status_code, 403)
        self.assertEqual(self.request("POST", f"{IMAGES}/copy", 2, params=scope, json=copy).json(),
                         {"created": 1, "duplicate": 0})
        copied = self.images(target, **scope)["items"][0]["id"]
        self.assertEqual(self.request("POST", deletion, params=scope, json={"image_ids": [copied]}).json(), {"count": 1})
        self.assertEqual(self.request("PATCH", IMAGES, 2, params=scope, json=move).json(), {"count": 1})
        self.assertEqual(self.images(source, **scope)["total"], 0)
        self.assertEqual(self.images(target, **scope)["items"][0]["id"], image)

    def test_folder_levels_and_moving_preserve_descendants(self):
        root = self.folder("ABC")
        self.assertEqual(self.request("POST", FOLDERS, json={"name": " abc "}).status_code, 409)
        duplicate_branch = self.folder("花卉", root)
        self.assertEqual(self.request("POST", FOLDERS, json={"name": "第四级", "parent_id": self.source}).status_code, 422)
        self.assertEqual(self.request("PATCH", f"{FOLDERS}/{self.root}", json={"parent_id": self.branch}).status_code, 422)
        self.assertEqual(self.request("PATCH", f"{FOLDERS}/{self.branch}", json={"parent_id": root}).status_code, 409)
        self.assertEqual(self.request("PATCH", f"{FOLDERS}/{self.source}", json={"parent_id": root}).status_code, 422)
        self.assertEqual(self.request("DELETE", f"{FOLDERS}/{self.branch}").status_code, 409)
        self.assertEqual(self.request("DELETE", f"{FOLDERS}/{duplicate_branch}").status_code, 200)
        self.assertEqual(self.import_file(self.source, self.add_file()).status_code, 200)
        self.assertEqual(self.request("DELETE", f"{FOLDERS}/{self.source}").status_code, 409)
        moved = self.request("PATCH", f"{FOLDERS}/{self.branch}", json={"parent_id": root, "name": "植物"})
        self.assertEqual((moved.json()["name"], moved.json()["parent_id"], moved.json()["depth"]), ("植物", root, 2))
        leaf_parent = self.folder("插画", self.root)
        self.assertEqual(self.request("PATCH", f"{FOLDERS}/{self.source}", json={"parent_id": leaf_parent}).status_code, 200)
        self.assertEqual(self.images(self.source)["total"], 1)
        self.assertEqual(self.request("GET", IMAGES, params={"folder_id": self.branch}).status_code, 422)
        self.assertEqual(self.import_file(self.branch, self.add_file()).status_code, 422)

    def test_batch_requires_permission_for_every_image_and_preserves_shared_files(self):
        shared_file = self.add_file()
        own = self.import_file(self.source, shared_file).json()
        duplicate = self.import_file(self.source, shared_file, uid=4, name="另一个名字.png").json()
        self.assertEqual(duplicate, {"id": own["id"], "outcome": "duplicate"})
        foreign_owner = self.import_file(self.source, self.add_file(), uid=4).json()["id"]
        batch = {"image_ids": [own["id"], foreign_owner]}
        self.assertEqual(self.request("PATCH", IMAGES, 2, json=batch | {"folder_id": self.destination}).status_code, 403)
        self.assertEqual(self.request("POST", f"{IMAGES}/batch-delete", 2, json=batch).status_code, 403)
        self.assertEqual(self.request("POST", f"{IMAGES}/batch-delete", 7, json=batch).status_code, 404)
        first_page = self.images(self.source, 2, page_size=1)
        self.assertEqual(first_page["total"], 2)
        self.assertEqual([image["id"] for image in first_page["items"]], [foreign_owner])
        existing = self.import_file(self.destination, shared_file).json()["id"]
        self.assertEqual(self.request("PATCH", IMAGES, json=batch | {"folder_id": self.destination}).status_code, 409)
        self.assertEqual(self.images(self.source)["total"], 2)
        self.assertEqual(self.request("POST", f"{IMAGES}/batch-delete", 2, json={"image_ids": [existing]}).json(), {"count": 1})
        self.assertEqual(self.request("PATCH", IMAGES, json=batch | {"folder_id": self.destination}).json(), {"count": 2})
        self.assertEqual(self.images(self.source)["total"], 0)
        self.assertEqual(self.images(self.destination, 2, page=2, page_size=1)["items"][0]["name"], "图片.png")
        self.assertEqual(self.request("POST", f"{IMAGES}/batch-delete", json=batch).json(), {"count": 2})
        with self.sessions() as db:
            self.assertIsNotNone(db.get(ImageFile, shared_file))

    def test_move_check_identifies_existing_files_and_allows_moving_the_remaining_selection(self):
        shared_file = self.add_file()
        duplicate_id = self.import_file(self.source, shared_file).json()["id"]
        movable_id = self.import_file(self.source, self.add_file()).json()["id"]
        self.import_file(self.destination, shared_file)
        endpoint = f"{IMAGES}/check-move"
        selection = {"image_ids": [duplicate_id, movable_id]}
        same_folder = self.request("POST", endpoint, 2, json=selection | {"folder_id": self.source})
        self.assertEqual(same_folder.json(), {"statuses": {str(i): "already-there" for i in selection["image_ids"]}})
        move = selection | {"folder_id": self.destination}
        statuses = self.request("POST", endpoint, 2, json=move)
        self.assertEqual(statuses.json(), {"statuses": {str(duplicate_id): "duplicate", str(movable_id): "movable"}})
        self.assertEqual(self.request("POST", endpoint, 4, json=move).status_code, 403)
        self.assertEqual(self.request("POST", endpoint, 7, json=move).status_code, 404)
        self.assertEqual(self.request("PATCH", IMAGES, 2, json=move).status_code, 409)
        self.assertEqual(self.request("PATCH", IMAGES, 2, json=move | {"image_ids": [movable_id]}).json(), {"count": 1})
        self.assertEqual([item["id"] for item in self.images(self.source)["items"]], [duplicate_id])
        self.assertEqual(self.images(self.destination)["total"], 2)

    def test_batch_import_independently_recovers_a_failed_file(self):
        stream = BytesIO()
        Image.new("RGB", (3, 3), "blue").save(stream, format="PNG")
        valid, corrupt = stream.getvalue(), b"not a png"

        def upload(content):
            token = encrypt_secret(json.dumps({"user": 2, "company": 1, "purpose": "image-upload",
                "category": "creative", "key": "image-upload-tmp/company/1/test.png", "sha256": digest(content),
                "size": len(content), "mime": "image/png", "exp": int(time.time()) + 900}))
            return self.request("POST", IMAGES, 2, json={"folder_id": self.source, "name": "图片.png", "upload_token": token})

        with patch("app.image_files.read_image_object", side_effect=[corrupt, valid, valid]), \
             patch("app.image_files.save_content_image", return_value=("images/test.png", "https://img.example/test.png")):
            self.assertEqual(upload(corrupt).status_code, 400)
            self.assertEqual(upload(valid).json()["outcome"], "created")
            self.assertEqual(upload(valid).json()["outcome"], "duplicate")
        self.assertEqual(self.images(self.source)["total"], 1)
        self.assertEqual(self.import_file(self.source, self.add_file(size=3 * 1024 * 1024 + 1)).status_code, 422)

    def test_duplicate_check_matches_only_file_content_in_the_selected_company_folder(self):
        same_folder, other_folder, unplaced = (digest(label) for label in ("same", "other", "unplaced"))
        self.assertEqual(self.import_file(self.source, self.add_file(sha256=same_folder)).status_code, 200)
        self.assertEqual(self.import_file(self.destination, self.add_file(sha256=other_folder)).status_code, 200)
        self.add_file(sha256=unplaced)
        self.assertEqual(self.import_file(self.source, self.add_file()).status_code, 200)
        endpoint = f"{IMAGES}/check-duplicates"
        payload = {"folder_id": self.source, "sha256s": [same_folder, other_folder, unplaced, same_folder]}
        result = self.request("POST", endpoint, 4, json=payload)
        self.assertEqual(result.json(), {"duplicate_sha256s": [same_folder]})
        self.assertEqual(self.request("POST", endpoint, 7, json=payload).status_code, 404)
        self.assertEqual(self.request("POST", endpoint, 6, json=payload).status_code, 403)
        self.assertEqual(self.request("POST", endpoint, json=payload | {"folder_id": self.branch}).status_code, 422)
        self.assertEqual(self.request("POST", endpoint, json=payload | {"sha256s": ["bad hash"]}).status_code, 422)
        self.assertEqual(self.images(self.source)["total"], 2)
        self.assertEqual(self.images(self.destination)["total"], 1)

    def test_multi_folder_import_reuses_upload_and_skips_duplicates_per_directory(self):
        image_file = self.add_file()
        self.import_file(self.source, image_file)
        path = f"{IMAGES}/import-to-folders"
        payload = {"folder_ids": [self.source, self.destination, self.destination, self.branch],
                   "name": "花纹.png", "file_token": self.ticket(image_file, 2)}
        with patch("app.creative_materials.finish_upload", wraps=finish_upload) as finish:
            response = self.request("POST", path, 2, json=payload)
            self.assertEqual(response.status_code, 200, response.text)
            finish.assert_called_once()
        results = response.json()["results"]
        self.assertEqual(results[str(self.source)]["outcome"], "duplicate")
        self.assertEqual(results[str(self.destination)]["outcome"], "created")
        self.assertEqual(results[str(self.branch)]["outcome"], "error")
        self.assertEqual(self.request("POST", path, 2, json=payload).json()["results"][str(self.destination)]["outcome"], "duplicate")
        self.assertEqual(self.images(self.destination)["total"], 1)

    def test_copy_reuses_file_and_preserves_source_and_target_duplicates(self):
        duplicate_file, fresh_file = self.add_file(), self.add_file()
        duplicate = self.import_file(self.source, duplicate_file).json()["id"]
        fresh = self.import_file(self.source, fresh_file, name="花纹.png").json()["id"]
        self.import_file(self.destination, duplicate_file)
        path = f"{IMAGES}/copy"
        payload = {"source_folder_id": self.source, "folder_id": self.destination, "image_ids": [duplicate, fresh]}
        self.assertEqual(self.request("POST", path, 4, json=payload).status_code, 403)
        self.assertEqual(self.request("POST", path, 2, json=payload | {"folder_id": self.source}).status_code, 422)
        self.assertEqual(self.request("POST", path, 2, json=payload).json(), {"created": 1, "duplicate": 1})
        self.assertEqual(self.request("POST", path, 2, json=payload).json(), {"created": 0, "duplicate": 2})
        self.assertEqual(self.images(self.source)["total"], 2)
        copies = self.images(self.destination)["items"]
        self.assertEqual(len(copies), 2)
        self.assertNotEqual(copies[0]["id"], fresh)
        with self.sessions() as db:
            self.assertEqual(db.get(CreativeMaterialImage, copies[0]["id"]).image_file_id, fresh_file)

    def test_import_rechecks_folder_after_finishing_upload(self):
        file_id = self.add_file()

        def finish_then_delete(db, user, **kwargs):
            image_file = finish_upload(db, user, **kwargs)
            db.commit()
            with self.sessions.begin() as other:
                other.execute(delete(CreativeMaterialFolder).where(CreativeMaterialFolder.id == self.source))
            return image_file

        with patch("app.creative_materials.finish_upload", side_effect=finish_then_delete):
            self.assertEqual(self.import_file(self.source, file_id).status_code, 404)
        self.assertEqual(self.images(self.destination)["total"], 0)
