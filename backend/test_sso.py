"""SSO integration against a synthetic issuer and a dedicated local PostgreSQL DB."""
from base64 import b64encode
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from threading import Thread
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4


class SettingsTest(unittest.TestCase):
    def test_disabled_does_not_require_supabase(self):
        from backend.sso import SSOSettings

        self.assertIsNone(SSOSettings.from_env({"SSO_ENABLED": "false"}))

    def test_enabled_requires_central_database(self):
        from backend.sso import SSOSettings

        with self.assertRaisesRegex(RuntimeError, "SUPABASE_DATABASE_URL"):
            SSOSettings.from_env({"SSO_ENABLED": "true"})


class SSORoundTripTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        admin_url = os.getenv("IRIS_TEST_SSO_ADMIN_URL")
        if not admin_url:
            raise unittest.SkipTest("Configure the local iris_sso_test database to run the OIDC integration check.")
        if admin_url != "postgresql://iris_local@127.0.0.1:55439/iris_sso_test":
            raise RuntimeError("Use the dedicated local iris_sso_test database.")

        import jwt
        import psycopg
        from authlib.oauth2.rfc7636 import create_s256_code_challenge
        from cryptography.hazmat.primitives.asymmetric import ec
        from fastapi.testclient import TestClient

        cls.user, cls.other_user = uuid4(), uuid4()
        cls.admin_url = admin_url
        with psycopg.connect(admin_url) as db:
            for user_id in (cls.user, cls.other_user):
                db.execute("INSERT INTO auth.users (id) VALUES (%s)", (user_id,))

        signing_key = ec.generate_private_key(ec.SECP256R1())
        other_signing_key = ec.generate_private_key(ec.SECP256R1())
        public_key = jwt.algorithms.ECAlgorithm.to_jwk(signing_key.public_key(), as_dict=True)
        public_key.update(kid="test-key", alg="ES256", use="sig")
        client_id, secret = "iris-test-client", "synthetic-client-secret"
        cls.pending_codes = {}
        cls.token_requests = []

        class Issuer(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, payload, code=200):
                data = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path.endswith("/openid-configuration"):
                    self.reply({
                        "issuer": cls.issuer,
                        "authorization_endpoint": cls.issuer + "/oauth/authorize",
                        "token_endpoint": cls.issuer + "/oauth/token",
                        "jwks_uri": cls.issuer + "/.well-known/jwks.json",
                        "id_token_signing_alg_values_supported": ["ES256"],
                        "token_endpoint_auth_methods_supported": ["client_secret_basic"],
                        "code_challenge_methods_supported": ["S256"],
                        "response_types_supported": ["code"],
                        "scopes_supported": ["openid", "profile"],
                    })
                elif self.path.endswith("/jwks.json"):
                    self.reply({"keys": [public_key]})
                else:
                    self.reply({}, 404)

            def do_POST(self):
                form = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
                cls.token_requests.append(form)
                record = cls.pending_codes.pop(form.get("code", [""])[0], None)
                expected_auth = "Basic " + b64encode(f"{client_id}:{secret}".encode()).decode()
                if (not record or self.headers.get("Authorization") != expected_auth
                        or form.get("redirect_uri") != [cls.redirect_uri]
                        or create_s256_code_challenge(form.get("code_verifier", [""])[0]) != record["challenge"]):
                    self.reply({"error": "invalid_grant"}, 400)
                    return
                now = int(time.time())
                overrides = record["claims"].copy()
                key = other_signing_key if overrides.pop("invalid_signature", False) else signing_key
                claims = {
                    "iss": cls.issuer, "aud": client_id, "iat": now - 10, "exp": now + 300,
                    "nonce": record["nonce"], "sub": str(record["user"]), "name": "Iris test member",
                    **overrides,
                }
                self.reply({
                    "access_token": "discarded", "token_type": "Bearer",
                    "id_token": jwt.encode(claims, key, algorithm="ES256", headers={"kid": "test-key"}),
                })

        cls.redirect_uri = "http://localhost:8001/auth/sso/callback"
        server = ThreadingHTTPServer(("localhost", 0), Issuer)
        cls.addClassCleanup(server.server_close)
        Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.shutdown)
        issuer_root = f"http://localhost:{server.server_port}"
        cls.issuer = issuer_root + "/auth/v1"
        cls.enterClassContext(patch.dict(os.environ, {
            "SSO_ENABLED": "true", "SUPABASE_URL": issuer_root,
            "SSO_CLIENT_ID": client_id, "SSO_CLIENT_SECRET": secret,
            "SSO_REDIRECT_URI": cls.redirect_uri, "SSO_FRONTEND_URL": "http://localhost:5501",
            "SUPABASE_DATABASE_URL": "postgresql://iris_app_runtime@127.0.0.1:55439/iris_sso_test",
            "DATABASE_URL": "unused-in-sso-mode", "IRIS_SESSION_SECRET": "isolated-test-secret-only-32-characters",
        }))
        cls.enterClassContext(patch("dotenv.load_dotenv", return_value=False))
        from backend.app import app

        cls.client = cls.enterClassContext(TestClient(app, base_url="http://localhost:8001", follow_redirects=False))

    def authorize(self, user_id, *, bad_state=False, signup=False, **claims):
        client = self.client
        client.cookies.clear()
        start = client.get("/auth/sso/login", params={"register": signup})
        self.assertEqual(start.status_code, 303)
        self.assertIn("HttpOnly", start.headers["set-cookie"])
        auth = parse_qs(urlsplit(start.headers["location"]).query)
        self.assertEqual(auth["code_challenge_method"], ["S256"])
        self.assertIn("openid", auth["scope"][0].split())
        self.assertNotIn("client_secret", auth)
        code = uuid4().hex
        self.pending_codes[code] = {
            "user": user_id, "challenge": auth["code_challenge"][0],
            "nonce": auth["nonce"][0], "claims": claims,
        }
        state = "wrong" if bad_state else auth["state"][0]
        callback = "/auth/sso/callback?" + urlencode({"state": state, "code": code})
        return client.get(callback), callback

    def test_rejects_invalid_callbacks(self):
        before = len(self.token_requests)
        response, _ = self.authorize(self.user, bad_state=True)
        self.assertTrue(response.headers["location"].endswith("login=failed"))
        self.assertEqual(len(self.token_requests), before)
        for claims in ({"nonce": "wrong"}, {"aud": "wrong"}, {"iss": "wrong"},
                       {"client_id": "wrong"}, {"exp": int(time.time()) - 5},
                       {"invalid_signature": True}):
            with self.subTest(claims=claims):
                response, _ = self.authorize(self.user, **claims)
                self.assertTrue(response.headers["location"].endswith("login=failed"))
                self.assertEqual(self.client.get("/auth/sso/me").status_code, 401)

    def test_authenticated_history_guest_and_logout(self):
        import psycopg

        client = self.client
        client.cookies.clear()
        sample = dict(sepal_length=5.1, sepal_width=3.5, petal_length=1.4, petal_width=.2, kernels=["linear"])
        origin = {"Origin": "http://localhost:5501"}
        preflight = client.options("/predict", headers={
            **origin, "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type",
        })
        self.assertEqual(preflight.headers["access-control-allow-origin"], origin["Origin"])
        self.assertEqual(preflight.headers["access-control-allow-credentials"], "true")
        with psycopg.connect(self.admin_url) as db:
            before = db.execute("SELECT count(*) FROM iris.prediction_history").fetchone()[0]
        guest = client.post("/predict", json=sample)
        self.assertEqual(guest.json()["main_result"], "setosa")
        self.assertFalse(guest.json()["history_saved"])
        batch = client.post("/predict/batch", json={"samples": [sample]})
        self.assertEqual(batch.status_code, 200)
        self.assertEqual(batch.json()["counts"]["setosa"], 1)
        self.assertFalse(batch.json()["history_saved"])
        with psycopg.connect(self.admin_url) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM iris.prediction_history").fetchone()[0], before)
        self.assertEqual(client.get(f"/history/{self.user}").status_code, 401)
        self.assertEqual(client.post("/register", json={"username": "example", "password": "example"}).status_code, 404)

        response, callback = self.authorize(self.user, signup=True)
        self.assertEqual(response.headers["location"], "http://localhost:5501/index.html")
        self.assertIn("httponly", response.headers["set-cookie"].lower())
        self.assertNotIn("access_token", response.headers["location"])
        self.assertTrue(client.get(callback).headers["location"].endswith("login=failed"))
        self.assertEqual(client.get("/auth/sso/me").json()["user_id"], str(self.user))
        self.assertEqual(client.post("/predict", json=sample).status_code, 403)
        result = client.post("/predict", json=sample, headers=origin)
        self.assertTrue(result.json()["history_saved"])
        self.assertEqual(result.json()["main_result"], guest.json()["main_result"])
        saved = client.get(f"/history/{self.user}").json()["history"]
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["comparison_kernels"], ["linear"])
        self.assertEqual(client.get(f"/history/{self.other_user}").status_code, 403)
        self.assertEqual(client.delete(f"/history/{self.other_user}", headers=origin).status_code, 403)

        from backend.app import app

        runtime = app.state.sso.store
        with runtime.for_user(self.other_user) as connection:
            self.assertEqual(connection.exec_driver_sql("SELECT count(*) FROM iris.prediction_history").scalar(), 0)
        with runtime.engine.connect() as connection:
            self.assertEqual(connection.exec_driver_sql("SELECT count(*) FROM iris.prediction_history").scalar(), 0)
        with psycopg.connect(self.admin_url) as db:
            self.assertEqual(db.execute("SELECT user_id FROM iris.prediction_history WHERE id = %s", (saved[0]["id"],)).fetchone()[0], self.user)

        self.assertEqual(client.delete(f"/history/{self.user}/{saved[0]['id']}", headers=origin).json()["deleted"], 1)
        self.assertEqual(client.post("/auth/sso/logout", headers=origin).status_code, 200)
        self.assertEqual(client.get("/auth/sso/me").status_code, 401)

        self.assertTrue(self.authorize(self.user)[0].headers["location"].endswith("/index.html"))
        with psycopg.connect(self.admin_url) as db:
            db.execute("UPDATE iris.sso_sessions SET expires_at = now() WHERE user_id = %s", (self.user,))
        self.assertEqual(client.get("/auth/sso/me").status_code, 401)
