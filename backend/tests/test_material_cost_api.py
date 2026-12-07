import os
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

from bson.decimal128 import Decimal128
from fastapi import Request
from fastapi.testclient import TestClient

from app.api import app
from app.material_cost_api import get_repository, price_row
from app.portal_auth import require_permission, save_user
from app.repositories.ingredient_repository import IngredientRepository, THAI_TZ


class MaterialCostTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        environment = patch.dict(os.environ, {"PORTAL_AUTH_DB": str(Path(folder.name) / "auth.sqlite3"),
                                              "PORTAL_COOKIE_SECURE": "false"})
        environment.start()
        self.addCleanup(environment.stop)
        self.password = "test-password-only-456"
        save_user("cost", self.password, False, ["material_cost.view"])
        save_user("recipe", self.password, False, ["recipes.view"])
        self.repository = MagicMock()
        self.repository.monthly_price_history.return_value = {"items": [], "total": 0}
        self.repository.list_material_options.return_value = [{"code": "A", "name": "Material A"}]

        def repository(request: Request):
            require_permission(request, "material_cost.view")
            return self.repository

        app.dependency_overrides[get_repository] = repository
        self.addCleanup(app.dependency_overrides.clear)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def login(self, username="cost"):
        response = self.client.post("/api/v1/auth/login", json={"username": username, "password": self.password},
                                    headers={"X-Portal-Request": "1"})
        self.assertEqual(response.status_code, 200, response.text)
        return {"X-CSRF-Token": response.json()["csrf_token"]}

    def test_auth_and_month_filter_all_selected_and_empty(self):
        body = {"year": 2026, "month": 12}
        self.assertEqual(self.client.post("/api/v1/material-cost/report", json=body).status_code, 401)
        self.login("recipe")
        self.assertEqual(self.client.get("/api/v1/material-cost/ingredients").status_code, 403)
        headers = self.login()
        for codes in (None, ["A", "B"], []):
            response = self.client.post("/api/v1/material-cost/report", json={**body, "codes": codes, "page": 2},
                                        headers=headers)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json(), {"items": [], "total": 0, "year": 2026, "month": 12,
                                               "end_year": 2026, "end_month": 12})
            self.repository.monthly_price_history.assert_called_with(
                datetime(2026, 12, 1, tzinfo=THAI_TZ), datetime(2027, 1, 1, tzinfo=THAI_TZ), codes, 2, 50)
        self.assertEqual(self.client.get("/api/v1/material-cost/ingredients").json()[0]["code"], "A")
        for invalid in ({"month": 13}, {"month": 0}, {"year": 0}, {"page_size": 201}):
            self.assertEqual(self.client.post("/api/v1/material-cost/report", json={**body, **invalid},
                                             headers=headers).status_code, 422)

    def test_range_is_inclusive_across_years_and_validated(self):
        headers = self.login()
        response = self.client.post("/api/v1/material-cost/report", headers=headers, json={
            "year": 2025, "month": 11, "end_year": 2026, "end_month": 2})
        self.assertEqual(response.status_code, 200, response.text)
        self.repository.monthly_price_history.assert_called_with(
            datetime(2025, 11, 1, tzinfo=THAI_TZ), datetime(2026, 3, 1, tzinfo=THAI_TZ), None, 1, 50)
        for invalid in ({"end_year": 2025, "end_month": 10},   # end before start
                        {"end_year": 2026},                      # end_month missing
                        {"end_year": 2030, "end_month": 11}):    # 61 months
            self.assertEqual(self.client.post("/api/v1/material-cost/report", headers=headers, json={
                "year": 2025, "month": 11, **invalid}).status_code, 422, invalid)

    def test_exact_prices_unit_conversion_thai_date_and_missing_prices(self):
        document = {"code": "A", "name": "Material", "baseUnit": "KG", "history": {
            "_id": "price-a",
            "price": {"amount": Decimal128("150.75"), "quantity": Decimal128("2"), "unitCode": "BAG"},
            "baseQuantity": Decimal128("10"), "baseUnit": "KG",
            "effectiveAt": datetime(2026, 11, 30, 17), "source": {"type": "manual"},
        }}
        row = price_row(document)
        self.assertEqual(row["effective_date"], "2026-12-01")
        self.assertEqual(row["unit_price"], "75.375")
        self.assertEqual(row["base_unit_price"], "15.075")
        self.assertEqual(row["amount"], "150.75")
        self.assertEqual(row["unit"], "BAG")
        self.assertIsNone(row["issue"])
        document["history"]["price"]["quantity"] = Decimal128("0")
        self.assertEqual(price_row(document)["issue"], "ข้อมูลราคาไม่ถูกต้อง")
        missing = price_row({"code": "B", "name": "No prices", "baseUnit": "KG"})
        self.assertIsNone(missing["unit_price"])
        self.assertEqual(missing["issue"], "ไม่มีประวัติราคาในช่วงที่เลือก")

    def test_repository_pipeline_bounds_paginates_and_preserves_unpriced_materials(self):
        db = MagicMock()
        client = MagicMock()

        @contextmanager
        def database():
            yield db

        client.get_database = database
        db["ingredients"].aggregate.return_value = iter([{"items": [], "count": [{"total": 17}]}])
        repo = IngredientRepository(client)
        start, end = datetime(2026, 2, 1, tzinfo=THAI_TZ), datetime(2026, 3, 1, tzinfo=THAI_TZ)
        self.assertEqual(repo.monthly_price_history(start, end, ["A"], 2, 10), {"items": [], "total": 17})
        pipeline = db["ingredients"].aggregate.call_args.args[0]
        self.assertEqual(pipeline[0]["$match"], {"code": {"$in": ["A"]}})
        self.assertEqual(pipeline[1]["$lookup"]["pipeline"][0]["$match"]["effectiveAt"],
                         {"$gte": start, "$lt": end})
        self.assertTrue(pipeline[2]["$unwind"]["preserveNullAndEmptyArrays"])
        self.assertEqual(pipeline[-1]["$facet"]["items"][:2], [{"$skip": 10}, {"$limit": 10}])
