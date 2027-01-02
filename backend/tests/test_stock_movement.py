import os
import unittest
from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.api import app
from app.services import stock_insights
from app.services.sales_usage import NO_UNIT, RecipeBook, compute
from app.services.stock_reconcile import Reconciliation
from app.stock_movement_api import material_ledger_branch, reconcile_branch, sales_continuity_branch, stock_balance_branch


def _line(code, quantity, factor="1", base="กรัม", yield_factor=None):
    line = {"materialCode": code, "materialName": code, "quantity": quantity, "factorToBase": factor,
            "baseUnit": base}
    if yield_factor is not None:
        line["yieldFactor"] = yield_factor
    return line


def _version(code, effective, lines, output_quantity="1", unit="Portion", branch=None, output_material=None, no=1):
    return {"recipe_code": code, "branch_key": branch, "output_material_code": output_material, "version_no": no,
            "effective_from": effective, "output_quantity": output_quantity, "output_unit_code": unit,
            "formula_json": {"ingredients": lines}}


def _sale(code, day, quantity, branch="3"):
    return {"branch_key": branch, "bill_date": day, "product_code": code, "product_name": code, "quantity": quantity}


def _usage(materials):
    return {(m["branch_key"], m["material_code"]): m["quantity"] for m in materials}


class SalesUsageTests(unittest.TestCase):
    def test_uses_version_of_bill_date_with_yield_and_output_quantity(self):
        book = RecipeBook([
            _version("M1", date(2026, 1, 1), [_line("A", "100", yield_factor="0.5")]),
            _version("M1", date(2026, 11, 15), [_line("A", "200")], output_quantity="2", no=2),
        ])
        materials, products = compute(
            [_sale("M1", date(2026, 11, 10), 3), _sale("M1", date(2026, 11, 20), 4)], book, set(), {})
        # 3 x 100 / 0.5 + 4 x 200 / 2
        self.assertEqual(_usage(materials), {("3", "A"): Decimal(1000)})
        self.assertEqual((products[0]["status"], products[0]["versions"]), ("RECIPE", "V1, V2"))

    def test_explodes_branch_made_prep_and_prefers_branch_recipe(self):
        sauce = {"code": "S", "baseUnit": "กรัม", "units": [{"code": "KG", "name": "กิโลกรัม", "factorToBase": 1000}]}
        book = RecipeBook([
            _version("M1", date(2026, 1, 1), [_line("S", "250"), _line("CK1", "10")]),
            _version("P1", date(2026, 1, 1), [_line("B", "600")], output_quantity="1", unit="KG",
                     output_material="S"),
            _version("P1-5", date(2026, 1, 1), [_line("C", "800")], output_quantity="2", unit="KG", branch="5",
                     output_material="S"),
        ])
        materials, _ = compute([_sale("M1", date(2026, 11, 1), 2), _sale("M1", date(2026, 11, 1), 2, branch="5")],
                               book, set(), {"S": sauce})
        # Sauce 500 g = 0.5 kg; branch 5 uses its own prep (800 per 2 kg). CK1 is received, not expanded.
        self.assertEqual(_usage(materials), {("3", "B"): Decimal(300), ("3", "CK1"): Decimal(20),
                                             ("5", "C"): Decimal(200), ("5", "CK1"): Decimal(20)})

    def test_keeps_prep_when_output_unit_unknown(self):
        book = RecipeBook([
            _version("M1", date(2026, 1, 1), [_line("S", "250")]),
            _version("P1", date(2026, 1, 1), [_line("B", "600")], unit="KG", output_material="S"),
        ])
        materials, _ = compute([_sale("M1", date(2026, 11, 1), 1)], book, set(),
                               {"S": {"code": "S", "baseUnit": "กรัม", "units": []}})
        self.assertEqual((materials[0]["material_code"], materials[0]["quantity"], materials[0]["issues"]),
                         ("S", Decimal(250), NO_UNIT))

    def test_set_row_skipped_and_missing_recipe_reported(self):
        book = RecipeBook([_version("PM1", date(2026, 1, 1), [_line("A", "5")])])
        materials, products = compute(
            [_sale("SET1", date(2026, 11, 1), 1), _sale("PM1", date(2026, 11, 1), 1), _sale("X", date(2026, 11, 1), 2),
             _sale("PM1", date(2025, 12, 31), 1)], book, {"SET1"}, {})
        self.assertEqual(_usage(materials), {("3", "A"): Decimal(5)})
        self.assertEqual({p["product_code"]: p["status"] for p in products},
                         {"SET1": "SET", "PM1": "PARTIAL", "X": "NO_RECIPE"})


