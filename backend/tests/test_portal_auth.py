import hashlib
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.api import app
from app.portal_auth import COOKIE, database, save_user
from app.recipe_api import get_recipe_service


class PortalAuthTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        environment = patch.dict(os.environ, {
            "PORTAL_AUTH_DB": str(Path(folder.name) / "auth.sqlite3"),
            "PORTAL_COOKIE_SECURE": "false",
            "RECIPE_ADMIN_API_KEY": "legacy-recipe-test",
            "INGREDIENT_ADMIN_API_KEY": "legacy-ingredient-test",
        })
        environment.start()
        self.addCleanup(environment.stop)
        self.password = "test-password-only-123"
        save_user("viewer", self.password, False, ["recipes.view"])
        save_user("editor", self.password, False, ["recipes.edit"])
        save_user("publisher", self.password, False, ["recipes.publish"])
        save_user("admin", self.password, True, [])
        self.service = MagicMock()
        self.service.repo.list_branches.return_value = []
        self.service.create_recipe.return_value = {"id": 1}
        self.service.publish.return_value = {"costing": None}
        app.dependency_overrides[get_recipe_service] = lambda: self.service
        self.addCleanup(app.dependency_overrides.clear)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def login(self, username="viewer"):
        response = self.client.post("/api/v1/auth/login", json={"username": username, "password": self.password},
                                    headers={"X-Portal-Request": "1"})
        self.assertEqual(response.status_code, 200, response.text)
        return {"X-CSRF-Token": response.json()["csrf_token"]}

    def test_login_cookie_session_logout_and_password_not_exposed(self):
        headers = self.login(" VIEWER ")
        response = self.client.get("/api/v1/auth/me")
        self.assertEqual(response.json()["username"], "viewer")
        self.assertNotIn("password_hash", response.json())
        self.assertEqual(response.headers["cache-control"], "no-store")
        token = self.client.cookies[COOKIE]
        with database() as db:
            self.assertIsNone(db.execute("SELECT * FROM sessions WHERE token_hash=?", (token,)).fetchone())
        self.assertEqual(self.client.post("/api/v1/auth/logout").status_code, 403)
        self.assertEqual(self.client.post("/api/v1/auth/logout", headers=headers).status_code, 204)
        self.assertEqual(self.client.get("/api/v1/auth/me").status_code, 401)
        self.client.cookies.set(COOKIE, token)
        self.assertEqual(self.client.get("/api/v1/auth/me").status_code, 401)

    def test_secure_cookie_is_default(self):
        with patch.dict(os.environ, {"PORTAL_COOKIE_SECURE": "true"}):
            response = self.client.post("/api/v1/auth/login", json={"username": "viewer", "password": self.password},
                                        headers={"X-Portal-Request": "1"})
        cookie = response.headers["set-cookie"].lower()
        for flag in ("secure", "httponly", "samesite=strict", "max-age=28800"):
            self.assertIn(flag, cookie)

    def test_bad_login_and_rate_limit(self):
        self.assertEqual(self.client.post("/api/v1/auth/login",
                                         json={"username": "viewer", "password": self.password}).status_code, 403)
        for _ in range(10):
            response = self.client.post("/api/v1/auth/login", json={"username": "viewer", "password": "wrong"},
                                        headers={"X-Portal-Request": "1"})
            self.assertEqual(response.status_code, 401)
        response = self.client.post("/api/v1/auth/login", json={"username": "viewer", "password": self.password},
                                    headers={"X-Portal-Request": "1"})
        self.assertEqual(response.status_code, 429)

    def test_unknown_and_disabled_accounts_return_same_login_error(self):
        with database() as db:
            db.execute("UPDATE users SET active=0 WHERE username='viewer'")
            db.commit()
        messages = []
        for username in ("unknown", "viewer"):
            response = self.client.post("/api/v1/auth/login",
                                        json={"username": username, "password": self.password},
                                        headers={"X-Portal-Request": "1"})
            self.assertEqual(response.status_code, 401)
            messages.append(response.json())
        self.assertEqual(messages[0], messages[1])

    def test_viewer_cannot_write_or_use_ingredient_admin(self):
        headers = self.login()
        self.assertEqual(self.client.get("/api/v1/recipe-lookups/branches").status_code, 200)
        body = {"recipe_code": "R1", "recipe_type": "BRANCH"}
        self.assertEqual(self.client.post("/api/v1/recipes", json=body, headers=headers).status_code, 403)
        self.assertEqual(self.client.get("/admin/ingredients").status_code, 403)
        self.assertEqual(self.client.get("/api/v1/ingredient-options").status_code, 403)
        self.assertEqual(self.client.post("/api/v1/ingredient-prices", json={}, headers=headers).status_code, 403)
        self.service.create_recipe.assert_not_called()

    def test_editor_write_requires_csrf_and_cannot_publish(self):
        headers = self.login("editor")
        body = {"recipe_code": "R1", "recipe_type": "BRANCH"}
        self.assertEqual(self.client.post("/api/v1/recipes", json=body).status_code, 403)
        self.assertEqual(self.client.post("/api/v1/recipes", json=body, headers=headers).status_code, 201)
        for suffix in ("publish", "discard", "costings"):
            self.assertEqual(self.client.post(f"/api/v1/recipe-versions/1/{suffix}",
                                             json={}, headers=headers).status_code, 403)
        self.service.publish.assert_not_called()

    def test_publisher_inherits_edit_and_can_publish(self):
        headers = self.login("publisher")
        self.assertEqual(self.client.get("/api/v1/auth/me").json()["permissions"],
                         ["recipes.edit", "recipes.publish", "recipes.view"])
        response = self.client.post("/api/v1/recipe-versions/1/publish",
                                    json={"effective_from": "2026-12-01", "lock_version": 1}, headers=headers)
        self.assertEqual(response.status_code, 200, response.text)

    def test_admin_shell_and_expired_session_no_key_fallback(self):
        self.login("admin")
        self.assertEqual(self.client.get("/admin/ingredients").status_code, 200)
        token_hash = hashlib.sha256(self.client.cookies[COOKIE].encode()).hexdigest()
        with database() as db:
            db.execute("UPDATE sessions SET expires=? WHERE token_hash=?", (int(time.time()) - 1, token_hash))
            db.commit()
        response = self.client.get("/api/v1/recipe-lookups/branches", headers={"X-API-Key": "legacy-recipe-test"})
        self.assertEqual(response.status_code, 401)

    def test_account_update_revokes_sessions_and_legacy_key_still_works(self):
        self.login()
        save_user("viewer", self.password, False, [])
        self.assertEqual(self.client.get("/api/v1/auth/me").status_code, 401)
        self.client.cookies.clear()
        self.assertEqual(self.client.get("/api/v1/recipe-lookups/branches",
                                         headers={"X-API-Key": "legacy-recipe-test"}).status_code, 200)
        self.assertEqual(self.client.get("/api/v1/recipe-lookups/branches").status_code, 401)
