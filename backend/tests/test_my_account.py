from datetime import datetime, timedelta
import unittest

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import main
from app.database import Base, get_db
from app.models import Company, Role, User
from app.security import create_access_token


class MyAccountTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        self.user_ids = {}
        self.tokens = {}
        with self.sessions() as db:
            db.add(Company(id=1, name="测试公司"))
            for user_id, role in enumerate(Role, start=1):
                user = User(
                    id=user_id, company_id=None if role == Role.SUPER_ADMIN else 1,
                    email=f"{role.value}@example.com", name=role.value, user_code=f"{user_id:02}",
                    password_hash="unused", role=role,
                    supply_expires_at=datetime.utcnow() + timedelta(days=30),
                )
                db.add(user)
                self.user_ids[role] = user_id
            db.commit()
            for role, user_id in self.user_ids.items():
                self.tokens[role] = create_access_token(db.get(User, user_id))

        def override_get_db():
            with self.sessions() as db:
                yield db

        main.app.dependency_overrides[get_db] = override_get_db
        self.client = TestClient(main.app)

    def tearDown(self):
        self.client.close()
        main.app.dependency_overrides.clear()
        self.engine.dispose()

    def patch_account(self, role, payload):
        return self.client.patch("/me", json=payload, headers={"Authorization": f"Bearer {self.tokens[role]}"})

    def test_only_initial_company_admin_can_create_admins(self):
        password = "test-password"
        response = self.client.post("/admin/companies", headers={
            "Authorization": f"Bearer {self.tokens[Role.SUPER_ADMIN]}",
        }, json={
            "name": "第二家公司", "admin_name": "初始管理员",
            "admin_email": "owner@example.com", "admin_password": password,
        })
        self.assertEqual(response.status_code, 200, response.text)
        company_id = response.json()["id"]

        def login(email):
            result = self.client.post("/auth/login", json={"email": email, "password": password})
            self.assertEqual(result.status_code, 200, result.text)
            return {"Authorization": "Bearer " + result.json()["access_token"]}

        owner = login("owner@example.com")
        payload = {
            "name": "管理员", "user_code": "AD", "email": "second@example.com",
            "password": password, "role": "company_admin",
        }
        for field in ("group_id", "design_group_id"):
            result = self.client.post("/members", headers=owner, json=payload | {field: 1})
            self.assertEqual(result.status_code, 400, result.text)
        result = self.client.post("/members", headers=owner, json=payload)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["company_id"], company_id)
        self.assertEqual(result.json()["role"], "company_admin")
        second = login(payload["email"])
        members = self.client.get("/members", headers=second).json()
        self.assertEqual({m["email"]: m["is_initial_admin"] for m in members}, {
            "owner@example.com": True, "second@example.com": False,
        })
        third = payload | {"email": "third@example.com", "user_code": "AA"}
        result = self.client.post("/members", headers=second, json=third)
        self.assertEqual(result.status_code, 403, result.text)
        result = self.client.post("/members", headers=second, json=third | {"role": "member"})
        self.assertEqual(result.status_code, 200, result.text)
        url = f"/members/{result.json()['id']}"
        result = self.client.put(url, headers=second, json={"role": "company_admin"})
        self.assertEqual(result.status_code, 422, result.text)
        result = self.client.post("/members", headers=owner, json=payload | {
            "email": "fourth@example.com", "user_code": "AB",
        })
        self.assertEqual(result.status_code, 200, result.text)

    def test_company_admin_can_update_own_account(self):
        response = self.patch_account(Role.COMPANY_ADMIN, {"name": "新管理员", "user_code": "AD"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["name"], "新管理员")
        self.assertEqual(response.json()["user_code"], "AD")
        with self.sessions() as db:
            user = db.get(User, self.user_ids[Role.COMPANY_ADMIN])
            self.assertEqual((user.name, user.user_code), ("新管理员", "AD"))

    def test_other_roles_cannot_change_name_or_user_code(self):
        for role in Role:
            if role == Role.COMPANY_ADMIN:
                continue
            for payload in ({"name": "越权修改"}, {"user_code": "ZZ"}, {"name": "越权修改", "user_code": "ZZ"}):
                with self.subTest(role=role, payload=payload):
                    response = self.patch_account(role, payload)
                    self.assertEqual(response.status_code, 403, response.text)
                    with self.sessions() as db:
                        user = db.get(User, self.user_ids[role])
                        self.assertEqual((user.name, user.user_code), (role.value, f"{user.id:02}"))

    def test_admin_cannot_use_a_member_code(self):
        response = self.patch_account(Role.COMPANY_ADMIN, {"name": "新管理员", "user_code": f"{self.user_ids[Role.MEMBER]:02}"})
        self.assertEqual(response.status_code, 400, response.text)
        with self.sessions() as db:
            self.assertEqual(db.get(User, self.user_ids[Role.COMPANY_ADMIN]).name, Role.COMPANY_ADMIN.value)


if __name__ == "__main__":
    unittest.main()