class StockMovementApiTests(unittest.TestCase):
    def test_waste_totals_require_key_and_count_confirmed_only(self):
        repo = MagicMock()
        repo.branch_names.return_value = {"CK": "Central Kitchen", "6": "เมอคิวรีวิลล์"}
        repo.waste_totals.return_value = [
            {"branch_code": "6", "status": "CONFIRMED", "document_count": 2, "total_amount": Decimal("60.50")},
            {"branch_code": "6", "status": "DRAFT", "document_count": 1, "total_amount": Decimal("10")},
            {"branch_code": "6", "status": "CANCELLED", "document_count": 1, "total_amount": Decimal("99")},
            {"branch_code": "CK", "status": "CONFIRMED", "document_count": 1, "total_amount": Decimal("5")},
        ]
        client = TestClient(app)
        with patch.dict(os.environ, {"SALES_API_KEY": "sales-key"}), \
                patch("app.stock_movement_api.open_connection", MagicMock()), \
                patch("app.stock_movement_api.StockMovementRepository", lambda _: repo):
            self.assertEqual(client.get("/api/v1/stock-movement/waste?year=2026&month=12").status_code, 401)
            response = client.get("/api/v1/stock-movement/waste?year=2026&month=12",
                                  headers={"X-API-Key": "sales-key"})
        self.assertEqual(response.status_code, 200, response.text)
        repo.waste_totals.assert_called_once_with(date(2026, 12, 1), date(2027, 1, 1), None)
        self.assertEqual(response.json(), [
            {"year": 2026, "month": 12, "branch_key": "CK", "branch_name": "Central Kitchen", "document_count": 1,
             "total_amount": "5", "draft_count": 0, "draft_amount": "0"},
            {"year": 2026, "month": 12, "branch_key": "6", "branch_name": "เมอคิวรีวิลล์", "document_count": 2,
             "total_amount": "60.5", "draft_count": 1, "draft_amount": "10"},
        ])

    def test_stockonly_usage_uses_stock_only_rows_with_recipes(self):
        repo = MagicMock()
        repo.branch_names.return_value = {"3": "พระราม 9"}
        repo.daily_stockonly.return_value = [_sale("FO1", date(2026, 12, 4), 2)]
        repo.branch_recipe_versions.return_value = [_version("FO1", date(2026, 1, 1), [_line("RICE", "150")])]
        repo.set_codes.return_value = set()
        ingredients = MagicMock()
        ingredients.find_ingredients.return_value = {}
        client = TestClient(app)
        with patch.dict(os.environ, {"SALES_API_KEY": "sales-key"}), \
                patch("app.stock_movement_api.open_connection", MagicMock()), \
                patch("app.stock_movement_api.StockMovementRepository", lambda _: repo), \
                patch("app.stock_movement_api.WasteRepository") as waste, \
                patch("app.stock_movement_api._ingredients", return_value=ingredients):
            waste.return_value.order_materials.return_value = []
            response = client.get("/api/v1/stock-movement/stockonly-usage?year=2026&month=12&branch_key=3",
                                  headers={"X-API-Key": "sales-key"})
        self.assertEqual(response.status_code, 200, response.text)
        repo.daily_stockonly.assert_called_once_with(date(2026, 12, 1), date(2027, 1, 1), "3")
        repo.daily_sales.assert_not_called()
        [row] = response.json()
        self.assertEqual((row["material_code"], row["base_unit"], row["quantity"]), ("RICE", "กรัม", "300"))



