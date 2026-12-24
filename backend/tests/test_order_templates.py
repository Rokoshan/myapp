import os
import sqlite3
import tempfile
import unittest
from contextlib import nullcontext
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.api import app
from app.portal_auth import save_user
from app.repositories.order_template_repository import OrderTemplateRepository, SourceAssignmentError
from app.repositories.transaction_repository import TransactionRepository
from app.services.order_templates import content_hash, diff_items, normalize_items


def item(code, name="Name", unit="kg", document=12, line=1):
    return {"material_code": code, "material_name": name, "material_unit": unit,
            "pos_document_id": document, "line_no": line}


class OrderTemplateServiceTests(unittest.TestCase):
    def test_normalize_trims_and_skips_blank_and_duplicate_codes(self):
        rows = [item(" A1 ", "  Rice   Bag "), item(""), item("A1", "Other"), item("B2", "", " ")]
        self.assertEqual(normalize_items(rows), [
            {**item("A1", "Rice Bag"), "line_no": 1},
            {**item("B2", None, None)},
        ])

    def test_hash_ignores_order_and_line_numbers(self):
        first = normalize_items([item("A", line=1), item("B", line=2)])
        second = normalize_items([item("B", line=1), item("A", line=7)])
        self.assertEqual(content_hash(first), content_hash(second))
        self.assertNotEqual(content_hash(first), content_hash(normalize_items([item("A", unit="g"), item("B")])))

    def test_diff_reports_added_removed_and_updated(self):
        old = [item("A"), item("B"), item("C", line=3)]
        new = [item("A", line=5), item("B", unit="g"), item("D")]
        diff = diff_items(old, new)
        self.assertEqual([i["material_code"] for i in diff["added"]], ["D"])
        self.assertEqual([i["material_code"] for i in diff["removed"]], ["C"])
        self.assertEqual([(a["material_unit"], b["material_unit"]) for a, b in diff["updated"]], [("kg", "g")])


class OrderTemplateRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.repo = OrderTemplateRepository(MagicMock())
        self.repo.ensure_tables = MagicMock()
        self.repo.transaction = lambda: nullcontext()
        self.repo._execute = MagicMock(return_value=(0, 1))

    def test_refuses_empty_template(self):
        with self.assertRaises(ValueError):
            self.repo.sync_template("ck", [item("")])
        self.repo._execute.assert_not_called()

    def test_unchanged_template_only_updates_checked_at(self):
        rows = [item("A")]
        self.repo._one = MagicMock(return_value={"content_hash": content_hash(normalize_items(rows))})
        self.repo._all = MagicMock()
        result = self.repo.sync_template("ck", rows)
        self.assertFalse(result["changed"])
        self.repo._all.assert_not_called()
        self.assertEqual(self.repo._execute.call_count, 1)
        self.assertIn("checked_at", self.repo._execute.call_args.args[0])

    def test_changed_template_applies_diff_and_logs(self):
        self.repo._one = MagicMock(return_value={"content_hash": "old"})
        self.repo._all = MagicMock(return_value=[item("A"), item("B")])
        result = self.repo.sync_template("store", [item("A", unit="g"), item("C")])
        self.assertEqual((result["added"], result["removed"], result["updated"]), (1, 1, 1))
        statements = [call.args[0] for call in self.repo._execute.call_args_list]
        self.assertEqual(sum(s.startswith("DELETE FROM order_template_items") for s in statements), 1)
        logged = [call.args[1][2] for call in self.repo._execute.call_args_list
                  if call.args[0].startswith("INSERT INTO order_template_changes")]
        self.assertEqual(sorted(logged), ["ADDED", "REMOVED", "UPDATED"])
        self.assertTrue(statements[-1].startswith("INSERT INTO order_template_sync"))

    def test_admin_source_change_upserts_current_month_in_same_transaction(self):
        self.repo._one = MagicMock(return_value={"found": 1})
        with patch("app.repositories.order_template_repository.bangkok_month", return_value=(2026, 12)):
            self.assertTrue(self.repo.set_source("A", "market", "admin"))
        sql, params = self.repo._execute.call_args.args
        self.assertTrue(sql.startswith("INSERT INTO material_order_from_monthly"))
        self.assertIn("ON DUPLICATE KEY UPDATE", sql)
        self.assertEqual(params, (2026, 12))
        self.repo._execute.reset_mock(return_value=True)
        self.repo._execute.return_value = (0, 0)
        self.assertFalse(self.repo.clear_source("A"))
        self.assertEqual(self.repo._execute.call_count, 1)

    def test_manual_source_requires_document_and_no_template_and_updates_current_month(self):
        self.repo._one = MagicMock(side_effect=[None, {"material_name": "Rice", "material_unit": "kg"}])
        with patch("app.repositories.order_template_repository.bangkok_month", return_value=(2026, 12)):
            self.assertTrue(self.repo.set_manual_source("A", "market", "admin"))
        self.assertIn("INSERT INTO material_order_manual_sources", self.repo._execute.call_args_list[0].args[0])
        self.assertEqual(self.repo._execute.call_args_list[-1].args[1], (2026, 12))
        self.repo._execute.reset_mock()
        self.repo._one = MagicMock(return_value={"found": 1})
        self.assertFalse(self.repo.set_manual_source("A", "ck", "admin"))
        self.repo._execute.assert_not_called()
        self.repo._one = MagicMock(side_effect=[None, None])
        self.assertFalse(self.repo.set_manual_source("unknown", "ck", "admin"))

    def test_assign_sources_is_all_or_nothing_with_one_monthly_refresh(self):
        templates = [{"material_code": "A", "orderfrom": "ck"}, {"material_code": "A", "orderfrom": "store"}]
        documents = [{"material_code": "B", "material_name": "Rice", "material_unit": "kg"}]
        self.repo._all = MagicMock(side_effect=[templates, documents])
        with self.assertRaises(SourceAssignmentError) as exc:
            self.repo.assign_sources([("A", "market"), ("B", "ck"), ("C", "ck")], "admin")
        self.assertEqual(set(exc.exception.errors), {"A", "C"})
        self.repo._execute.assert_not_called()

        self.repo._all = MagicMock(side_effect=[templates, documents])
        self.repo.upsert_monthly = MagicMock()
        self.assertEqual(self.repo.assign_sources([("A", "store"), ("B", "supplier")], "admin"), 2)
        statements = [call.args for call in self.repo._execute.call_args_list]
        self.assertIn("INSERT INTO material_order_sources", statements[0][0])
        self.assertEqual(statements[0][1], ("A", "store", "admin"))
        self.assertIn("INSERT INTO material_order_manual_sources", statements[1][0])
        self.assertEqual(statements[1][1], ("B", "Rice", "kg", "supplier", "admin"))
        self.repo.upsert_monthly.assert_called_once_with()

    def test_unresolved_documents_use_current_year_and_filter_only_carry_forward_by_template(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE document_transactions "
                   "(document_date, material_code, material_name, material_unit, document_type, branch)")
        db.execute("CREATE TABLE sources (material_code, orderfrom, orderfrom_options, orderfrom_count)")
        db.execute("CREATE TABLE ending_template (template_date, department_template, material_code)")
        db.execute("INSERT INTO sources VALUES ('resolved', 'ck', 'ck', 1)")
        carry = TransactionRepository.CARRY_FORWARD_DOCUMENT_TYPE
        db.executemany("INSERT INTO document_transactions VALUES (?, ?, 'Material', 'kg', ?, ?)", [
            ("2025-12-31", "old", "receipt", "Silom"),
            ("2026-01-01", "ck-carry", carry, "Central Kitchen"),
            ("2026-01-01", "wrong-dept", carry, "Central Kitchen"),
            ("2026-01-01", "wrong-month", carry, "Silom"),
            ("2026-01-01", "missing", carry, "Silom"),
            ("2026-02-01", "branch-carry", carry, "Silom"),
            ("2026-12-31", "receipt", "receipt", "Silom"),
            ("2027-01-01", "next", "receipt", "Silom"),
            ("2026-06-01", "resolved", "receipt", "Silom"),
        ])
        db.executemany("INSERT INTO ending_template VALUES (?, ?, ?)", [
            ("2025-12-31", "ck", "ck-carry"),
            ("2025-12-31", "branch", "wrong-dept"),
            ("2026-01-01", "branch", "wrong-month"),
            ("2026-01-01", "branch", "branch-carry"),
            ("2026-01-20", "branch", "branch-carry"),
        ])

        def all_rows(sql, params):
            # Adapt only MySQL date arithmetic; exercise the repository's filters and joins.
            sql = sql.replace("LAST_DAY(d.document_date - INTERVAL 2 MONTH) + INTERVAL 1 DAY",
                              "date(d.document_date, 'start of month', '-1 month')")
            sql = sql.replace("LAST_DAY(d.document_date - INTERVAL 1 MONTH) + INTERVAL 1 DAY",
                              "date(d.document_date, 'start of month')")
            start, end, *filters = params
            return db.execute(sql.replace("%s", "?"), (start.isoformat(), end.isoformat(), *filters)).fetchall()

        self.repo._all = all_rows
        with patch("app.repositories.order_template_repository.bangkok_month", return_value=(2026, 12)), \
                patch("app.repositories.order_template_repository.MATERIAL_ORDER_FROM_SQL", "SELECT * FROM sources"):
            self.assertEqual([row["material_code"] for row in self.repo.unresolved_document_materials()],
                             ["branch-carry", "ck-carry", "receipt"])

    def test_deleting_manual_source_clears_only_current_month_before_refresh(self):
        with patch("app.repositories.order_template_repository.bangkok_month", return_value=(2026, 12)):
            self.assertTrue(self.repo.delete_manual_source("A"))
        self.assertEqual(self.repo._execute.call_args_list[1].args[1], (2026, 12, "A"))
        self.assertIn("orderfrom_status = 'MANUAL'", self.repo._execute.call_args_list[1].args[0])
        self.assertEqual(self.repo._execute.call_args_list[2].args[1], (2026, 12))

    def test_job_upserts_month_even_when_nothing_scraped(self):
        from app.jobs import pos_order_template_job as job

        repo = MagicMock()
        repo.upsert_monthly.return_value = 0
        with patch("app.repositories.recipe_repository.open_connection", MagicMock()), \
                patch("app.repositories.order_template_repository.OrderTemplateRepository", lambda _: repo):
            self.assertEqual(job.save_templates({}), {})
        repo.transaction.assert_called_once()
        repo.upsert_monthly.assert_called_once_with()


