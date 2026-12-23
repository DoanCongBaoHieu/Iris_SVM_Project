"""Integration checks against a disposable PostgreSQL database (not the app .env)."""
import os
import secrets
from unittest import SkipTest, TestCase
from unittest.mock import patch

from sqlalchemy import func, select, update


class AccessTests(TestCase):
    @classmethod
    def setUpClass(cls):
        database_url = os.environ.get("IRIS_TEST_DATABASE_URL", "")
        if not database_url:
            raise SkipTest("Set IRIS_TEST_DATABASE_URL to run the PostgreSQL integration test.")
        if database_url != "postgresql://iris_local@127.0.0.1:55439/iris_access_test":
            raise RuntimeError("Use the dedicated local iris_access_test database.")
        from fastapi.testclient import TestClient

        cls.enterClassContext(patch.dict(os.environ, {
            "DATABASE_URL": database_url,
            "IRIS_SESSION_SECRET": secrets.token_urlsafe(48),
        }))
        cls.enterClassContext(patch("dotenv.load_dotenv", return_value=False))
        from backend.app import app
        cls.client = cls.enterClassContext(TestClient(app))

    def history_count(self):
        from backend.database import SessionLocal
        from backend.models import PredictionHistory

        with SessionLocal() as db:
            return db.scalar(select(func.count()).select_from(PredictionHistory))

    def test_access_and_history(self):
        from uuid import uuid4

        client = self.client
        users = []
        for _ in range(2):
            credentials = {"username": f"qa_{uuid4().hex}", "password": "local-test-password"}
            self.assertEqual(client.post("/register", json=credentials).status_code, 200)
            login = client.post("/login", json=credentials)
            self.assertEqual(login.status_code, 200)
            users.append((login.json(), credentials))

        member, credentials = users[0]
        other = users[1][0]
        path = f"/history/{member['user_id']}"
        sample = dict(sepal_length=5.1, sepal_width=3.5, petal_length=1.4, petal_width=0.2)
        kernels = ["linear", "rbf", "polynomial", "sigmoid"]
        before = self.history_count()
        for _ in range(2):
            result = client.post("/predict", json={**sample, "kernels": kernels, "user_id": member["user_id"]})
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()["main_result"], "setosa")
            self.assertEqual(set(result.json()["comparison_results"]), set(kernels))
            self.assertFalse(result.json()["history_saved"])
            batch = client.post("/predict/batch", json={"samples": [sample], "kernel": "rbf"})
            self.assertEqual(batch.status_code, 200)
            self.assertEqual(batch.json()["counts"]["setosa"], 1)
            self.assertFalse(batch.json()["history_saved"])

        self.assertEqual(self.history_count(), before)
        print(f"Guest prediction history count: {before} -> {self.history_count()}")
        self.assertEqual(client.get(path).status_code, 401)
        self.assertEqual(client.delete(path).status_code, 401)
        self.assertEqual(client.delete(f"{path}/1").status_code, 401)
        change = {"current_password": credentials["password"], "new_password": "new-local-test-password"}
        self.assertEqual(client.post("/change-password", json=change).status_code, 401)
        for endpoint, payload in [("/predict", sample), ("/predict/batch", {"samples": [sample]})]:
            self.assertEqual(client.post(endpoint, json=payload, headers={"Authorization": "Bearer invalid"}).status_code, 401)

        headers = {"Authorization": f"Bearer {member['access_token']}"}
        other_headers = {"Authorization": f"Bearer {other['access_token']}"}
        self.assertEqual(client.get("/session", headers=headers).json()["user_id"], member["user_id"])
        self.assertTrue(client.post("/predict", json={**sample, "user_id": other["user_id"]}, headers=headers).json()["history_saved"])
        self.assertEqual(self.history_count(), before + 1)
        history = client.get(path, headers=headers).json()["history"]
        record_path = f"{path}/{history[0]['id']}"
        self.assertEqual(client.get(path, headers=other_headers).status_code, 403)
        self.assertEqual(client.delete(path, headers=other_headers).status_code, 403)
        self.assertEqual(client.delete(record_path, headers=other_headers).status_code, 403)
        self.assertEqual(client.delete(record_path, headers=headers).json()["deleted"], 1)
        self.assertEqual(client.post("/change-password", json=change, headers=headers).status_code, 200)
        self.assertEqual(client.get("/session", headers=headers).status_code, 401)
        credentials["password"] = change["new_password"]
        new_token = client.post("/login", json=credentials).json()["access_token"]
        new_headers = {"Authorization": f"Bearer {new_token}"}
        self.assertEqual(client.post("/logout", headers=new_headers).status_code, 200)
        self.assertEqual(client.get("/session", headers=new_headers).status_code, 401)

        from backend.database import SessionLocal
        from backend.models import LoginSession

        with SessionLocal.begin() as db:
            db.execute(update(LoginSession).where(LoginSession.user_id == other["user_id"]).values(expires_at=0))
        self.assertEqual(client.post("/predict", json=sample, headers=other_headers).status_code, 401)