RICE = {"baseUnit": "กรัม", "units": [{"code": "BAG", "name": "ถุง", "factorToBase": "1000"}]}


class ReconciliationTests(unittest.TestCase):
    def test_converts_to_base_and_compares_with_closing(self):
        work = Reconciliation({"RICE": RICE, "OIL": {"baseUnit": "ml"}})
        work.add("opening", "RICE", "ข้าว", "ถุง", Decimal("2"))
        work.add("receive_transfer", "RICE", "ข้าว", "กรัม", Decimal("500"))
        work.add("transfer_out", "RICE", "ข้าว", "ถุง", Decimal("0.5"))
        work.add("waste", "RICE", "ข้าว", "กรัม", Decimal("100"))
        work.add_base("sales_usage", "RICE", "ข้าว", "กรัม", Decimal("300"))
        work.add_base("stockonly_usage", "RICE", "ข้าว", "กรัม", Decimal("100"))
        work.add("actual_closing", "RICE", "ข้าว", "ถุง", Decimal("1.5"))
        work.add("receive_direct", "OIL", "น้ำมัน", "ลัง", Decimal("1"))
        work.add("receive_direct", "SALT", "เกลือ", "ถุง", Decimal("1"))
        rows, outside = work.rows({"RICE": "ข้าว", "OIL": "น้ำมัน", "EGG": "ไข่"}, has_closing=True)
        rice, egg, oil = rows[2], rows[0], rows[1]
        self.assertEqual((rice["expected_closing"], rice["actual_closing"], rice["difference"], rice["status"]),
                         (Decimal(1500), Decimal(1500), Decimal(0), "MATCH"))
        self.assertEqual((egg["material_code"], egg["status"], egg["expected_closing"]), ("EGG", "MATCH", 0))
        self.assertEqual((oil["status"], oil["issues"]),
                         ("UNRESOLVED", ["รับสินค้าตรง: แปลงหน่วย ลัง เป็นหน่วยฐานไม่ได้"]))
        self.assertEqual([(o["material_code"], o["issues"]) for o in outside],
                         [("SALT", ["ไม่พบวัตถุดิบใน Ingredient"])])

    def test_tolerance_and_missing_closing(self):
        work = Reconciliation({"RICE": RICE})
        work.add("opening", "RICE", "ข้าว", "กรัม", Decimal("1000"))
        work.add("actual_closing", "RICE", "ข้าว", "กรัม", Decimal("950"))
        [row] = work.rows({"RICE": "ข้าว"}, has_closing=True)[0]
        self.assertEqual((row["difference"], row["status"], row["status_text"]), (Decimal(-50), "MATCH", "ตรง"))
        [row] = work.rows({"RICE": "ข้าว"}, has_closing=True, tolerance=Decimal(4))[0]
        self.assertEqual(row["status_text"], "ขาด")
        [row] = work.rows({"RICE": "ข้าว"}, has_closing=False)[0]
        self.assertEqual((row["actual_closing"], row["difference"], row["status_text"]),
                         (Decimal(0), Decimal(-1000), "ไม่สามารถสรุปได้"))