class OrderTemplateJobCliTests(unittest.TestCase):
    def test_cli_passes_options_and_exits_non_zero_on_failure(self):
        from app.jobs import pos_order_template_job as job

        with patch.object(job, "main", AsyncMock()) as main:
            job.cli(["--template", "weekly", "--template", "ck", "--template", "ck", "--concurrency", "2", "--dry-run"])
        main.assert_awaited_once_with(headless=True, template_types=["weekly", "ck"], max_concurrency=2, dry_run=True)
        with patch.object(job, "main", AsyncMock()) as main:
            job.cli([])
        main.assert_awaited_once_with(headless=True, template_types=None, max_concurrency=4, dry_run=False)
        with patch.object(job, "main", AsyncMock(side_effect=RuntimeError("POS down"))), \
                self.assertRaises(SystemExit) as exited:
            job.cli([])
        self.assertEqual(exited.exception.code, 1)
        with patch("sys.stderr"), self.assertRaises(SystemExit) as exited:
            job.cli(["--template", "supplier"])
        self.assertEqual(exited.exception.code, 2)


class OrderTemplateApiTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        environment = patch.dict(os.environ, {"PORTAL_AUTH_DB": str(Path(folder.name) / "auth.sqlite3"),
                                              "PORTAL_COOKIE_SECURE": "false"})
        environment.start()
        self.addCleanup(environment.stop)
        self.password = "test-password-only-123"
        save_user("admin", self.password, True, [])
        save_user("viewer", self.password, False, ["food_cost.view", "recipes.view"])
        self.repo = MagicMock()
        self.ingredients = MagicMock()
        for target, value in (("open_connection", MagicMock()), ("OrderTemplateRepository", lambda _: self.repo),
                              ("_ingredients", lambda: self.ingredients)):
            patcher = patch(f"app.order_template_api.{target}", value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def login(self, username):
        response = self.client.post("/api/v1/auth/login", json={"username": username, "password": self.password},
                                    headers={"X-Portal-Request": "1"})
        self.assertEqual(response.status_code, 200, response.text)
        return {"X-Portal-Request": "1", "X-CSRF-Token": response.json()["csrf_token"]}

    def test_admin_only(self):
        headers = self.login("viewer")
        self.assertEqual(self.client.get("/api/v1/order-templates").status_code, 403)
        response = self.client.post("/api/v1/order-templates/supplier", headers=headers,
                                    json={"items": [{"material_code": "A"}]})
        self.assertEqual(response.status_code, 403)
        self.repo.save_supplier_items.assert_not_called()
        self.assertEqual(self.client.get("/api/v1/order-templates/unresolved").status_code, 403)
        self.assertEqual(self.client.put("/api/v1/order-templates/manual-sources/A", headers=headers,
                                         json={"orderfrom": "ck"}).status_code, 403)

    def test_supplier_bulk_save_rejects_duplicates_and_saves_all(self):
        headers = self.login("admin")
        response = self.client.post("/api/v1/order-templates/supplier", headers=headers,
                                    json={"items": [{"material_code": "A"}, {"material_code": " A "}]})
        self.assertEqual(response.status_code, 422)
        self.repo.save_supplier_items.return_value = {"added": 2, "updated": 0}
        response = self.client.post("/api/v1/order-templates/supplier", headers=headers, json={"items": [
            {"material_code": " A ", "material_name": "Milk", "material_unit": "L"}, {"material_code": "B"}]})
        self.assertEqual(response.status_code, 200, response.text)
        items, username = self.repo.save_supplier_items.call_args.args
        self.assertEqual(items, [
            {"material_code": "A", "material_name": "Milk", "material_unit": "L", "note": None},
            {"material_code": "B", "material_name": None, "material_unit": None, "note": None}])
        self.assertEqual(username, "admin")

    def test_source_must_be_a_template_of_the_material(self):
        headers = self.login("admin")
        self.assertEqual(self.client.put("/api/v1/order-templates/sources/A", headers=headers,
                                         json={"orderfrom": "other"}).status_code, 422)
        self.repo.set_source.return_value = False
        self.assertEqual(self.client.put("/api/v1/order-templates/sources/A", headers=headers,
                                         json={"orderfrom": "ck"}).status_code, 422)
        self.repo.set_source.return_value = True
        response = self.client.put("/api/v1/order-templates/sources/A", headers=headers, json={"orderfrom": "market"})
        self.assertEqual(response.status_code, 200, response.text)
        self.repo.set_source.assert_called_with("A", "market", "admin")

    def test_admin_can_assign_and_remove_manual_document_source(self):
        headers = self.login("admin")
        self.repo.unresolved_document_materials.return_value = [{"material_code": "A", "orderfrom_count": 0}]
        self.assertEqual(self.client.get("/api/v1/order-templates/unresolved").json()["items"][0]["material_code"], "A")
        self.repo.set_manual_source.return_value = True
        response = self.client.put("/api/v1/order-templates/manual-sources/A", headers=headers,
                                   json={"orderfrom": "ck"})
        self.assertEqual(response.status_code, 200)
        self.repo.set_manual_source.assert_called_once_with("A", "ck", "admin")
        self.assertEqual(self.client.put("/api/v1/order-templates/manual-sources/A", headers=headers,
                                         json={"orderfrom": "other"}).status_code, 422)
        self.repo.delete_manual_source.return_value = True
        self.assertEqual(self.client.delete("/api/v1/order-templates/manual-sources/A", headers=headers).status_code, 204)

    def test_batch_assign_reports_invalid_items(self):
        headers = self.login("admin")
        url = "/api/v1/order-templates/unresolved/assign"
        self.assertEqual(self.client.post(url, headers=headers, json={"items": [
            {"material_code": "A", "orderfrom": "ck"}, {"material_code": " A", "orderfrom": "store"}]}).status_code, 422)
        self.repo.assign_sources.side_effect = SourceAssignmentError({"A": "ไม่อยู่ใน Template ck"})
        response = self.client.post(url, headers=headers, json={"items": [{"material_code": "A", "orderfrom": "ck"}]})
        self.assertEqual((response.status_code, response.json()["detail"]), (422, ["A: ไม่อยู่ใน Template ck"]))
        self.repo.assign_sources.side_effect = None
        self.repo.assign_sources.return_value = 2
        response = self.client.post(url, headers=headers, json={"items": [
            {"material_code": "A", "orderfrom": "ck"}, {"material_code": "B", "orderfrom": "supplier"}]})
        self.assertEqual(response.json(), {"saved": 2})
        self.repo.assign_sources.assert_called_with([("A", "ck"), ("B", "supplier")], "admin")

    def test_template_round_trip_validates_against_unresolved_materials(self):
        headers = self.login("admin")
        self.repo.unresolved_document_materials.return_value = [
            {"material_code": "0012", "material_name": "Crab", "material_unit": "kg",
             "orderfrom_count": 2, "orderfrom_options": "ck,store"},
            {"material_code": "B", "material_name": "Rice", "material_unit": "kg",
             "orderfrom_count": 0, "orderfrom_options": None},
        ]
        response = self.client.get("/api/v1/order-templates/unresolved/template.xlsx")
        self.assertEqual(response.status_code, 200)
        workbook = load_workbook(BytesIO(response.content))
        sheet = workbook["order_from"]
        self.assertEqual([cell.value for cell in sheet[2]], ["0012", "Crab", "kg", "ck,store", None])
        for row, value in ((2, "market"), (3, "Supplier")):
            sheet.cell(row, 5).value = value
        sheet.append(["Z", None, None, None, "ck"])
        sheet.append(["B", None, None, None, "boat"])
        sheet.append(["Q", None, None, None, None])
        output = BytesIO()
        workbook.save(output)
        response = self.client.post("/api/v1/order-templates/unresolved/import", headers=headers,
                                    files={"file": ("t.xlsx", output.getvalue())})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual((result["valid"], result["invalid"]), (0, 4))
        errors = {(row["row"], row["material_code"]): row["errors"] for row in result["items"]}
        self.assertIn("ck, store", errors[(2, "0012")][0])
        self.assertIn("ซ้ำ", errors[(3, "B")][0])
        self.assertIn("ไม่อยู่ในรายการ", errors[(4, "Z")][0])
        self.assertTrue(any("orderfrom" in error for error in errors[(5, "B")]))
        sheet.delete_rows(3, 3)
        sheet.cell(2, 5).value = "store"
        output = BytesIO()
        workbook.save(output)
        result = self.client.post("/api/v1/order-templates/unresolved/import", headers=headers,
                                  files={"file": ("t.xlsx", output.getvalue())}).json()
        self.assertEqual(result["items"], [{"row": 2, "material_code": "0012", "orderfrom": "store", "errors": [],
                                            "material_name": "Crab", "material_unit": "kg"}])
        self.repo.assign_sources.assert_not_called()

    def test_lookup_falls_back_to_ingredient_master_base_unit_name(self):
        self.login("admin")
        self.repo.known_material.return_value = None
        self.ingredients.find_ingredients.return_value = {"A": {
            "code": "A", "name": "Milk", "baseUnit": "ml", "units": [{"code": "ml", "name": "มิลลิลิตร"}]}}
        response = self.client.get("/api/v1/order-templates/lookup", params={"code": " A "})
        self.assertEqual(response.json(), {"material_name": "Milk", "material_unit": "มิลลิลิตร"})
        self.repo.known_material.return_value = {"material_name": "Milk POS", "material_unit": "ขวด"}
        response = self.client.get("/api/v1/order-templates/lookup", params={"code": "A"})
        self.assertEqual(response.json(), {"material_name": "Milk POS", "material_unit": "ขวด"})

    def test_power_query_endpoint_requires_sales_api_key(self):
        repo = MagicMock()
        repo.materials.return_value = [{"material_code": "A", "orderfrom": "ck", "selected_at": None}]
        with patch.dict(os.environ, {"SALES_API_KEY": "sales-key"}), \
                patch("app.repositories.recipe_repository.open_connection", MagicMock()), \
                patch("app.repositories.order_template_repository.OrderTemplateRepository", lambda _: repo):
            self.assertEqual(self.client.get("/api/v1/material-order-from").status_code, 401)
            response = self.client.get("/api/v1/material-order-from", headers={"X-API-Key": "sales-key"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), [{"material_code": "A", "orderfrom": "ck", "selected_at": None}])

    def test_monthly_power_query_endpoint(self):
        from datetime import datetime

        repo = MagicMock()
        stamp = datetime(2026, 12, 1, 3, 0)
        repo.monthly.return_value = [{"year": 2026, "month": 11, "material_code": "A", "orderfrom": "store",
                                      "first_seen_at": stamp, "updated_at": stamp}]
        with patch.dict(os.environ, {"SALES_API_KEY": "sales-key"}), \
                patch("app.repositories.recipe_repository.open_connection", MagicMock()), \
                patch("app.repositories.order_template_repository.OrderTemplateRepository", lambda _: repo):
            self.assertEqual(self.client.get("/api/v1/material-order-from/monthly?year=2026").status_code, 401)
            response = self.client.get("/api/v1/material-order-from/monthly", params={"year": 2026, "month": 11},
                                       headers={"X-API-Key": "sales-key"})
        self.assertEqual(response.status_code, 200, response.text)
        repo.monthly.assert_called_once_with(2026, 11)
        self.assertEqual(response.json()[0]["updated_at"], "2026-12-01T03:00:00")


if __name__ == "__main__":
    unittest.main()
