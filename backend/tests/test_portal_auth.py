import hashlib
import json
import os
import tempfile
import time
import unittest
from datetime import date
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

    def test_pdf_display_names_are_admin_only(self):
        self.service.repo.list_display_names.return_value = []
        for username in ("viewer", "editor"):
            headers = self.login(username)
            self.assertEqual(self.client.get("/api/v1/recipe-display-names").status_code, 403)
            self.assertEqual(self.client.post("/api/v1/recipe-display-names/import/preview",
                                              headers=headers).status_code, 403)
            self.client.cookies.clear()
        self.login("admin")
        self.assertEqual(self.client.get("/api/v1/recipe-display-names").status_code, 200)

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
                         ["recipes.edit", "recipes.publish", "recipes.view", "scope.branch",
                          "scope.central_kitchen"])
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

    def test_legacy_account_without_scope_gets_both_scopes(self):
        with database() as db:
            db.execute("UPDATE users SET permissions=? WHERE username='viewer'", ('["recipes.view"]',))
            db.commit()
        self.login()
        permissions = self.client.get("/api/v1/auth/me").json()["permissions"]
        self.assertIn("scope.central_kitchen", permissions)
        self.assertIn("scope.branch", permissions)

    def test_migration_grants_withdrawal_permissions_from_food_cost_scopes(self):
        with database() as db:
            for username, permissions in (("viewer", ["food_cost.view", "scope.branch"]),
                                          ("editor", ["food_cost.view"]), ("publisher", ["recipes.view"])):
                db.execute("UPDATE users SET permissions=? WHERE username=?", (json.dumps(permissions), username))
            db.execute("ALTER TABLE users DROP COLUMN waste_branches")
            db.execute("ALTER TABLE users DROP COLUMN stock_branches")
            db.execute("PRAGMA user_version=0")
            db.commit()
        with database() as db:
            migrated = {row["username"]: json.loads(row["permissions"]) for row in db.execute("SELECT * FROM users")}
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 3)
        self.assertEqual(migrated["viewer"], ["food_cost.view", "scope.branch", "withdrawals.branch"])
        self.assertEqual(migrated["editor"], ["food_cost.view", "withdrawals.branch", "withdrawals.central_kitchen"])
        self.assertEqual(migrated["publisher"], ["recipes.view"])

    def test_waste_permission_and_branch_assignment_control_access(self):
        branches = [{"branch_key": "7", "branch_thai": "สาขา 7", "branch": "B7"},
                    {"branch_key": "8", "branch_thai": None, "branch": "B8"}]
        with patch("app.waste_api.open_connection"), \
                patch("app.waste_api.FoodCostRepository") as branches_repo, \
                patch("app.waste_api.WasteRepository") as waste_repo:
            branches_repo.return_value.sales_shops.return_value = branches
            waste_repo.return_value.list_documents.return_value = []
            headers = self.login("admin")
            response = self.client.put("/api/v1/admin/users/viewer", headers=headers, json={
                "permissions": ["waste.branch"], "waste_branches": ["7"],
            })
            self.assertEqual(response.status_code, 200, response.text)
            self.client.cookies.clear()
            self.login()
            self.assertEqual(self.client.get("/api/v1/waste/branches").json(), [{"code": "7", "name": "สาขา 7"}])
            dates = "?start=2026-12-01&end=2026-12-31"
            for branch in ("8", "CK"):
                self.assertEqual(self.client.get(f"/api/v1/waste/{branch}/documents{dates}").status_code, 403)
            waste_repo.return_value.list_documents.assert_not_called()
            self.assertEqual(self.client.get(f"/api/v1/waste/7/documents{dates}").status_code, 200)

    def _real_service_dependency(self, recipes: dict, versions: dict):
        """Run the real get_recipe_service (scope check) with a fake repository."""
        app.dependency_overrides.pop(get_recipe_service, None)
        repo = MagicMock()
        repo.get_recipe.side_effect = lambda recipe_id: recipes.get(recipe_id)
        repo.get_version.side_effect = lambda version_id: versions.get(version_id)
        self.service.repo = repo
        repo.list_recipes.return_value = ([], 0)
        for target, value in (("open_connection", MagicMock()), ("RecipeRepository", lambda _: repo),
                              ("RecipeService", lambda *args, **kwargs: self.service),
                              ("_mongo_client", MagicMock())):
            patcher = patch(f"app.recipe_api.{target}", value)
            patcher.start()
            self.addCleanup(patcher.stop)
        return repo

    def test_central_kitchen_scope_blocks_branch_recipes(self):
        save_user("ck", self.password, False, ["recipes.edit", "scope.central_kitchen"])
        repo = self._real_service_dependency(
            {1: {"recipe_type": "CENTRAL_KITCHEN"}, 2: {"recipe_type": "BRANCH"}},
            {10: {"recipe_id": 1}, 20: {"recipe_id": 2}})
        headers = self.login("ck")
        self.assertEqual(self.client.get("/api/v1/recipes").status_code, 200)
        self.assertEqual(repo.list_recipes.call_args.kwargs["recipe_type"], "CENTRAL_KITCHEN")
        self.assertEqual(self.client.get("/api/v1/recipes?recipe_type=BRANCH").status_code, 403)
        self.assertEqual(self.client.post("/api/v1/recipes", json={"recipe_code": "M1", "recipe_type": "BRANCH"},
                                          headers=headers).status_code, 403)
        self.service.create_recipe.assert_not_called()
        self.service.recipe_detail.return_value = {"id": 1}
        self.assertEqual(self.client.get("/api/v1/recipes/1").status_code, 200)
        self.assertEqual(self.client.get("/api/v1/recipes/2").status_code, 403)
        self.service.get_version.return_value = {"id": 10}
        self.assertEqual(self.client.get("/api/v1/recipe-versions/10").status_code, 200)
        self.assertEqual(self.client.get("/api/v1/recipe-versions/20").status_code, 403)

    def test_bulk_publish_requires_publish_permission_and_scope(self):
        save_user("ckpub", self.password, False, ["recipes.publish", "scope.central_kitchen"])
        repo = self._real_service_dependency(
            {1: {"id": 1, "recipe_code": "CK1", "recipe_type": "CENTRAL_KITCHEN"},
             2: {"id": 2, "recipe_code": "BR1", "recipe_type": "BRANCH"},
             3: {"id": 3, "recipe_code": "CK2", "recipe_type": "CENTRAL_KITCHEN"}},
            {10: {"recipe_id": 1, "recipe_name": "น้ำซุป", "version_no": 2},
             20: {"recipe_id": 2, "recipe_name": "ผัดไทย", "version_no": 1},
             30: {"recipe_id": 3, "recipe_name": "ซอส", "version_no": 1}})
        repo.list_drafts.return_value = []
        body = {"effective_from": "2026-12-20", "items": [{"version_id": 10, "lock_version": 3}]}
        headers = self.login("editor")
        self.assertEqual(self.client.post("/api/v1/recipe-drafts/publish", json=body, headers=headers).status_code,
                         403)
        self.client.cookies.clear()
        headers = self.login("ckpub")
        self.assertEqual(self.client.get("/api/v1/recipe-drafts").status_code, 200)
        repo.list_drafts.assert_called_once_with(["CENTRAL_KITCHEN"])
        self.assertEqual(self.client.get("/api/v1/recipe-drafts?recipe_type=BRANCH").status_code, 403)
        mixed = {**body, "items": [*body["items"], {"version_id": 20, "lock_version": 1}]}
        self.assertEqual(self.client.post("/api/v1/recipe-drafts/publish", json=mixed, headers=headers).status_code,
                         403)
        self.service.publish.assert_not_called()
        duplicate = {**body, "items": body["items"] * 2}
        self.assertEqual(self.client.post("/api/v1/recipe-drafts/publish", json=duplicate,
                                          headers=headers).status_code, 422)

        from app.services.recipe_service import RecipeError

        def publish(version_id, effective_from, lock_version):
            if version_id == 30:
                raise RecipeError(409, "มี V1 มีผลวันที่ 2026-12-20 อยู่แล้ว")
            return {"costing": {"is_complete": True}}
        self.service.publish.side_effect = publish
        body["items"] += [{"version_id": 30, "lock_version": 1}, {"version_id": 99, "lock_version": 1}]
        response = self.client.post("/api/v1/recipe-drafts/publish", json=body, headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual((result["published"], result["failed"]), (1, 2))
        self.assertEqual([(i["version_id"], i["ok"]) for i in result["items"]], [(10, True), (30, False), (99, False)])
        self.assertIn("อยู่แล้ว", result["items"][1]["error"])
        self.assertEqual(self.service.publish.call_count, 2)
        self.service.publish.assert_any_call(10, date(2026, 12, 20), 3)

    def test_admin_manages_users_but_not_own_admin_flag(self):
        admin_headers = self.login("admin")
        users = self.client.get("/api/v1/admin/users").json()
        self.assertEqual([user["username"] for user in users], ["admin", "editor", "publisher", "viewer"])
        response = self.client.put("/api/v1/admin/users/viewer", headers=admin_headers, json={
            "admin": False, "active": True, "permissions": ["recipes.view", "scope.branch", "food_cost.view"]})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["permissions"], ["food_cost.view", "recipes.view", "scope.branch"])
        self.assertEqual(self.client.put("/api/v1/admin/users/admin", headers=admin_headers, json={
            "admin": False, "permissions": []}).status_code, 422)
        self.assertEqual(self.client.put("/api/v1/admin/users/viewer", headers=admin_headers, json={
            "permissions": ["unknown"]}).status_code, 422)
        response = self.client.post("/api/v1/admin/users", headers=admin_headers, json={
            "username": "NewUser", "password": self.password, "permissions": ["recipes.view"]})
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.json()["username"], "newuser")
        self.assertEqual(self.client.post("/api/v1/admin/users", headers=admin_headers, json={
            "username": "newuser", "password": self.password}).status_code, 409)

        self.client.cookies.clear()
        self.login("viewer")
        self.assertEqual(self.client.get("/api/v1/auth/me").json()["permissions"],
                         ["food_cost.view", "recipes.view", "scope.branch"])
        self.assertEqual(self.client.get("/api/v1/admin/users").status_code, 403)

    def test_deactivating_user_revokes_sessions(self):
        self.login()
        viewer_cookie = self.client.cookies[COOKIE]
        self.client.cookies.clear()
        admin_headers = self.login("admin")
        self.assertEqual(self.client.put("/api/v1/admin/users/viewer", headers=admin_headers, json={
            "active": False, "permissions": ["recipes.view"]}).status_code, 200)
        self.client.cookies.clear()
        self.client.cookies.set(COOKIE, viewer_cookie)
        self.assertEqual(self.client.get("/api/v1/auth/me").status_code, 401)