class ReconcileBranchTests(unittest.TestCase):
    OPENING = {"document_type": "ใบยกยอดสินค้า", "is_closing": 0, "material_code": "RICE", "material_name": "ข้าว",
               "material_unit": "ถุง", "quantity": Decimal(2)}

    def _build(self, documents, mockup):
        repo = MagicMock()
        repo.shop.return_value = {"branchkey": "11", "branch": "Silom", "branch_thai": "สีลม"}
        repo.template_materials.return_value = ({"RICE": "ข้าว"}, [])
        repo.branch_documents.return_value = documents
        repo.branch_transfers_out.return_value = repo.waste_materials.return_value = []
        repo.display_units.return_value = {}
        repo.mockup_closing.return_value = mockup
        ingredients = MagicMock()
        ingredients.find_ingredients.return_value = {"RICE": RICE}
        waste = MagicMock()
        waste.order_sources.return_value = {"RICE": {"material_unit": "ถุง", "orderfrom": "ck"}}
        with patch("app.stock_movement_api.StockMovementRepository", return_value=repo), \
                patch("app.stock_movement_api._compute_usage", return_value=([], [], None)), \
                patch("app.stock_movement_api._ingredients", return_value=ingredients), \
                patch("app.stock_movement_api.WasteRepository", return_value=waste):
            return reconcile_branch(MagicMock(), 2026, 12, "11"), repo

    def test_uses_mockup_ending_without_next_month_carry_forward(self):
        mockup = [{"material_code": "RICE", "material_name": "ข้าว", "material_unit": "ถุง", "quantity": Decimal(2)}]
        report, repo = self._build([self.OPENING], mockup)
        repo.mockup_closing.assert_called_once_with("11", date(2026, 12, 31))
        [row] = report["rows"]
        self.assertEqual((report["has_closing"], report["closing_source"]), (True, "mockup"))
        self.assertEqual((row["actual_closing"], row["status"], row["order_from"]), (Decimal(2000), "MATCH", "ck"))
        self.assertEqual(row["display"]["actual_closing"], Decimal(2))

        report, _ = self._build([self.OPENING], None)
        self.assertEqual((report["has_closing"], report["closing_source"], report["rows"][0]["status"]),
                         (False, None, "UNRESOLVED"))

    def test_tiny_expected_residue_has_no_percent(self):
        residue = {**self.OPENING, "material_unit": "กรัม", "quantity": Decimal("1E-20")}
        mockup = [{"material_code": "RICE", "material_name": "ข้าว", "material_unit": "ถุง", "quantity": Decimal(2)}]
        report, _ = self._build([residue], mockup)
        [row] = report["rows"]
        self.assertEqual((row["difference_percent"], row["status"]), (None, "OVER"))

    def test_actual_carry_forward_wins_over_mockup(self):
        closing = {**self.OPENING, "is_closing": 1, "quantity": Decimal(1)}
        report, repo = self._build([self.OPENING, closing], [])
        repo.mockup_closing.assert_not_called()
        self.assertEqual((report["closing_source"], report["rows"][0]["actual_closing"]), ("actual", Decimal(1000)))


