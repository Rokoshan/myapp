import os
import tempfile
import unittest
from contextlib import contextmanager
from datetime import date, datetime
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

from bson.decimal128 import Decimal128
from fastapi import Depends
from fastapi.testclient import TestClient
from pymongo.errors import DuplicateKeyError
from openpyxl import Workbook, load_workbook

from app.api import app, get_document_mysql_client, get_ingredient_repository, require_admin_key
from app.portal_auth import save_user
from app.repositories.ingredient_repository import IngredientRepository
from app.services import update_document_prices
from app.services import ingredient_price_excel
from app.services import ingredient_rebase

KEY = "admin-test-key-not-a-real-secret"
BEER = {
    "code": "BVAL01003", "name": "เบียร์สิงห์", "baseUnit": "ขวด",
    "units": [
        {"code": "ขวด", "name": "ขวด", "factorToBase": Decimal128("1")},
        {"code": "ลัง", "name": "ลัง", "factorToBase": Decimal128("24")},
    ],
}


class IngredientAdminAPITests(unittest.TestCase):
    def setUp(self):
        environment = patch.dict(os.environ, {"INGREDIENT_ADMIN_API_KEY": KEY, "SALES_API_KEY": "sales-key"})
        environment.start()
        self.addCleanup(environment.stop)
        self.repository = MagicMock()
        self.repository.get_ingredient.return_value = None

        def authenticated_repository(_=Depends(require_admin_key)):
            return self.repository

        app.dependency_overrides[get_ingredient_repository] = authenticated_repository
        app.dependency_overrides[get_document_mysql_client] = lambda: self.mysql
        self.addCleanup(app.dependency_overrides.clear)
        self.mysql = MagicMock()
        reprice = patch.object(update_document_prices, "reprice_material")
        self.reprice = reprice.start()
        self.addCleanup(reprice.stop)
        self.reprice.return_value = update_document_prices.PriceUpdateResult(date(2026, 12, 2), None, checked=3, updated=2)
        recost = patch("app.api.recost_after_price_change", return_value={"recipes": 0})
        self.recost = recost.start()
        self.addCleanup(recost.stop)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.headers = {"X-API-Key": KEY}
        self.new_ingredient = {
            "code": " NEW001 ", "name": "เบียร์ใหม่", "base_unit": "ขวด",
            "units": [{"code": "ลัง", "factor_to_base": "24"}],
            "category": "เบียร์(Beer)", "cost_type": "",
            "price": {"amount": "778.50", "quantity": "2", "unit_code": "ลัง", "effective_date": "2026-12-02",
                      "note": None},
        }

    def test_admin_endpoints_require_admin_key(self):
        requests = [
            ("get", "/api/v1/ingredient-options", None),
            ("get", "/api/v1/ingredients/BVAL01003", None),
            ("post", "/api/v1/ingredients", self.new_ingredient),
            ("post", "/api/v1/ingredient-prices", {}),
        ]
        for method, path, body in requests:
            for headers in ({}, {"X-API-Key": "sales-key"}):
                with self.subTest(path=path, headers=headers):
                    response = getattr(self.client, method)(path, headers=headers, json=body) \
                        if body is not None else getattr(self.client, method)(path, headers=headers)
                    self.assertEqual(response.status_code, 401)
        with patch.dict(os.environ, {"INGREDIENT_ADMIN_API_KEY": ""}):
            self.assertEqual(self.client.get("/api/v1/ingredient-options", headers=self.headers).status_code, 503)
        self.repository.create_ingredient_with_price.assert_not_called()
        response = self.client.get("/admin/ingredients", follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/login")

    def test_create_ingredient_adds_base_unit_and_derives_base_quantity(self):
        response = self.client.post("/api/v1/ingredients", headers=self.headers, json=self.new_ingredient)

        self.assertEqual(response.status_code, 201, response.text)
        ingredient, price = self.repository.create_ingredient_with_price.call_args.args
        self.assertEqual(ingredient["code"], "NEW001")
        self.assertEqual(ingredient["units"], [
            {"code": "ขวด", "name": "ขวด", "factorToBase": Decimal128("1")},
            {"code": "ลัง", "name": "ลัง", "factorToBase": Decimal128("24")},
        ])
        self.assertEqual(ingredient["category"], "เบียร์(Beer)")
        self.assertNotIn("costType", ingredient)
        self.assertEqual(price["price"]["amount"], Decimal128("778.5"))
        self.assertEqual(price["baseQuantity"], Decimal128("48"))
        self.assertEqual(price["baseUnit"], "ขวด")
        self.assertEqual(price["effectiveAt"], datetime(2026, 12, 2, tzinfo=ZoneInfo("Asia/Bangkok")))
        self.assertEqual(price["source"], {"type": "manual"})
        self.assertEqual(response.json()["price"]["baseQuantity"], "48")
        self.reprice.assert_called_once_with("NEW001", date(2026, 12, 2), mysql_client=self.mysql,
                                             ingredient_repository=self.repository)
        self.assertEqual(response.json()["reprice"]["updated"], 2)

    def test_create_ingredient_rejects_existing_code_and_invalid_units(self):
        self.repository.get_ingredient.return_value = BEER
        self.assertEqual(self.client.post("/api/v1/ingredients", headers=self.headers,
                                          json=self.new_ingredient).status_code, 409)
        self.repository.get_ingredient.return_value = None
        self.repository.create_ingredient_with_price.side_effect = DuplicateKeyError("dup")
        self.assertEqual(self.client.post("/api/v1/ingredients", headers=self.headers,
                                          json=self.new_ingredient).status_code, 409)

        invalid = {
            "price unit": {"price": {**self.new_ingredient["price"], "unit_code": "กล่อง"}},
            "base factor": {"units": [{"code": "ขวด", "factor_to_base": "2"}]},
            "duplicate unit": {"units": [{"code": "ลัง", "factor_to_base": "24"}, {"code": "ลัง", "factor_to_base": "12"}]},
            "zero factor": {"units": [{"code": "ลัง", "factor_to_base": "0"}]},
        }
        for name, change in invalid.items():
            with self.subTest(name):
                response = self.client.post("/api/v1/ingredients", headers=self.headers,
                                            json={**self.new_ingredient, **change})
                self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.repository.create_ingredient_with_price.call_count, 1)

    def test_add_price_uses_ingredient_units_and_reports_replacement(self):
        body = {"ingredient_code": "BVAL01003", "amount": "160", "unit_code": "ขวด", "effective_date": "2026-12-02"}
        self.assertEqual(self.client.post("/api/v1/ingredient-prices", headers=self.headers, json=body).status_code, 404)

        self.repository.get_ingredient.return_value = BEER
        self.assertEqual(self.client.post("/api/v1/ingredient-prices", headers=self.headers,
                                          json={**body, "unit_code": "กล่อง"}).status_code, 422)
        self.repository.upsert_source_price.assert_not_called()

        for outcome, status in (("inserted", 201), ("replaced", 200)):
            with self.subTest(outcome):
                self.repository.upsert_source_price.return_value = outcome
                response = self.client.post("/api/v1/ingredient-prices", headers=self.headers,
                                            json={**body, "unit_code": "ลัง", "note": "ใบเสนอราคา"})
                self.assertEqual(response.status_code, status, response.text)
                self.assertEqual(response.json()["outcome"], outcome)
        price = self.repository.upsert_source_price.call_args.args[0]
        self.assertEqual(str(price["price"]["amount"]), "160")
        self.assertEqual(price["baseQuantity"], Decimal128("24"))
        self.assertEqual(price["source"], {"type": "manual", "note": "ใบเสนอราคา"})
        self.reprice.assert_called_with("BVAL01003", date(2026, 12, 2), mysql_client=self.mysql,
                                        ingredient_repository=self.repository)
        self.recost.assert_called_with({"BVAL01003": date(2026, 12, 2)}, self.repository)
        self.assertEqual(response.json()["recipes"], {"recipes": 0})

    def test_price_stays_saved_when_document_reprice_fails(self):
        self.repository.get_ingredient.return_value = BEER
        self.repository.upsert_source_price.return_value = "inserted"
        self.reprice.side_effect = RuntimeError("mysql down")
        with self.assertLogs("app.api", "ERROR"):
            response = self.client.post("/api/v1/ingredient-prices", headers=self.headers, json={
                "ingredient_code": "BVAL01003", "amount": "160", "unit_code": "ลัง", "effective_date": "2026-11-24"})
        self.assertEqual(response.status_code, 201, response.text)
        self.assertIn("--code BVAL01003 --from 2026-11-24", response.json()["reprice"]["error"])

    def excel_upload(self, rows, headers=None, content=None):
        if content is None:
            workbook = Workbook()
            workbook.active.append(ingredient_price_excel.COLUMNS)
            for row in rows:
                workbook.active.append(row)
            stream = BytesIO()
            workbook.save(stream)
            workbook.close()
            content = stream.getvalue()
        return self.client.post("/api/v1/ingredients/import-prices",
                                headers=self.headers if headers is None else headers,
                                files={"file": ("prices.xlsx", content)})

    def test_excel_template_auth_and_import_last_duplicate_before_repricing(self):
        url = "/api/v1/ingredients/price-template.xlsx"
        self.assertEqual(self.client.get(url).status_code, 401)
        self.assertEqual(self.excel_upload([], headers={}).status_code, 401)
        response = self.client.get(url, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        workbook = load_workbook(BytesIO(response.content))
        self.assertEqual(tuple(c.value for c in workbook.active[1]), ingredient_price_excel.COLUMNS)
        workbook.close()
        self.repository.get_units_by_codes.return_value = {"BVAL01003": BEER}
        self.repository.upsert_source_price.return_value = "replaced"

        def reprice(*args, **kwargs):
            self.assertEqual(self.repository.upsert_source_price.call_count, 2)
            return update_document_prices.PriceUpdateResult(args[1], None, checked=1, updated=1)

        self.reprice.side_effect = reprice
        response = self.excel_upload([
            ["BVAL01003", "ชื่ออ้างอิง", 100, "ลัง", "24-11-2026"],
            ["BVAL01003", "ชื่ออ้างอิง", 160, "ลัง", datetime(2026, 11, 24)],
            ["BVAL01003", "ชื่ออ้างอิง", 180, "ลัง", "2026-12-02"],
        ])
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual((response.json()["saved"], response.json()["duplicates"]), (2, 1))
        prices = [call.args[0] for call in self.repository.upsert_source_price.call_args_list]
        self.assertEqual(str(prices[0]["price"]["amount"]), "160")
        self.assertEqual(str(prices[0]["baseQuantity"]), "24")
        self.assertEqual(prices[0]["source"], {"type": "manual"})
        self.assertEqual(self.reprice.call_count, 2)
        # One recipe recost per code from its earliest imported date.
        self.recost.assert_called_once_with({"BVAL01003": date(2026, 11, 24)}, self.repository)

    def test_excel_import_requires_admin_key_before_reading_file(self):
        rows = [["BVAL01003", "สินค้า", 100, "ลัง", "2026-11-24"]]
        self.assertEqual(self.excel_upload(rows, headers={"X-API-Key": "sales-key"}).status_code, 401)
        with patch.dict(os.environ, {"INGREDIENT_ADMIN_API_KEY": ""}):
            self.assertEqual(self.excel_upload(rows).status_code, 503)
        self.repository.get_units_by_codes.assert_not_called()
        self.repository.upsert_source_price.assert_not_called()
        self.reprice.assert_not_called()

    def test_add_unit_appends_new_unit_then_prices_zero_cost_rows(self):
        path = "/api/v1/ingredients/BVAL01003/units"
        body = {"code": "แพ็ค", "name": "แพ็ค 6", "factor_to_base": "6"}
        for headers in ({}, {"X-API-Key": "sales-key"}):
            self.assertEqual(self.client.post(path, headers=headers, json=body).status_code, 401)
        self.repository.get_ingredient.return_value = BEER
        self.repository.add_unit.return_value = True
        with patch.object(update_document_prices, "fill_unit_prices") as fill:
            fill.return_value = update_document_prices.PriceUpdateResult(None, None)
            response = self.client.post(path, headers=self.headers, json=body)
        self.assertEqual(response.status_code, 201, response.text)
        code, unit = self.repository.add_unit.call_args.args
        self.assertEqual((code, unit["code"], unit["name"], str(unit["factorToBase"])), ("BVAL01003", "แพ็ค", "แพ็ค 6", "6"))
        self.assertEqual(fill.call_args.args, ("BVAL01003", ["แพ็ค", "แพ็ค 6"]))
        self.assertIsNone(response.json()["reprice"]["start_date"])

    def test_add_unit_rejects_existing_unit_code_or_name_without_changes(self):
        self.repository.get_ingredient.return_value = BEER
        for unit in ({"code": "ลัง", "factor_to_base": "12"}, {"code": "CASE", "name": "ขวด", "factor_to_base": "1"}):
            with self.subTest(unit=unit):
                response = self.client.post("/api/v1/ingredients/BVAL01003/units", headers=self.headers, json=unit)
                self.assertEqual(response.status_code, 409, response.text)
        self.repository.add_unit.assert_not_called()
        self.repository.add_unit.return_value = False  # added concurrently
        response = self.client.post("/api/v1/ingredients/BVAL01003/units", headers=self.headers,
                                    json={"code": "แพ็ค", "factor_to_base": "6"})
        self.assertEqual(response.status_code, 409)
        self.repository.get_ingredient.return_value = None
        response = self.client.post("/api/v1/ingredients/NONE/units", headers=self.headers,
                                    json={"code": "แพ็ค", "factor_to_base": "6"})
        self.assertEqual(response.status_code, 404)

    def test_edit_unit_rebases_prices_and_reprices_documents(self):
        path = "/api/v1/ingredients/BVAL01003/units/ลัง"
        self.assertEqual(self.client.put(path, json={"factor_to_base": "12"}, headers={"X-API-Key": "sales-key"}).status_code, 401)
        self.repository.get_ingredient.return_value = BEER
        self.repository.update_unit.return_value = True
        self.repository.rebase_prices.return_value = 3
        with patch.object(update_document_prices, "price_code_rows") as price_rows:
            price_rows.return_value = update_document_prices.PriceUpdateResult(None, None)
            self.repository.count_prices_in_unit.return_value = 2  # prices in the unit: still only its rows
            response = self.client.put(path, headers=self.headers, json={"name": "ลังใหญ่", "factor_to_base": "12"})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(price_rows.call_args.args, ("BVAL01003", ["ลัง", "ลัง", "ลังใหญ่"]))
            self.assertFalse(price_rows.call_args.kwargs["zero_cost_only"])
        code, unit_code, previous, unit = self.repository.update_unit.call_args.args
        self.assertEqual((unit["name"], str(unit["factorToBase"]), previous), ("ลังใหญ่", "12", BEER["units"][1]))
        self.assertEqual(response.json()["rebased_prices"], 3)
        for body in ({"name": "ขวด", "factor_to_base": "12"},):  # name of another unit
            self.assertEqual(self.client.put(path, headers=self.headers, json=body).status_code, 409)
        base = self.client.put("/api/v1/ingredients/BVAL01003/units/ขวด", headers=self.headers, json={"factor_to_base": "2"})
        self.assertEqual(base.status_code, 422)
        self.assertEqual(self.repository.update_unit.call_count, 1)

    def test_delete_unit_blocks_base_or_priced_units_and_resets_document_costs(self):
        self.repository.get_ingredient.return_value = BEER
        self.repository.count_prices_in_unit.return_value = 1
        self.assertEqual(self.client.delete("/api/v1/ingredients/BVAL01003/units/ขวด", headers=self.headers).status_code, 422)
        self.assertEqual(self.client.delete("/api/v1/ingredients/BVAL01003/units/ลัง", headers=self.headers).status_code, 409)
        self.repository.remove_unit.assert_not_called()
        self.repository.count_prices_in_unit.return_value = 0
        self.repository.remove_unit.return_value = True
        with patch.object(update_document_prices, "reset_unit_costs", return_value=4) as reset:
            response = self.client.delete("/api/v1/ingredients/BVAL01003/units/ลัง", headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["reset"], {"rows": 4})
        self.assertEqual(reset.call_args.args, ("BVAL01003", ["ลัง", "ลัง"]))

    def base_unit_setup(self):
        chicken = {"code": "FFRM02020", "name": "chicken", "baseUnit": "pc",
                   "units": [{"code": "pc", "name": "pc", "factorToBase": Decimal128("1")}]}
        self.repository.get_ingredient.return_value = chicken
        self.repository.list_prices.return_value = [{
            "_id": "p1", "effectiveAt": datetime(2026, 12, 7, 17), "source": {"type": "pos_direct_receipt"},
            "price": {"amount": Decimal128("109"), "quantity": Decimal128("1"), "unitCode": "pc"},
            "baseQuantity": Decimal128("1"), "baseUnit": "pc"}]
        self.repository.replace_base_unit.return_value = True
        self.repository.set_price_base.return_value = 1
        recipes = MagicMock()
        recipes.versions_using_material.side_effect = lambda code, **_: [{
            "id": 10, "recipe_code": "CK01011", "recipe_name": "grilled", "version_no": 1, "status": "DRAFT",
            "formula_json": {"ingredients": [
                {"lineNo": 1, "materialCode": "FFRM02020", "quantity": "10", "unitCode": "pc",
                 "baseUnit": "pc", "factorToBase": "1"},
                {"lineNo": 2, "materialCode": "OTHER", "quantity": "1", "unitCode": "g",
                 "baseUnit": "g", "factorToBase": "1"}]}}]

        @contextmanager
        def recipe_repository():
            yield recipes

        patcher = patch.object(ingredient_rebase, "recipe_repository", recipe_repository)
        patcher.start()
        self.addCleanup(patcher.stop)
        cursor = self.mysql.get_cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [{"unit": "kg", "rows_count": 8, "zero_cost": 0,
                                         "first_date": date(2026, 12, 3), "last_date": date(2026, 12, 22)}]
        return recipes

    def test_change_base_unit_requires_admin_even_without_dependency_auth(self):
        app.dependency_overrides[get_ingredient_repository] = lambda: self.repository
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        environment = patch.dict(os.environ, {"PORTAL_AUTH_DB": str(Path(folder.name) / "auth.sqlite3"),
                                              "PORTAL_COOKIE_SECURE": "false"})
        environment.start()
        self.addCleanup(environment.stop)
        save_user("staff", "test-password-only-123", False, ["material_cost.view"])
        body = {"current_base_unit": "pc", "base_unit": "g", "units": [{"code": "pc", "factor_to_base": "850"}]}
        paths = ["/api/v1/ingredients/FFRM02020/base-unit/preview", "/api/v1/ingredients/FFRM02020/base-unit"]
        with patch.object(ingredient_rebase, "preview") as preview, patch.object(ingredient_rebase, "apply") as apply:
            for path in paths:
                for headers in ({}, {"X-API-Key": "sales-key"}):
                    with self.subTest(path=path, headers=headers):
                        self.assertEqual(self.client.post(path, headers=headers, json=body).status_code, 401)
            login = self.client.post("/api/v1/auth/login", headers={"X-Portal-Request": "1"},
                                     json={"username": "staff", "password": "test-password-only-123"})
            self.assertEqual(login.status_code, 200, login.text)
            csrf = {"X-CSRF-Token": login.json()["csrf_token"]}
            for path in paths:
                with self.subTest(path=path, user="staff"):
                    self.assertEqual(self.client.post(path, headers=csrf, json=body).status_code, 403)
            preview.assert_not_called()
            apply.assert_not_called()

    def test_change_base_unit_requires_every_old_unit_and_previews_without_writes(self):
        self.base_unit_setup()
        path = "/api/v1/ingredients/FFRM02020/base-unit"
        body = {"current_base_unit": "pc", "base_unit": "g", "units": [{"code": "kg", "factor_to_base": "1000"}]}
        response = self.client.post(path + "/preview", headers=self.headers, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("pc", response.json()["errors"][0])
        self.assertEqual(self.client.post(path, headers=self.headers, json=body).status_code, 422)
        same = {**body, "base_unit": "pc", "units": [{"code": "pc", "factor_to_base": "1"}]}
        self.assertEqual(self.client.post(path, headers=self.headers, json=same).status_code, 422)
        stale = {**body, "current_base_unit": "box"}
        r = self.client.post(path, headers=self.headers, json=stale); self.assertEqual(r.status_code, 409, r.text)
        body["units"].append({"code": "pc", "factor_to_base": "850"})
        preview = self.client.post(path + "/preview", headers=self.headers, json=body).json()
        self.assertEqual(preview["errors"], [])
        self.assertEqual(preview["prices"][0]["effective_date"], "2026-12-08")
        self.assertEqual(preview["prices"][0]["new_base"], "850 g")
        self.assertEqual(preview["recipe_versions"][0]["lines"][0]["new"], "850 g")
        self.assertEqual(preview["documents"][0]["known_before"], False)
        self.assertEqual(preview["documents"][0]["known_after"], True)
        self.repository.replace_base_unit.assert_not_called()
        self.repository.set_price_base.assert_not_called()

    def test_change_base_unit_rebases_prices_recipe_snapshots_and_fills_zero_cost_rows(self):
        recipes = self.base_unit_setup()
        body = {"current_base_unit": "pc", "base_unit": "g", "units": [
            {"code": "pc", "factor_to_base": "850"}, {"code": "kg", "factor_to_base": "1000"}]}
        with patch.object(update_document_prices, "price_code_rows") as price_rows:
            price_rows.return_value = update_document_prices.PriceUpdateResult(None, None)
            response = self.client.post("/api/v1/ingredients/FFRM02020/base-unit", headers=self.headers, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        _, previous, base, units = self.repository.replace_base_unit.call_args.args
        self.assertEqual((previous["baseUnit"], base), ("pc", "g"))
        self.assertEqual([(u["code"], str(u["factorToBase"])) for u in units],
                         [("g", "1"), ("pc", "850"), ("kg", "1000")])
        self.assertEqual(self.repository.set_price_base.call_args.args, ("p1", Decimal128("850").to_decimal(), "g", "pc"))
        version_id, formula = recipes.replace_unit_snapshot.call_args.args
        self.assertEqual(version_id, 10)
        self.assertEqual((formula["ingredients"][0]["baseUnit"], formula["ingredients"][0]["factorToBase"]), ("g", "850"))
        self.assertEqual(formula["ingredients"][1]["factorToBase"], "1")
        self.assertEqual(price_rows.call_args.args, ("FFRM02020", None))
        self.assertTrue(price_rows.call_args.kwargs["zero_cost_only"])
        self.recost.assert_called_once()
        self.assertEqual(self.recost.call_args.args[0], {"FFRM02020": None})

    def test_excel_bad_rows_reject_whole_file_without_writes(self):
        self.repository.get_units_by_codes.return_value = {"BVAL01003": BEER}
        response = self.excel_upload([
            ["BVAL01003", "สินค้า", 100, "ลัง", "2026-11-24"],
            ["UNKNOWN", "สินค้า", 100, "ลัง", "2026-11-24"],
            ["BVAL01003", "สินค้า", 100, "แพ็ค", "2026-11-24"],
            ["BVAL01003", "สินค้า", "=10+20", "ลัง", "2026-11-24"],
            ["BVAL01003", "สินค้า", -5, "ลัง", "bad date"],
            ["BVAL01003", "สินค้า", -5, "ลัง", "2026-11-24"],
        ])
        self.assertEqual(response.status_code, 422, response.text)
        for row in (3, 4, 5, 6, 7):
            self.assertIn(f"แถว {row}", response.json()["detail"])
        self.repository.upsert_source_price.assert_not_called()
        self.reprice.assert_not_called()
        for content in (b"not an excel", ingredient_price_excel.template_bytes(),
                        b"x" * (ingredient_price_excel.MAX_FILE_BYTES + 1)):
            self.assertEqual(self.excel_upload([], content=content).status_code, 422)

    def test_excel_partial_database_failure_reports_saved_prices(self):
        self.repository.get_units_by_codes.return_value = {"BVAL01003": BEER}
        self.repository.upsert_source_price.side_effect = ["inserted", DuplicateKeyError("race")]
        with self.assertLogs("app.api", "ERROR"):
            response = self.excel_upload([
                ["BVAL01003", "สินค้า", 100, "ลัง", "2026-11-24"],
                ["BVAL01003", "สินค้า", 120, "ลัง", "2026-11-25"],
            ])
        self.assertEqual(response.status_code, 503, response.text)
        self.assertEqual(response.json()["saved"], 1)
        self.assertEqual(len(response.json()["results"]), 1)
        self.reprice.assert_called_once()


class IngredientRepositoryWriteTests(unittest.TestCase):
    def test_ingredient_is_removed_when_price_insert_fails(self):
        db = MagicMock()
        db.__getitem__.side_effect = lambda name: {"ingredients": ingredients, "ingredient_prices": prices}[name]
        ingredients, prices = MagicMock(), MagicMock()
        prices.insert_one.side_effect = RuntimeError("validation failed")

        @contextmanager
        def get_database():
            yield db

        repository = IngredientRepository(MagicMock(get_database=get_database))
        with self.assertRaisesRegex(RuntimeError, "validation failed"):
            repository.create_ingredient_with_price({"code": "NEW001"}, {"ingredientCode": "NEW001"})
        ingredients.delete_one.assert_called_once_with({"_id": ingredients.insert_one.return_value.inserted_id})
