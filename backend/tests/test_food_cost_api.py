import os
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.api import app
from app.portal_auth import save_user
from app.repositories.food_cost_repository import FoodCostRepository


def recipe(code, name, unit_cost, **extra):
    return {"recipe_id": 1, "recipe_code": code, "recipe_name": name, "branch_key": None,
            "output_material_code": None, "version_id": 5, "version_no": 2, "effective_from": date(2026, 11, 1),
            "draft_version_id": None, "updated_at": date(2026, 11, 2), "cost_date": date(2026, 11, 1),
            "total_cost": None if unit_cost is None else Decimal(unit_cost) * 10,
            "unit_cost": None if unit_cost is None else Decimal(unit_cost), "output_quantity": Decimal(10),
            "output_unit_code": "PLATE", **extra}


class FoodCostApiTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        environment = patch.dict(os.environ, {"PORTAL_AUTH_DB": str(Path(folder.name) / "auth.sqlite3"),
                                              "PORTAL_COOKIE_SECURE": "false"})
        environment.start()
        self.addCleanup(environment.stop)
        self.password = "test-password-only-123"
        save_user("both", self.password, False,
                  ["food_cost.view", "withdrawals.central_kitchen", "withdrawals.branch"])
        save_user("ck", self.password, False, ["food_cost.view", "scope.central_kitchen"])
        save_user("nofood", self.password, False, ["recipes.view"])
        self.repo = MagicMock()
        self.repo.sales_shops.return_value = [
            {"branch_key": "7", "short_name": "T21", "branch": "Terminal 21", "branch_thai": None}]
        self.repo.list_sets.return_value = []
        self.repo.list_exclusions.return_value = []
        self.repo.list_not_sets.return_value = []
        self.repo.set_component_rows.return_value = []
        self.ingredients = MagicMock()
        for target, value in (("open_connection", MagicMock()), ("FoodCostRepository", lambda _: self.repo),
                              ("OrderTemplateRepository", lambda _: MagicMock()),
                              ("_ingredients", lambda: self.ingredients),
                              ("thai_today", lambda: date(2026, 12, 5))):
            patcher = patch(f"app.food_cost_api.{target}", value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for target, value in (("open_connection", MagicMock()), ("FoodCostRepository", lambda _: self.repo),
                              ("thai_today", lambda: date(2026, 12, 5))):
            patcher = patch(f"app.set_menu_api.{target}", value)
            patcher.start()
            self.addCleanup(patcher.stop)
        save_user("editor", self.password, False,
                  ["food_cost.view", "recipes.edit", "scope.branch", "withdrawals.branch"])
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def login(self, username):
        response = self.client.post("/api/v1/auth/login", json={"username": username, "password": self.password},
                                    headers={"X-Portal-Request": "1"})
        self.assertEqual(response.status_code, 200, response.text)
        return {"X-Portal-Request": "1", "X-CSRF-Token": response.json()["csrf_token"]}

    def test_permission_and_scope_required(self):
        self.login("nofood")
        self.assertEqual(self.client.get("/api/v1/food-cost/central-kitchen").status_code, 403)
        self.assertEqual(self.client.get("/api/v1/food-cost/withdrawals?scope=BRANCH").status_code, 403)
        self.client.cookies.clear()
        self.login("ck")
        self.assertEqual(self.client.get("/api/v1/food-cost/branch").status_code, 403)
        self.assertEqual(self.client.get("/api/v1/food-cost/withdrawals?scope=BRANCH").status_code, 403)
        self.assertEqual(self.client.get(
            "/api/v1/food-cost/withdrawals.pdf?scope=BRANCH&dimension=source").status_code, 403)
        self.repo.recipe_costs.return_value = []
        self.repo.document_units.return_value = []
        self.assertEqual(self.client.get("/api/v1/food-cost/central-kitchen").status_code, 200)

    def test_withdrawal_permissions_are_per_scope_and_independent_of_food_cost(self):
        save_user("branchwd", self.password, False, ["withdrawals.branch", "scope.central_kitchen"])
        self.repo.monthly_withdrawals.return_value = []
        self.repo.monthly_net_sales_by_branch.return_value = []
        self.login("branchwd")
        self.assertEqual(self.client.get("/api/v1/food-cost/withdrawals?scope=BRANCH").status_code, 200)
        self.assertEqual(self.client.get("/api/v1/food-cost/withdrawals?scope=CENTRAL_KITCHEN").status_code, 403)
        self.assertEqual(self.client.get(
            "/api/v1/food-cost/withdrawals.pdf?scope=CENTRAL_KITCHEN&dimension=source").status_code, 403)
        self.assertEqual(self.client.get("/api/v1/food-cost/branch").status_code, 403)
        self.client.cookies.clear()
        self.login("ck")
        self.assertEqual(self.client.get("/api/v1/food-cost/withdrawals?scope=CENTRAL_KITCHEN").status_code, 403)

    def test_withdrawal_report_groups_by_orderfrom_and_cost_type_and_compares_net_sales(self):
        self.repo.monthly_withdrawals.return_value = [
            {"scope": "CENTRAL_KITCHEN", "branch": "Central Kitchen", "material_code": "CK1",
             "material_name": "ซอส", "material_unit": "กก.", "orderfrom": "ck", "quantity": Decimal("2"),
             "withdrawal_amount": Decimal("30"), "line_count": 1},
            {"scope": "BRANCH", "branch": "Terminal 21", "material_code": "BR1",
             "material_name": "ชา", "material_unit": "ถุง", "orderfrom": "supplier", "quantity": Decimal("4"),
             "withdrawal_amount": Decimal("80"), "line_count": 2},
        ]
        self.repo.monthly_net_sales_by_branch.return_value = [
            {"branch_key": "7", "net_sales": Decimal("1000")}]
        self.ingredients.find_cost_types.return_value = {"CK1": "Food", "BR1": "Beverage"}
        headers = self.login("both")

        central = self.client.get(
            "/api/v1/food-cost/withdrawals?scope=CENTRAL_KITCHEN&year=2026&month=11", headers=headers)
        self.assertEqual(central.status_code, 200, central.text)
        central_body = central.json()
        self.assertEqual((central_body["withdrawal_amount"], central_body["sales_net"],
                          central_body["withdrawal_percent"]), ("30", "1000", "3"))
        self.assertEqual(central_body["groups"][0]["orderfrom"], "ck")
        self.assertEqual(central_body["groups"][0]["cost_types"][0]["cost_type"], "Food")
        self.repo.monthly_net_sales_by_branch.assert_called_with(date(2026, 11, 1), date(2026, 12, 1), ["7"])

        branch = self.client.get(
            "/api/v1/food-cost/withdrawals?scope=BRANCH&year=2026&month=11&shop=7", headers=headers)
        self.assertEqual(branch.status_code, 200, branch.text)
        branch_body = branch.json()
        self.assertEqual((branch_body["withdrawal_amount"], branch_body["sales_net"],
                          branch_body["withdrawal_percent"]), ("80", "1000", "8"))
        self.assertEqual(branch_body["groups"][0]["cost_types"][0]["cost_type"], "Beverage")
        self.assertEqual(branch_body["branches"][0]["branch_key"], "7")
        self.assertEqual(branch_body["branch_total"]["withdrawal_amount"], "80")
        self.ingredients.find_cost_types.assert_called_with(["BR1", "CK1"])

    def test_withdrawal_shares_use_report_and_source_totals_separately(self):
        self.repo.monthly_withdrawals.return_value = [
            {"scope": "CENTRAL_KITCHEN", "material_code": code, "material_unit": "kg",
             "orderfrom": source, "withdrawal_amount": Decimal(amount), "quantity": Decimal(1), "line_count": 1}
            for code, source, amount in [("A", "ck", 30), ("B", "ck", 10), ("C", None, 60)]]
        self.repo.monthly_net_sales_by_branch.return_value = [{"branch_key": "7", "net_sales": Decimal(200)}]
        self.ingredients.find_cost_types.return_value = {"A": "Food", "B": "Beverage", "C": "Food"}
        self.login("both")
        url = "/api/v1/food-cost/withdrawals?scope=CENTRAL_KITCHEN"
        body = self.client.get(url).json()
        ck, unknown = body["groups"]
        food = next(group for group in ck["cost_types"] if group["cost_type"] == "Food")
        self.assertEqual((ck["share_of_total"], unknown["share_of_total"]), ("40", "60"))
        self.assertEqual((food["share_of_total"], food["share_of_source"], food["share_of_sales"]),
                         ("30", "75", "15"))
        self.assertEqual((ck["share_of_sales"], unknown["share_of_sales"]), ("20", "30"))
        self.assertEqual(body["cost_type_totals"][1],
                         {"cost_type": "Food", "withdrawal_amount": "90", "share_of_total": "90",
                          "share_of_sales": "45"})
        self.repo.monthly_withdrawals.return_value[2]["withdrawal_amount"] = Decimal(-40)
        body = self.client.get(url).json()
        self.assertIsNone(body["groups"][0]["share_of_total"])
        self.assertIsNone(body["cost_type_totals"][1]["share_of_total"])

    def test_withdrawal_report_requires_year_and_month_together(self):
        self.login("both")
        self.assertEqual(
            self.client.get("/api/v1/food-cost/withdrawals?scope=BRANCH&year=2026").status_code, 422)

    def test_branch_date_range_includes_end_date_for_withdrawals_and_sales(self):
        self.login("both")
        body = self.client.get(
            "/api/v1/food-cost/withdrawals?scope=BRANCH&start_date=2026-11-28&end_date=2026-12-10&shop=7")
        self.assertEqual(body.status_code, 200, body.text)
        self.assertEqual((body.json()["start_date"], body.json()["end_date"], body.json()["shop"]),
                         ("2026-11-28", "2026-12-10", "7"))
        self.repo.monthly_withdrawals.assert_called_once_with(date(2026, 11, 28), date(2026, 12, 11), "BRANCH")
        self.repo.monthly_net_sales_by_branch.assert_called_once_with(date(2026, 11, 28), date(2026, 12, 11), ["7"])

    def test_branch_withdrawals_include_opening_and_food_cost_per_branch_and_total(self):
        self.repo.sales_shops.return_value = [
            {"branch_key": "7", "short_name": "T21", "branch": "Terminal 21", "branch_thai": None},
            {"branch_key": "8", "short_name": "SQ", "branch": "Siam Square", "branch_thai": None}]
        self.repo.monthly_withdrawals.return_value = []
        self.repo.monthly_net_sales_by_branch.return_value = [
            {"branch_key": "7", "net_sales": Decimal(1000)}, {"branch_key": "8", "net_sales": Decimal(0)}]
        self.repo.branch_carry_forward.return_value = [
            {"branch": "Terminal 21", "amount": Decimal("150.5")}, {"branch": "SQ", "amount": Decimal("49.5")}]
        self.repo.snapshot_months.return_value = [{"year": 2026, "month": 11}]
        self.repo.snapshot_products.return_value = [
            {"product_code": "FO1", "group_name": "Food", "department_name": "Noodle", "price_eat_in": 100}]
        self.repo.recipe_costs.return_value = [recipe("FO1", "ผัดไทย", "30"), recipe("FO2", "ข้าว", "50")]
        self.repo.snapshot_products.return_value.append(
            {"product_code": "FO2", "group_name": "Food", "department_name": "Rice", "price_eat_in": 100})
        self.repo.monthly_sales_by_branch.return_value = [
            {"branch_key": "7", "product_code": "FO1", "product_name": "ผัดไทย", "quantity": Decimal(1),
             "amount": Decimal(100)},
            {"branch_key": "8", "product_code": "FO2", "product_name": "ข้าว", "quantity": Decimal(1),
             "amount": Decimal(100)}]
        self.login("both")
        url = "/api/v1/food-cost/withdrawals?scope=BRANCH&start_date=2026-11-15&end_date=2026-12-10"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.repo.branch_carry_forward.assert_called_once_with(date(2026, 11, 1))
        self.repo.monthly_sales_by_branch.assert_called_once_with(date(2026, 11, 15), date(2026, 12, 11))
        self.assertEqual(body["opening_date"], "2026-11-01")
        # Food Cost here uses menu prices without 7% VAT, so it is 1.07x the Food Cost page's value.
        self.assertEqual([(b["branch_key"], b["opening_amount"], b["opening_percent"], b["average_food_cost_percent"])
                          for b in body["branches"]], [("8", "49.5", None, "53.5"), ("7", "150.5", "15.05", "32.1")])
        self.assertEqual((body["branch_total"]["opening_amount"], body["branch_total"]["opening_percent"],
                          body["branch_total"]["average_food_cost_percent"]), ("200", "20", "42.8"))
        self.assertEqual((body["opening_amount"], body["opening_percent"], body["average_food_cost_percent"]),
                         ("200", "20", "42.8"))
        body = self.client.get(url + "&shop=7").json()
        self.assertEqual((body["opening_amount"], body["opening_percent"], body["average_food_cost_percent"]),
                         ("150.5", "15.05", "32.1"))
        self.assertEqual((body["combined_percent"], body["food_cost_diff_percent"]), ("15.05", "-17.05"))
        branch_8 = body["branches"][0]
        self.assertEqual((branch_8["combined_percent"], branch_8["food_cost_diff_percent"]), (None, None))
        self.assertEqual((body["branch_total"]["combined_percent"], body["branch_total"]["food_cost_diff_percent"]),
                         ("20", "-22.8"))

    def test_withdrawal_report_rejects_invalid_date_ranges(self):
        self.login("both")
        path = "/api/v1/food-cost/withdrawals"
        for params in (
            "scope=BRANCH&start_date=2026-12-01",
            "scope=BRANCH&start_date=2026-12-10&end_date=2026-12-01",
            "scope=BRANCH&start_date=2026-12-01&end_date=2026-12-10&year=2026&month=12",
            "scope=CENTRAL_KITCHEN&start_date=2026-12-01&end_date=2026-12-10",
        ):
            with self.subTest(params=params):
                self.assertEqual(self.client.get(f"{path}?{params}").status_code, 422)
        self.repo.monthly_withdrawals.assert_not_called()

    def test_branch_pdf_groups_same_day_totals_by_requested_dimension(self):
        self.repo.sales_shops.return_value.append(
            {"branch_key": "8", "short_name": "SI", "branch": "Silom", "branch_thai": "สีลม"})
        self.repo.monthly_withdrawals.return_value = [
            {"scope": "BRANCH", "branch": branch, "material_code": code, "material_unit": "kg",
             "orderfrom": source, "withdrawal_amount": Decimal(amount), "quantity": Decimal(1), "line_count": 1}
            for branch, code, source, amount in [
                ("Terminal 21", "A", "market", 20), ("Terminal 21", "B", None, 10), ("Silom", "A", "ck", 30)]]
        self.repo.monthly_net_sales_by_branch.return_value = [
            {"branch_key": "7", "net_sales": Decimal(100)}, {"branch_key": "8", "net_sales": Decimal(200)}]
        self.ingredients.find_cost_types.return_value = {"A": "Food"}
        self.login("editor")
        for dimension, labels in (("source", ["ck", "market", "ไม่ระบุแหล่งสั่ง"]),
                                  ("cost_type", ["Food", "ไม่ระบุ CostType"])):
            with self.subTest(dimension=dimension), \
                    patch("app.food_cost_api.render_report_pdf", return_value=b"%PDF") as render:
                response = self.client.get("/api/v1/food-cost/withdrawals.pdf", params={
                    "scope": "BRANCH", "dimension": dimension,
                    "start_date": "2026-12-10", "end_date": "2026-12-10",
                })
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.headers["content-type"], "application/pdf")
                self.assertEqual(response.headers["content-disposition"],
                                 f'attachment; filename="withdrawals-branch-2026-12-10-2026-12-10-{dimension}.pdf"')
                self.assertEqual(response.content, b"%PDF")
                _, summary, sections = render.call_args.args
                self.assertIn("10/12/2569 - 10/12/2569", summary)
                self.assertIn("มูลค่าเบิก 60.00 บาท", summary)
                self.assertEqual([row[0] for row in sections[0][2]], labels)
                self.assertEqual(sections[0][2][0][1], "30.00" if dimension == "source" else "50.00")
                self.assertEqual(sections[1][2], [
                    ("สีลม", "30.00", "200.00", "15.00%"), ("Terminal 21", "30.00", "100.00", "30.00%")])
                self.assertEqual(sections[2][2][0], (
                    "ck" if dimension == "source" else "Food", "30.00", "100.00%", "15.00%"))
                self.assertEqual(sections[3][2][0], (
                    "market" if dimension == "source" else "Food", "20.00", "66.67%", "20.00%"))
        self.repo.monthly_withdrawals.assert_called_with(date(2026, 12, 10), date(2026, 12, 11), "BRANCH")
        self.ingredients.find_cost_types.assert_called_once_with(["A", "B"])

    def test_withdrawals_combine_same_material_across_branches_with_daily_details(self):
        self.repo.sales_shops.return_value.append(
            {"branch_key": "8", "short_name": "SI", "branch": "Silom", "branch_thai": None})
        self.repo.monthly_withdrawals.return_value = [
            {"scope": "BRANCH", "branch": branch, "document_date": day, "destination": None,
             "material_code": "M1", "material_name": "Tea", "material_unit": "kg",
             "orderfrom": "market", "quantity": Decimal(qty), "withdrawal_amount": Decimal(amount), "line_count": 1}
            for branch, day, qty, amount in [
                ("Terminal 21", date(2026, 12, 1), "2", "20"),
                ("Silom", date(2026, 12, 2), "3", "30")]]
        self.repo.monthly_net_sales_by_branch.return_value = [
            {"branch_key": "7", "net_sales": Decimal("100")}, {"branch_key": "8", "net_sales": Decimal("200")}]
        self.ingredients.find_cost_types.return_value = {"M1": "Food"}
        self.login("both")
        body = self.client.get("/api/v1/food-cost/withdrawals?scope=BRANCH&year=2026&month=12").json()
        items = body["groups"][0]["cost_types"][0]["items"]
        self.assertEqual((len(items), body["item_count"], items[0]["quantity"], items[0]["withdrawal_amount"]),
                         (1, 1, "5", "50"))
        self.assertEqual(items[0]["details"], [
            {"date": "2026-12-01", "branch": "Terminal 21", "destination": None, "quantity": "2"},
            {"date": "2026-12-02", "branch": "Silom", "destination": None, "quantity": "3"}])
        selected = self.client.get("/api/v1/food-cost/withdrawals?scope=BRANCH&year=2026&month=12&shop=7").json()
        self.assertEqual(selected["groups"][0]["cost_types"][0]["items"][0]["quantity"], "2")

    def test_withdrawals_preserve_central_kitchen_transfer_destination(self):
        self.repo.monthly_withdrawals.return_value = [
            {"scope": "CENTRAL_KITCHEN", "branch": "Central Kitchen", "document_date": date(2026, 12, 1),
             "destination": "Silom", "material_code": "M1", "material_name": "Sauce", "material_unit": "kg",
             "orderfrom": "ck", "quantity": Decimal("2"), "withdrawal_amount": Decimal("20"), "line_count": 1}]
        self.repo.monthly_net_sales_by_branch.return_value = []
        self.ingredients.find_cost_types.return_value = {}
        self.login("both")
        body = self.client.get("/api/v1/food-cost/withdrawals?scope=CENTRAL_KITCHEN").json()
        self.assertEqual(body["groups"][0]["cost_types"][0]["items"][0]["details"][0]["destination"], "Silom")
        self.assertIsNone(body["withdrawal_percent"])

    def test_central_kitchen_withdrawals_exclude_direct_receipts(self):
        repo = FoodCostRepository.__new__(FoodCostRepository)
        repo._all = MagicMock(return_value=[])
        repo.monthly_withdrawals(date(2026, 12, 1), date(2027, 1, 1), "CENTRAL_KITCHEN")
        sql = repo._all.call_args.args[0]
        self.assertNotIn("ใบรับสินค้าตรง", sql)
        self.assertIn("เอกสารโอนย้ายสินค้า", sql)

    def test_central_kitchen_cost_per_document_unit(self):
        self.repo.recipe_costs.return_value = [
            recipe("CK1", "ซอส", "40", output_material_code="M1", output_unit_code="KG")]
        self.repo.document_units.return_value = [
            {"material_code": "M1", "material_unit": "ถุง", "rows_count": 3, "last_date": date(2026, 11, 30)},
            {"material_code": "M1", "material_unit": "ลัง", "rows_count": 1, "last_date": date(2026, 11, 1)}]
        self.ingredients.find_ingredients.return_value = {"M1": {"baseUnit": "G", "units": [
            {"code": "KG", "name": "กิโลกรัม", "factorToBase": 1000},
            {"code": "BAG", "name": "ถุง", "factorToBase": 500}]}}
        self.login("both")
        item = self.client.get("/api/v1/food-cost/central-kitchen").json()["items"][0]
        self.assertEqual(item["unit_cost"], "40")
        self.assertEqual(item["total_cost"], "400")
        self.assertEqual(item["document_units"][0], {"unit": "ถุง", "unit_code": "BAG", "unit_cost": "20",
                                                     "rows": 3, "last_date": "2026-11-30"})
        self.assertIsNone(item["document_units"][1]["unit_cost"])

    def test_branch_groups_menus_and_lists_sold_menus_without_recipe(self):
        self.repo.snapshot_months.return_value = [{"year": 2026, "month": 11}]
        self.repo.snapshot_products.return_value = [
            {"product_code": "FO1", "product_name": "ผัดไทย", "group_name": "Food", "department_name": "Noodle",
             "price_eat_in": 120.0},
            {"product_code": "FO2", "product_name": "ข้าวผัด", "group_name": "Food", "department_name": "Rice",
             "price_eat_in": 100},
            {"product_code": "BV1", "product_name": "ชา", "group_name": "Beverage", "department_name": "Tea",
             "price_eat_in": 0}]
        self.repo.recipe_costs.return_value = [recipe("FO1", "ผัดไทย", "30"), recipe("BV1", "ชา", "5"),
                                               recipe("OLD", "เมนูเก่า", None)]
        self.repo.monthly_sales.return_value = [
            {"product_code": "FO1", "product_name": "ผัดไทย", "quantity": Decimal(3), "amount": Decimal(360)},
            {"product_code": "FO2", "product_name": "ข้าวผัด", "quantity": Decimal(2), "amount": Decimal(200)},
            {"product_code": "ZZ9", "product_name": "เมนูพิเศษ", "quantity": Decimal(1), "amount": Decimal(50)}]
        self.login("both")
        response = self.client.get("/api/v1/food-cost/branch?year=2026&month=12")
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["snapshot"], {"year": 2026, "month": 11})
        self.repo.snapshot_products.assert_called_once_with(2026, 11)
        self.repo.monthly_sales.assert_called_once_with(date(2026, 12, 1), date(2027, 1, 1), None)
        self.assertEqual([group["group_name"] for group in body["groups"]],
                         ["Beverage", "Food", "ไม่อยู่ในรายการสินค้า"])
        menu = body["groups"][1]["departments"][0]["items"][0]
        self.assertEqual((menu["product_code"], menu["unit_cost"], menu["price_eat_in"], menu["food_cost_percent"],
                          menu["sold_quantity"]), ("FO1", "30", "120", "25", "3"))
        self.assertIsNone(body["groups"][0]["departments"][0]["items"][0]["food_cost_percent"])
        self.assertEqual(body["without_recipe_count"], 2)
        self.assertEqual([(g["group_name"], g["departments"][0]["items"][0]["product_code"])
                          for g in body["without_recipe"]], [("Food", "FO2"), ("ไม่อยู่ในรายการสินค้า", "ZZ9")])

    def test_branch_month_requires_both_year_and_month(self):
        self.login("both")
        self.assertEqual(self.client.get("/api/v1/food-cost/branch?year=2026").status_code, 422)

    def test_exclusions_filter_report_totals_and_unreciped_rows_but_keep_free_items_by_default(self):
        self.repo.snapshot_months.return_value = [{"year": 2026, "month": 11}]
        self.repo.snapshot_products.return_value = [
            {"product_code": code, "group_name": "Food", "department_name": "Other", "price_eat_in": price}
            for code, price in [("MEAL", 100), ("FREE", 0), ("CUP", 0), ("ICE", 0)]]
        self.repo.recipe_costs.return_value = [recipe("MEAL", "Meal", "30"), recipe("FREE", "Free", "5")]
        sales = [{"product_code": code, "product_name": code, "quantity": Decimal(2), "amount": Decimal(amount)}
                 for code, amount in [("MEAL", 200), ("FREE", 0), ("CUP", 0), ("ICE", 0)]]
        self.repo.monthly_sales.return_value = sales
        self.login("both")
        body = self.client.get("/api/v1/food-cost/branch").json()
        self.assertEqual((body["recipe_count"], body["without_recipe_count"], body["sold_cost"]), (2, 2, "70"))
        self.repo.list_exclusions.return_value = [{"product_code": code} for code in ["meal", "CUP"]]
        for query in ["?year=2026&month=11", "?year=2026&month=12&shop=7"]:
            with self.subTest(query=query):
                response = self.client.get("/api/v1/food-cost/branch" + query)
                self.assertEqual(response.status_code, 200, response.text)
                body = response.json()
                self.assertEqual((body["recipe_count"], body["without_recipe_count"]), (1, 1))
                self.assertEqual((body["sold_cost"], body["sold_amount"], body["average_food_cost_percent"]),
                                 ("10", "0", None))
                self.assertEqual(body["groups"][0]["departments"][0]["items"][0]["product_code"], "FREE")
                self.assertEqual(body["without_recipe"][0]["departments"][0]["items"][0]["product_code"], "ICE")
        self.assertEqual(len(sales), 4)
        self.assertEqual(sales[0]["amount"], Decimal(200))
        self.repo.list_exclusions.return_value = []
        body = self.client.get("/api/v1/food-cost/branch").json()
        self.assertEqual((body["recipe_count"], body["without_recipe_count"], body["sold_cost"]), (2, 2, "70"))

    def test_exclusion_management_is_admin_only(self):
        save_user("admin", self.password, True, [])
        body = {"items": [{"product_code": "CUP"}]}
        for username in ("both", "editor"):
            headers = self.login(username)
            self.assertEqual(self.client.get("/api/v1/food-cost/exclusions").status_code, 403)
            self.assertEqual(self.client.get("/api/v1/food-cost/exclusions/lookup?code=CUP").status_code, 403)
            self.assertEqual(self.client.post("/api/v1/food-cost/exclusions", json=body,
                                              headers=headers).status_code, 403)
            self.assertEqual(self.client.delete("/api/v1/food-cost/exclusions/CUP",
                                                headers=headers).status_code, 403)
            self.client.cookies.clear()
        headers = self.login("admin")
        self.assertEqual(self.client.get("/api/v1/food-cost/exclusions").json(), {"items": []})
        self.repo.list_exclusions.return_value = [{"product_code": "CUP", "product_name": "Cup"}]
        self.assertEqual(self.client.get("/api/v1/food-cost/exclusions").json()["items"][0]["product_code"], "CUP")
        self.repo.delete_exclusion.return_value = True
        self.assertEqual(self.client.delete("/api/v1/food-cost/exclusions/CUP", headers=headers).status_code, 204)
        self.repo.delete_exclusion.assert_called_once_with("CUP")
        self.repo.delete_exclusion.return_value = False
        self.assertEqual(self.client.delete("/api/v1/food-cost/exclusions/CUP", headers=headers).status_code, 404)

    def test_save_several_exclusions_at_once_validates_every_row(self):
        save_user("admin", self.password, True, [])
        headers = self.login("admin")
        url = "/api/v1/food-cost/exclusions"
        for items in ([], [{"product_code": " "}], [{"product_code": "CUP", "note": "x" * 501}],
                      [{"product_code": "CUP"}, {"product_code": " CUP "}]):
            with self.subTest(items=items):
                self.assertEqual(self.client.post(url, json={"items": items}, headers=headers).status_code, 422)
        self.repo.save_exclusions.assert_not_called()
        response = self.client.post(url, headers=headers, json={"items": [
            {"product_code": " CUP ", "product_name": " Cup ", "note": " Not a menu "},
            {"product_code": "ICE", "product_name": "", "note": None}]})
        self.assertEqual(response.json(), {"saved": 2})
        self.repo.save_exclusions.assert_called_once_with([
            {"product_code": "CUP", "product_name": "Cup", "note": "Not a menu"},
            {"product_code": "ICE", "product_name": None, "note": None}], "admin")

    def test_lookup_product_name_from_bills_then_latest_snapshot(self):
        save_user("admin", self.password, True, [])
        self.login("admin")
        self.repo.snapshot_months.return_value = [{"year": 2026, "month": 11}]
        self.repo.snapshot_products.return_value = [{"product_code": "ICE ", "product_name": "น้ำแข็ง"}]
        self.repo.sold_product_name.return_value = "แก้วเปล่า"
        self.assertEqual(self.client.get("/api/v1/food-cost/exclusions/lookup?code=%20CUP").json(),
                         {"product_code": "CUP", "product_name": "แก้วเปล่า"})
        self.repo.sold_product_name.assert_called_once_with("CUP")
        self.repo.snapshot_products.assert_not_called()
        self.repo.sold_product_name.return_value = None
        self.assertEqual(self.client.get("/api/v1/food-cost/exclusions/lookup?code=ICE").json()["product_name"],
                         "น้ำแข็ง")
        self.assertIsNone(self.client.get("/api/v1/food-cost/exclusions/lookup?code=ZZ").json()["product_name"])

    def test_branch_sales_weighted_average_and_bh_materials(self):
        self.repo.snapshot_months.return_value = [{"year": 2026, "month": 11}]
        self.repo.snapshot_products.return_value = [
            {"product_code": "FO1", "group_name": "Food", "department_name": "Noodle", "price_eat_in": 100},
            {"product_code": "FO2", "group_name": "Food", "department_name": "Rice", "price_eat_in": 50},
            {"product_code": "FO3", "group_name": "Food", "department_name": "Rice", "price_eat_in": 80},
            {"product_code": "BH-IN", "group_name": "Food", "department_name": "Rice", "price_eat_in": 10}]
        # FO3 has no sales, so it does not count toward the averages.
        self.repo.recipe_costs.return_value = [recipe("FO1", "a", "30"), recipe("FO2", "b", "10"),
                                               recipe("FO3", "c", "70")]
        self.repo.monthly_sales.return_value = [
            {"product_code": "FO1", "product_name": "a", "quantity": Decimal(1), "amount": Decimal(100)},
            {"product_code": "FO2", "product_name": "b", "quantity": Decimal(3), "amount": Decimal(150)},
            {"product_code": "BH-IN", "product_name": "in catalog", "quantity": Decimal(1), "amount": Decimal(10)},
            {"product_code": "bh002", "product_name": "ซอสครัวกลาง", "quantity": Decimal(5), "amount": Decimal(500)},
            {"product_code": "ZZ9", "product_name": "อื่น", "quantity": Decimal(1), "amount": Decimal(50)}]
        self.login("both")
        body = self.client.get("/api/v1/food-cost/branch").json()
        food = body["groups"][0]
        # (30x1 + 10x3) / (100x1 + 50x3) = 60 / 250
        self.assertEqual((food["average_food_cost_percent"], food["average_item_count"]), ("24", 2))
        self.assertEqual([d["average_food_cost_percent"] for d in food["departments"]], ["30", "20"])
        self.assertEqual(body["average_food_cost_percent"], "24")
        self.assertEqual([i["product_code"] for i in body["branch_materials"]], ["bh002"])
        self.assertEqual(body["without_recipe_count"], 2)
        self.assertEqual(sorted(i["product_code"] for g in body["without_recipe"] for d in g["departments"]
                                for i in d["items"]), ["BH-IN", "ZZ9"])

    def test_branch_bh_recipes_are_materials_and_shop_filters_sales(self):
        self.repo.snapshot_months.return_value = [{"year": 2026, "month": 11}]
        self.repo.snapshot_products.return_value = [
            {"product_code": "FO1", "group_name": "Food", "department_name": "Noodle", "price_eat_in": 100}]
        self.repo.recipe_costs.return_value = [
            recipe("FO1", "ผัดไทย", "30"),
            recipe("BH001", "ซอส", "40", output_material_code="BH001", output_unit_code="KG")]
        self.repo.monthly_sales.return_value = [
            {"product_code": "FO1", "product_name": "ผัดไทย", "quantity": Decimal(4), "amount": Decimal(400)}]
        self.repo.document_units.return_value = [
            {"material_code": "BH001", "material_unit": "ถุง", "rows_count": 2, "last_date": date(2026, 11, 3)}]
        self.ingredients.find_ingredients.return_value = {"BH001": {"baseUnit": "G", "units": [
            {"code": "KG", "name": "กิโลกรัม", "factorToBase": 1000},
            {"code": "BAG", "name": "ถุง", "factorToBase": 500}]}}
        self.login("both")
        body = self.client.get("/api/v1/food-cost/branch?shop=7").json()
        self.repo.monthly_sales.assert_called_once_with(date(2026, 11, 1), date(2026, 12, 1), "7")
        self.assertEqual((body["shop"], body["shops"][0]["short_name"]), ("7", "T21"))
        self.assertEqual([g["group_name"] for g in body["groups"]], ["Food"])
        self.assertEqual(body["recipe_count"], 1)
        menu = body["groups"][0]["departments"][0]["items"][0]
        self.assertEqual((menu["sold_cost"], body["sold_cost"], body["sold_amount"]), ("120", "120", "400"))
        material = body["material_recipes"][0]
        self.assertEqual((material["recipe_code"], material["document_units"][0]["unit_cost"]), ("BH001", "20"))
        self.assertEqual(self.client.get("/api/v1/food-cost/branch?shop=1").status_code, 404)

    def test_branch_set_menu_costs_from_bill_components_and_definition(self):
        self.repo.snapshot_months.return_value = [{"year": 2026, "month": 11}]
        self.repo.snapshot_products.return_value = [
            {"product_code": "PM1", "group_name": "Promotion", "department_name": "Set", "price_eat_in": 200},
            {"product_code": "PM2", "group_name": "Promotion", "department_name": "Set", "price_eat_in": 100}]
        self.repo.recipe_costs.return_value = [recipe("FO1", "ส้มตำ", "20"), recipe("FO2", "ไก่ย่าง", "40"),
                                               recipe("BV1", "ชา", "10")]
        self.repo.list_sets.return_value = [
            {"set_code": "PM1", "set_name": "เซ็ตอีสาน", "items": [
                {"product_code": "FO1", "choice_group": None, "quantity": Decimal(1)},
                {"product_code": "FO2", "choice_group": "main", "quantity": Decimal(1)},
                {"product_code": "BV1", "choice_group": "main", "quantity": Decimal(1)}]},
            {"set_code": "PM3", "set_name": "ไม่ได้ขาย", "items": [
                {"product_code": "ZZ", "choice_group": None, "quantity": Decimal(1)}]}]

        def line(bill, no, code, name, quantity=1, total=0):
            return {"bill_id": bill, "product_no": no, "product_code": code, "product_name": name,
                    "quantity": Decimal(quantity), "total_price": Decimal(total)}
        self.repo.set_component_rows.return_value = [
            line("B1", 1, "PM1", "เซ็ตอีสาน", total=200), line("B1", 2, "FO1", "ส้มตำ**"),
            line("B1", 3, "FO2", "ไก่ย่าง** "), line("B1", 4, "PM2", "เซ็ตเล็ก", total=100),
            line("B1", 5, "BV1", "ชา**", total=15),
            line("B2", 1, "PM1", "เซ็ตอีสาน", quantity=2, total=400), line("B2", 2, "FO1", "ส้มตำ**", quantity=2),
            line("B2", 3, "BV1", "ชา**", quantity=2)]
        self.repo.monthly_sales.return_value = [
            {"product_code": "PM1", "product_name": "เซ็ตอีสาน", "quantity": Decimal(3), "amount": Decimal(600)},
            {"product_code": "PM2", "product_name": "เซ็ตเล็ก", "quantity": Decimal(1), "amount": Decimal(100)}]
        self.login("both")
        body = self.client.get("/api/v1/food-cost/branch").json()
        sets = {i["product_code"]: i for g in body["groups"] for d in g["departments"] for i in d["items"]}
        pm1 = sets["PM1"]
        # Bills: 3 sets, components 3 x FO1 (20) + 1 x FO2 (40) + 2 x BV1 (10) = 120 -> 40 per set.
        # Standard: FO1 20 + average(FO2 40, BV1 10) 25 = 45.
        self.assertEqual((pm1["is_set"], pm1["actual_cost"], pm1["standard_cost"], pm1["unit_cost"],
                          pm1["cost_source"], pm1["food_cost_percent"], pm1["sold_cost"]),
                         (True, "40", "45", "40", "actual", "20", "120"))
        self.assertEqual((sets["PM3"]["unit_cost"], sets["PM3"]["missing_components"]), (None, ["ZZ"]))
        self.assertEqual([(c["product_code"], c["product_name"], c["quantity"]) for c in pm1["components_sold"]],
                         [("FO1", "ส้มตำ", "3"), ("BV1", "ชา", "2"), ("FO2", "ไก่ย่าง", "1")])
        pm2 = body["without_recipe"][0]["departments"][0]["items"][0]
        self.assertEqual((pm2["product_code"], pm2["has_components"]), ("PM2", True))
        self.assertEqual([c["product_code"] for c in pm2["components_sold"]], ["BV1"])
        self.repo.list_exclusions.return_value = [{"product_code": "FO1"}, {"product_code": "PM2"}]
        response = self.client.get("/api/v1/food-cost/branch")
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        items = {i["product_code"]: i for g in body["groups"] for d in g["departments"] for i in d["items"]}
        self.assertNotIn("FO1", items)
        self.assertEqual(body["without_recipe_count"], 0)
        self.assertEqual((items["PM1"]["actual_cost"], items["PM1"]["standard_cost"]), ("40", "45"))
        self.assertIn("FO1", [c["product_code"] for c in items["PM1"]["components_sold"]])
        self.repo.list_exclusions.return_value = []
        self.repo.list_not_sets.return_value = [{"product_code": "PM2"}]
        body = self.client.get("/api/v1/food-cost/branch").json()
        pm2 = body["without_recipe"][0]["departments"][0]["items"][0]
        self.assertEqual((pm2["product_code"], pm2["has_components"], pm2["components_sold"]), ("PM2", False, []))

    def test_branch_compare_summarizes_every_branch_and_total(self):
        self.repo.sales_shops.return_value = [
            {"branch_key": "7", "short_name": "T21", "branch": "Terminal 21", "branch_thai": "เทอร์มินอล 21"},
            {"branch_key": "8", "short_name": "SQ", "branch": "Siam Square", "branch_thai": None}]
        self.repo.snapshot_months.return_value = [{"year": 2026, "month": 11}]
        self.repo.snapshot_products.return_value = [
            {"product_code": "FO1", "group_name": "Food", "department_name": "Noodle", "price_eat_in": 100}]
        self.repo.recipe_costs.return_value = [recipe("FO1", "ผัดไทย", "30")]
        self.repo.monthly_sales_by_branch.return_value = [
            {"branch_key": "7", "product_code": "FO1", "product_name": "ผัดไทย", "quantity": Decimal(2),
             "amount": Decimal(200)},
            {"branch_key": "8", "product_code": "FO1", "product_name": "ผัดไทย", "quantity": Decimal(1),
             "amount": Decimal(90)}]
        self.login("both")
        response = self.client.get("/api/v1/food-cost/branch-compare")
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual([(b["branch_name"], b["short_name"], b["sold_cost"], b["sold_amount"],
                           b["average_food_cost_percent"]) for b in body["branches"]],
                         [("เทอร์มินอล 21", "T21", "60", "200", "30"), ("Siam Square", "SQ", "30", "90", "30")])
        self.assertEqual((body["total"]["sold_cost"], body["total"]["sold_amount"]), ("90", "290"))
        self.assertEqual(body["total"]["groups"][0]["departments"][0]["department_name"], "Noodle")
        self.assertNotIn("items", body["total"]["groups"][0]["departments"][0])
        self.repo.list_exclusions.return_value = [{"product_code": "FO1"}]
        response = self.client.get("/api/v1/food-cost/branch-compare")
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        for summary in [body["total"], *body["branches"]]:
            self.assertEqual((summary["sold_cost"], summary["sold_amount"], summary["average_item_count"]),
                             ("0", "0", 0))
            self.assertIsNone(summary["average_food_cost_percent"])
            self.assertEqual(summary["groups"], [])

    def test_set_menu_save_is_admin_only_and_validates(self):
        body = {"set_name": "เซ็ต", "items": [{"product_code": "FO1", "choice_group": " "},
                                               {"product_code": "FO2", "choice_group": "main", "quantity": "2"}]}
        save_user("admin", self.password, True, [])
        for username in ("both", "editor"):
            headers = self.login(username)
            self.assertEqual(self.client.put("/api/v1/set-menus/PM1", json=body, headers=headers).status_code, 403)
            self.assertEqual(self.client.delete("/api/v1/set-menus/PM1", headers=headers).status_code, 403)
            for path in ("", "/detected", "/not-sets"):
                self.assertEqual(self.client.get(f"/api/v1/set-menus{path}").status_code, 403)
            self.client.cookies.clear()
        headers = self.login("admin")
        self.assertEqual(self.client.put("/api/v1/set-menus/PM1", json={**body, "items": []},
                                         headers=headers).status_code, 422)
        self.assertEqual(self.client.put("/api/v1/set-menus/PM1", json={"items": [{"product_code": "PM1"}]},
                                         headers=headers).status_code, 422)
        response = self.client.put("/api/v1/set-menus/PM1", json=body, headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.repo.save_set.assert_called_once_with(
            "PM1", "เซ็ต", None, True,
            [{"product_code": "FO1", "choice_group": None, "quantity": Decimal(1)},
             {"product_code": "FO2", "choice_group": "main", "quantity": Decimal(2)}], "admin")

    def test_detected_set_menus_lists_recorded_components(self):
        self.repo.snapshot_months.return_value = [{"year": 2026, "month": 11}]
        self.repo.list_sets.return_value = []
        self.repo.recipe_costs.return_value = [recipe("FO1", "ส้มตำ", "20")]
        self.repo.set_component_rows.return_value = [
            {"bill_id": "B1", "product_no": 1, "product_code": "PM1", "product_name": "เซ็ต", "quantity": Decimal(2),
             "total_price": Decimal(300)},
            {"bill_id": "B1", "product_no": 2, "product_code": "FO1", "product_name": "ส้มตำ**",
             "quantity": Decimal(2), "total_price": Decimal(0)}]
        save_user("admin", self.password, True, [])
        self.login("admin")
        body = self.client.get("/api/v1/set-menus/detected").json()
        self.repo.set_component_rows.assert_called_once_with(date(2026, 11, 1), date(2026, 12, 1))
        item = body["items"][0]
        self.assertEqual((item["set_code"], item["defined"], item["set_quantity"]), ("PM1", False, "2"))
        self.assertEqual(item["components"][0], {"product_code": "FO1", "product_name": "ส้มตำ", "quantity": "2",
                                                 "amount": "0", "per_set": "1", "unit_cost": "20",
                                                 "extra_price": None})
        self.assertFalse(item["not_set"])
        self.repo.list_not_sets.return_value = [{"product_code": "PM1"}]
        self.assertTrue(self.client.get("/api/v1/set-menus/detected").json()["items"][0]["not_set"])

    def test_marking_detected_set_as_not_a_set_is_admin_only(self):
        save_user("admin", self.password, True, [])
        for username in ("both", "editor"):
            headers = self.login(username)
            self.assertEqual(self.client.put("/api/v1/set-menus/not-sets/PM1", json={},
                                             headers=headers).status_code, 403)
            self.assertEqual(self.client.delete("/api/v1/set-menus/not-sets/PM1", headers=headers).status_code, 403)
            self.client.cookies.clear()
        headers = self.login("admin")
        self.repo.mark_not_set.return_value = True
        response = self.client.put("/api/v1/set-menus/not-sets/PM1", json={"product_name": " เซ็ต "}, headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.repo.mark_not_set.assert_called_once_with("PM1", "เซ็ต", "admin")
        self.repo.mark_not_set.return_value = False
        self.assertEqual(self.client.put("/api/v1/set-menus/not-sets/PM1", json={}, headers=headers).status_code, 409)
        self.repo.unmark_not_set.return_value = False
        self.assertEqual(self.client.delete("/api/v1/set-menus/not-sets/PM1", headers=headers).status_code, 404)

    def test_set_upcharge_options_and_average_selling_price(self):
        self.repo.snapshot_months.return_value = [{"year": 2026, "month": 11}]
        self.repo.snapshot_products.return_value = [
            {"product_code": "PM5", "product_name": "เซ็ตกุ้ง", "group_name": "Promotion", "department_name": "Set",
             "price_eat_in": 200}]
        self.repo.recipe_costs.return_value = [
            recipe("FO1", "ส้มตำ", "20"), recipe("FO2", "ไก่ย่าง", "40"), recipe("BV1", "หมู", "10"),
            recipe("FO9", "กุ้งแม่น้ำ", "180"), recipe("DR1", "ชา", "5"), recipe("DR2", "กาแฟ", "7")]
        self.repo.list_sets.return_value = [{"set_code": "PM5", "set_name": "เซ็ตกุ้ง", "items": [
            {"product_code": "FO1", "choice_group": None, "quantity": Decimal(1)},
            {"product_code": "FO2", "choice_group": "main", "quantity": Decimal(1)},
            {"product_code": "BV1", "choice_group": "main", "quantity": Decimal(1)},
            {"product_code": "FO9", "choice_group": "main", "quantity": Decimal(1)},
            {"product_code": "DR1", "choice_group": "drink", "quantity": Decimal(1)},
            {"product_code": "DR2", "choice_group": "drink", "quantity": Decimal(1)}]}]

        def line(bill, no, code, name, total=0):
            return {"bill_id": bill, "product_no": no, "product_code": code, "product_name": name,
                    "quantity": Decimal(1), "total_price": Decimal(total)}
        self.repo.set_component_rows.return_value = [
            line("B1", 1, "PM5", "เซ็ตกุ้ง", 200), line("B1", 2, "FO1", "ส้มตำ**"),
            line("B1", 3, "FO9", "กุ้งแม่น้ำ**", 250), line("B1", 4, "DR1", "ชา**", 40),
            line("B2", 1, "PM5", "เซ็ตกุ้ง", 200), line("B2", 2, "FO1", "ส้มตำ**"),
            line("B2", 3, "FO2", "ไก่ย่าง**"), line("B2", 4, "DR2", "กาแฟ**", 40)]
        self.repo.monthly_sales.return_value = [
            {"product_code": "PM5", "product_name": "เซ็ตกุ้ง", "quantity": Decimal(2), "amount": Decimal(400)}]
        save_user("admin", self.password, True, [])
        self.login("admin")

        body = self.client.get("/api/v1/set-menus").json()
        pm5 = body["items"][0]
        # Upcharge FO9 (+250) is left out of "main"; every drink is priced 40, so it adds to the set price.
        self.assertEqual((pm5["standard_cost"], pm5["standard_extra_price"], pm5["standard_price"],
                          pm5["food_cost_percent"]), ("51", "40", "240", "21.25"))
        self.assertEqual(pm5["upcharge_options"], [{
            "product_code": "FO9", "choice_group": "main", "quantity": "1", "extra_price": "250",
            "unit_cost": "180", "food_cost_percent": "72", "product_name": "กุ้งแม่น้ำ"}])

        body = self.client.get("/api/v1/food-cost/branch").json()
        item = body["groups"][0]["departments"][0]["items"][0]
        # Bills: cost (20+180+5) + (20+40+7) = 272 for 2 sets; customers paid 330 extra -> 200 + 165 per set.
        self.assertEqual((item["actual_cost"], item["extra_price"], item["effective_price"],
                          item["food_cost_percent"], item["sold_amount"], item["sold_cost"]),
                         ("136", "165", "365", "37.26", "730", "272"))
        self.assertEqual(body["average_food_cost_percent"], "37.26")


class FoodCostExclusionRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.connection = MagicMock()
        self.connection.in_transaction = False
        self.repo = FoodCostRepository(self.connection)

    def test_save_commits_every_parameterized_upsert_and_delete_commits_restore(self):
        code = "CUP'; --"
        self.repo.save_exclusions([{"product_code": code, "product_name": "Cup", "note": "Not a menu"},
                                   {"product_code": "ICE", "product_name": None, "note": None}], "admin")
        cursor = self.connection.cursor.return_value
        upserts = [c.args for c in cursor.execute.call_args_list if "INSERT" in c.args[0]]
        self.assertEqual([params for _, params in upserts],
                         [(code, "Cup", "Not a menu", "admin"), ("ICE", None, None, "admin")])
        self.assertTrue(all("ON DUPLICATE KEY UPDATE" in sql and code not in sql for sql, _ in upserts))
        self.connection.commit.assert_called_once()
        self.connection.reset_mock()
        cursor.rowcount = 1
        self.assertTrue(self.repo.delete_exclusion(code))
        self.assertEqual(cursor.execute.call_args.args,
                         ("DELETE FROM food_cost_exclusions WHERE product_code = %s", (code,)))
        self.connection.commit.assert_called_once()

    def test_any_row_failure_rolls_back_whole_batch(self):
        cursor = self.connection.cursor.return_value
        cursor.execute.side_effect = [None, None, RuntimeError("write failed")]
        with self.assertRaisesRegex(RuntimeError, "write failed"):
            self.repo.save_exclusions([{"product_code": c, "product_name": None, "note": None}
                                       for c in ("CUP", "ICE")], "admin")
        self.connection.rollback.assert_called_once()
        self.connection.commit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