class MaterialLedgerTests(unittest.TestCase):
    def test_orders_movements_and_runs_the_balance_in_base_unit(self):
        def doc(day, no, kind, unit, quantity, source=None, target="Silom"):
            return {"document_date": day, "document_no": no, "document_ref": None, "document_type": kind,
                    "from_branch": source, "branch": target, "material_name": "ข้าว", "material_unit": unit,
                    "quantity": Decimal(quantity)}
        repo = MagicMock()
        repo.shop.return_value = {"branchkey": "11", "branch": "Silom", "branch_thai": "สีลม"}
        repo.material_documents.return_value = [
            doc(date(2026, 12, 1), "CF1", "ใบยกยอดสินค้า", "ถุง", 2),
            doc(date(2026, 12, 2), "WT1", "เอกสารโอนย้ายสินค้า", "ถุง", "0.5", "Silom", "One Bangkok"),
            doc(date(2026, 12, 2), "RT1", "ใบรับสินค้าจากโอนถ่าย", "ถุง", 1, "Terminal 21"),
            doc(date(2026, 12, 3), "X1", "ใบรับสินค้าตรง", "ลัง", 1),
            doc(date(2027, 1, 1), "CF2", "ใบยกยอดสินค้า", "กรัม", 1500),
        ]
        repo.material_waste.return_value = [{"document_date": date(2026, 12, 2), "document_no": "W1",
                                             "material_name": "ข้าว", "material_unit": "กรัม", "quantity": Decimal(100)}]
        repo.display_units.return_value = {}
        ingredients = MagicMock()
        ingredients.find_ingredients.return_value = {"RICE": RICE}
        waste = MagicMock()
        waste.order_sources.return_value = {"RICE": {"material_unit": "ถุง", "orderfrom": "ck"}}
        sold = [{"day": date(2026, 12, 2), "material_code": "RICE", "material_name": "ข้าว", "base_unit": "กรัม",
                 "quantity": Decimal(900), "issues": None}]
        with patch("app.stock_movement_api.StockMovementRepository", return_value=repo), \
                patch("app.stock_movement_api._daily_usage", side_effect=[sold, []]), \
                patch("app.stock_movement_api._ingredients", return_value=ingredients), \
                patch("app.stock_movement_api.WasteRepository", return_value=waste):
            report = material_ledger_branch(MagicMock(), 2026, 12, "11", "RICE")
        repo.material_documents.assert_called_once_with("Silom", "RICE", date(2026, 12, 1), date(2027, 1, 1))
        lines = report["lines"]
        self.assertEqual([(line["document_no"], line["quantity"], line["balance"]) for line in lines], [
            ("CF1", Decimal(2000), Decimal(2000)), ("RT1", Decimal(1000), Decimal(3000)),
            ("WT1", Decimal(-500), Decimal(2500)), ("W1", Decimal(-100), Decimal(2400)),
            (None, Decimal(-900), Decimal(1500)), ("X1", None, Decimal(1500))])
        self.assertEqual((lines[1]["from_branch"], lines[2]["to_branch"]), ("Terminal 21", "One Bangkok"))
        self.assertEqual(lines[-1]["issue"], "แปลงหน่วย ลัง เป็นหน่วยฐานไม่ได้")
        self.assertEqual((report["expected_closing"], report["actual_closing"], report["closing_source"],
                          report["unconverted_count"], report["display_unit"]),
                         (Decimal(1500), Decimal(1500), "actual", 1, "ถุง"))


class StockReportApiTests(unittest.TestCase):
    def _get(self, url, user):
        client = TestClient(app)
        repo = MagicMock()
        repo.sales_shops.return_value = [{"branch_key": "3", "branch": "Central Rama 9", "branch_thai": "พระราม 9"},
                                         {"branch_key": "10", "branch": "Terminal21 Rama3", "branch_thai": None}]
        with patch("app.stock_report_api.require_permission", return_value=user), \
                patch("app.stock_report_api.open_connection", MagicMock()), \
                patch("app.stock_report_api.StockMovementRepository", return_value=repo), \
                patch("app.stock_report_api.reconcile_branch", return_value={"rows": []}) as build:
            return client.get(url), build

    def test_report_checks_start_month_and_branch(self):
        user = {"admin": False, "username": "u", "stock_branches": ["3"]}
        response, build = self._get("/api/v1/stock-report?year=2026&month=11&branch_key=3", user)
        self.assertEqual(response.status_code, 422)
        response, build = self._get("/api/v1/stock-report?year=2026&month=12&branch_key=10", user)
        self.assertEqual(response.status_code, 403)
        response, build = self._get("/api/v1/stock-report?year=2026&month=12&branch_key=3", user)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(build.call_args.args[1:], (2026, 12, "3"))
        response, _ = self._get("/api/v1/stock-report/branches", {**user, "admin": True})
        self.assertEqual(response.json(), [{"code": "3", "name": "พระราม 9"},
                                           {"code": "10", "name": "Terminal21 Rama3"}])

    def test_insight_reports_use_their_builder_and_branch_check(self):
        user = {"admin": False, "username": "u", "stock_branches": ["3"]}
        for path, name in (("continuity", "sales_continuity_branch"), ("balance", "stock_balance_branch")):
            with patch(f"app.stock_report_api.{name}", return_value={"rows": []}) as build:
                response, reconcile = self._get(f"/api/v1/stock-report/{path}?year=2026&month=12&branch_key=10", user)
                self.assertEqual(response.status_code, 403)
                response, reconcile = self._get(f"/api/v1/stock-report/{path}?year=2026&month=12&branch_key=3", user)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(build.call_args.args[1:], (2026, 12, "3"))
            reconcile.assert_not_called()

    def test_material_ledger_checks_branch_and_passes_the_code(self):
        user = {"admin": False, "username": "u", "stock_branches": ["3"]}
        with patch("app.stock_report_api.material_ledger_branch", return_value={"lines": []}) as build:
            response, _ = self._get("/api/v1/stock-report/material?year=2026&month=12&branch_key=10&material_code=A", user)
            self.assertEqual(response.status_code, 403)
            response, _ = self._get(
                "/api/v1/stock-report/material?year=2026&month=12&branch_key=3&material_code=%20FGCK01014%20", user)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(build.call_args.args[1:], (2026, 12, "3", "FGCK01014"))

    def test_continuity_exclusions_save_names_from_catalog(self):
        repo = MagicMock()
        repo.catalog.return_value = {"P1": {"product_name": " ส้มตำไทย "}}
        repo.sold_product_name.return_value = "ขายจริง"
        with patch("app.stock_report_api.require_permission", return_value={"admin": True, "username": "boss"}), \
                patch("app.stock_report_api.open_connection", MagicMock()), \
                patch("app.stock_report_api.StockMovementRepository", return_value=repo):
            response = TestClient(app).put("/api/v1/stock-report/continuity-exclusions", json={"items": [
                {"product_code": "P1", "excluded": True}, {"product_code": "P9", "excluded": True},
                {"product_code": "P2", "excluded": False}]})
        self.assertEqual(response.status_code, 200, response.text)
        repo.save_continuity_exclusions.assert_called_once_with([
            {"product_code": "P1", "excluded": True, "product_name": "ส้มตำไทย"},
            {"product_code": "P9", "excluded": True, "product_name": "ขายจริง"},
            {"product_code": "P2", "excluded": False, "product_name": None}], "boss")


def _branch_repo(sales):
    repo = MagicMock()
    repo.shop.return_value = {"branch": "Central Rama 9", "branch_thai": "พระราม 9"}
    repo.bill_dates.return_value = [date(2026, 12, 1), date(2026, 12, 2)]
    repo.daily_sales.return_value = sales
    repo.daily_stockonly.return_value = []
    return repo


class StockInsightBuilderTests(unittest.TestCase):
    def test_continuity_hides_excluded_products_and_adds_group(self):
        repo = _branch_repo([_sale("P1", date(2026, 12, 1), 2), _sale("P2", date(2026, 12, 1), 1),
                             _sale("P3", date(2026, 12, 2), 1)])
        repo.continuity_exclusions.return_value = {"P2": {}, "P4": {}}
        repo.catalog.return_value = {"P1": {"group_name": "Food", "department_name": "ส้มตำ"}}
        with patch("app.stock_movement_api.StockMovementRepository", return_value=repo):
            result = sales_continuity_branch(MagicMock(), 2026, 12, "3")
        repo.catalog.assert_called_once_with(2026, 12)
        self.assertEqual(result["excluded_count"], 1)
        self.assertEqual({p["product_code"]: (p["group_name"], p["department_name"]) for p in result["products"]},
                         {"P1": ("Food", "ส้มตำ"), "P3": ("ไม่อยู่ในแคตตาล็อก", "ไม่อยู่ในแคตตาล็อก")})

    def test_balance_rows_carry_their_order_from_source(self):
        repo = _branch_repo([_sale("FO1", date(2026, 12, 1), 1)])
        repo.branch_recipe_versions.return_value = [
            _version("FO1", date(2026, 1, 1), [_line("RICE", "1"), _line("OIL", "1"), _line("SALT", "1")])]
        repo.set_codes.return_value = set()
        repo.branch_opening.return_value = repo.branch_daily_movements.return_value = []
        repo.daily_waste_materials.return_value = []
        repo.display_units.return_value = {}
        repo.template_materials.return_value = ({}, [])
        repo.received_codes.return_value = set()
        ingredients = MagicMock()
        ingredients.find_ingredients.return_value = {}
        with patch("app.stock_movement_api.StockMovementRepository", return_value=repo), \
                patch("app.stock_movement_api.WasteRepository") as waste, \
                patch("app.stock_movement_api._ingredients", return_value=ingredients):
            waste.return_value.order_sources.return_value = {
                "RICE": {"material_unit": "ถุง", "orderfrom": "ck"}, "OIL": {"material_unit": None, "orderfrom": None}}
            result = stock_balance_branch(MagicMock(), 2026, 12, "3")
        self.assertEqual({row["material_code"]: row["order_from"] for row in result["rows"]},
                         {"RICE": "ck", "OIL": "unresolved", "SALT": "none"})


class StockInsightTests(unittest.TestCase):
    def test_continuity_counts_bill_days_and_flags_unlikely_gaps(self):
        calendar = [date(2026, 12, day) for day in range(1, 31)]
        bill_days = [day for day in calendar if day.day != 15]
        rows = [{"product_code": "DAILY", "product_name": "ทุกวัน", "bill_date": day, "quantity": 2} for day in bill_days]
        rows += [{"product_code": "STOP", "product_name": "หยุดขาย", "bill_date": day, "quantity": 1}
                 for day in bill_days[:17]]
        rows += [{"product_code": "FEW", "product_name": "นานๆ", "bill_date": bill_days[0], "quantity": 1}]
        products = {p["product_code"]: p for p in stock_insights.sales_continuity(rows, calendar, bill_days, 500)}
        self.assertEqual((products["DAILY"]["pattern"], products["DAILY"]["flagged"]), ("EVERY_DAY", False))
        self.assertIsNone(products["DAILY"]["daily"][14])
        self.assertEqual((products["STOP"]["pattern"], products["STOP"]["flagged"]), ("STOPPED", True))
        self.assertEqual(products["STOP"]["reasons"], ["ไม่ได้ขาย 12 วันสุดท้าย"])
        self.assertEqual((products["FEW"]["pattern"], products["FEW"]["flagged"]), ("RARE", False))

    def test_balance_classifies_why_stock_runs_out(self):
        d1, d2 = date(2026, 12, 1), date(2026, 12, 2)
        usage = {code: {d1: Decimal(5), d2: Decimal(5)} for code in ("OK", "SHORT", "NONE", "NEVER", "OUT", "UNIT")}
        rows = stock_insights.daily_balance(
            [d1, d2], opening={"OK": Decimal(2), "SHORT": Decimal(4), "OUT": Decimal(1)},
            known_opening={"OK", "SHORT", "NONE", "UNIT"},
            receipts={"OK": {d2: Decimal(8)}, "UNIT": {d1: Decimal(10)}}, outflows={"SHORT": {d1: Decimal(1)}},
            usage=usage, ever_received={"OK", "SHORT", "NONE", "OUT", "UNIT"},
            tolerance={"OK": Decimal(3)}, issues={"UNIT": ["แปลงหน่วย ขวด เป็นหน่วยฐานไม่ได้"]})
        causes = {row["material_code"]: row["cause"] for row in rows}
        self.assertEqual(causes, {"OK": "OK", "SHORT": "SHORT", "NONE": "NO_RECEIPT", "NEVER": "NEVER_RECEIVED",
                                  "OUT": "UNKNOWN_OPENING", "UNIT": "UNCONVERTIBLE"})
        short = next(row for row in rows if row["material_code"] == "SHORT")
        self.assertEqual((short["first_negative"], short["minimum"], short["closing"]), (d1, Decimal(-7), Decimal(-7)))
        self.assertEqual(rows[0]["material_code"], "SHORT")


if __name__ == "__main__":
    unittest.main()
