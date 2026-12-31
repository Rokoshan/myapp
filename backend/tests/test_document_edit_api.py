import unittest
from contextlib import nullcontext
from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import document_edit_api as edits


def line(line_no, code, qty, cost):
    return {"document_no": "D1", "line_no": line_no, "document_date": date(2026, 10, 2), "invoice_ref": None,
            "document_ref": "R1", "document_type": "t", "material_code": code, "material_name": code + " name",
            "material_unit": "kg", "qty": Decimal(qty), "material_cost": Decimal(cost), "discount": Decimal("1"),
            "vat": Decimal("7"), "remark": "r", "from_branch": "Central Kitchen", "branch": "Terminal 21"}


def edit(*lines, branch="Silom"):
    return edits.DocumentEdit(document_date=date(2026, 11, 1), branch=branch, reason="fix", lines=list(lines))


class EditedLinesTest(unittest.TestCase):
    def setUp(self):
        self.current = [line(1, "A", "2", "10"), line(2, "B", "3", "20"), line(3, "C", "4", "30")]

    def test_keeps_reorders_adds_and_drops_lines(self):
        rows = edits._edited_lines(self.current, edit(
            edits.LineIn(line_no=3, qty="5", material_cost="31"),
            edits.LineIn(material_code="N", material_name="New", material_unit="g", qty="1.5", material_cost="2"),
            edits.LineIn(line_no=1, qty="2", material_cost="10"),
        ))
        self.assertEqual([(r["line_no"], r["material_code"], r["qty"], r["material_cost"]) for r in rows],
                         [(1, "C", Decimal("5"), Decimal("31")), (2, "N", Decimal("1.5"), Decimal("2")),
                          (3, "A", Decimal("2"), Decimal("10"))])
        self.assertTrue(all(r["document_date"] == date(2026, 11, 1) and r["branch"] == "Silom" for r in rows))
        self.assertEqual((rows[0]["discount"], rows[0]["vat"], rows[0]["material_name"]),
                         (Decimal("1"), Decimal("7"), "C name"))
        self.assertEqual((rows[1]["document_no"], rows[1]["document_ref"], rows[1]["from_branch"],
                          rows[1]["discount"], rows[1]["vat"]), ("D1", "R1", "Central Kitchen", None, None))
        self.assertEqual(self.current[0]["branch"], "Terminal 21")

    def test_rejects_unknown_duplicate_and_incomplete_lines(self):
        cases = {
            "unknown": [edits.LineIn(line_no=9, qty="1", material_cost="1")],
            "duplicate": [edits.LineIn(line_no=1, qty="1", material_cost="1"),
                          edits.LineIn(line_no=1, qty="2", material_cost="1")],
            "new without unit": [edits.LineIn(material_code="N", material_name="New", qty="1", material_cost="1")],
        }
        for label, lines in cases.items():
            with self.subTest(label), self.assertRaises(HTTPException) as caught:
                edits._edited_lines(self.current, edit(*lines))
            self.assertEqual(caught.exception.status_code, 422)


class SaveAndUndoTest(unittest.TestCase):
    def setUp(self):
        self.current = [line(1, "A", "2", "10")]
        self.repo = MagicMock()
        self.repo.transaction.return_value = nullcontext()
        self.repo.branches.return_value = ["Silom", "Terminal 21"]
        self.repo.lines.return_value = self.current
        self.user = {"username": "admin"}
        self.patches = [patch("app.document_edit_api.open_connection", MagicMock()),
                        patch("app.document_edit_api.DocumentOverrideRepository", return_value=self.repo)]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    def test_first_edit_stores_pos_lines_and_later_edits_keep_them(self):
        data = edit(edits.LineIn(line_no=1, qty="4", material_cost="10"))
        self.repo.override.return_value = None
        edits.save_document(self.user, "D1", data)
        self.repo.save_override.assert_called_once_with("D1", self.current, "fix", "admin")
        rows = self.repo.replace_lines.call_args.args[1]
        self.assertEqual(rows[0]["qty"], Decimal("4"))
        self.repo.add_history.assert_called_once_with("D1", "edit", "fix", self.current, rows, "admin")

        self.repo.reset_mock()
        self.repo.override.return_value = {"document_no": "D1", "original": [line(1, "A", "9", "9")]}
        edits.save_document(self.user, "D1", data)
        self.repo.save_override.assert_called_once_with("D1", None, "fix", "admin")

    def test_unknown_branch_and_document_change_nothing(self):
        with self.assertRaises(HTTPException) as caught:
            edits.save_document(self.user, "D1", edit(edits.LineIn(line_no=1, qty="1", material_cost="1"),
                                                      branch="Nowhere"))
        self.assertEqual(caught.exception.status_code, 422)
        self.repo.lines.return_value = []
        with self.assertRaises(HTTPException) as caught:
            edits.save_document(self.user, "D1", edit(edits.LineIn(line_no=1, qty="1", material_cost="1")))
        self.assertEqual(caught.exception.status_code, 404)
        self.repo.replace_lines.assert_not_called()
        self.repo.save_override.assert_not_called()

    def test_unit_change_must_be_an_ingredient_unit(self):
        ingredient = {"A": {"baseUnit": "g", "units": [{"code": "kg", "name": "kg", "factorToBase": 1000},
                                                       {"code": "pack", "name": "pack", "factorToBase": 250}]}}
        self.repo.override.return_value = None
        with patch("app.document_edit_api._ingredients", return_value=ingredient) as ingredients:
            edits.save_document(self.user, "D1", edit(edits.LineIn(line_no=1, material_unit="kg", qty="4",
                                                                   material_cost="10")))
            ingredients.assert_not_called()
            edits.save_document(self.user, "D1", edit(edits.LineIn(line_no=1, material_unit="pack", qty="4",
                                                                   material_cost="2.5")))
            self.assertEqual(self.repo.replace_lines.call_args.args[1][0]["material_unit"], "pack")
            self.repo.reset_mock()
            with self.assertRaises(HTTPException) as caught:
                edits.save_document(self.user, "D1", edit(edits.LineIn(line_no=1, material_unit="box", qty="1",
                                                                       material_cost="1")))
        self.assertEqual(caught.exception.status_code, 422)
        self.repo.replace_lines.assert_not_called()

    def test_units_lists_factors_and_price_list_unit_prices(self):
        ingredient = {"A": {"baseUnit": "g", "units": [{"code": "pack", "name": "pack", "factorToBase": 250}]}}
        history = {"A": [{"effectiveAt": "2026-10-01", "baseQuantity": 1000, "price": {"amount": 200}}]}
        with patch("app.document_edit_api._ingredients", return_value=ingredient), \
                patch("app.document_edit_api._price_history", return_value=history), \
                patch("app.document_edit_api._thai_date", return_value=date(2026, 10, 1)):
            body = edits.units({}, "A,Missing", date(2026, 11, 1))
        self.assertEqual(body["items"], {"A": [
            {"unit": "g", "code": "g", "factor": "1", "unit_price": "0.2"},
            {"unit": "pack", "code": "pack", "factor": "250", "unit_price": "50"}]})

    def test_undo_restores_pos_lines_and_unlocks(self):
        original = [line(1, "A", "9", "9"), line(2, "B", "1", "1")]
        self.repo.override.return_value = {"document_no": "D1", "original": original}
        self.assertEqual(edits.undo_document(self.user, "D1"), {"document_no": "D1", "lines": 2})
        self.repo.replace_lines.assert_called_once_with("D1", original)
        self.repo.delete_override.assert_called_once_with("D1")
        self.repo.add_history.assert_called_once_with("D1", "undo", None, self.current, original, "admin")

        self.repo.reset_mock()
        self.repo.override.return_value = None
        with self.assertRaises(HTTPException) as caught:
            edits.undo_document(self.user, "D1")
        self.assertEqual(caught.exception.status_code, 404)
        self.repo.replace_lines.assert_not_called()


class AdminOnlyTest(unittest.TestCase):
    def test_routes_require_admin(self):
        from app.api import app
        client = TestClient(app)
        with patch("app.document_edit_api.open_connection") as connect:
            for method, path in [("get", "/api/v1/document-edits?year=2026&month=10"),
                                 ("get", "/api/v1/document-edits/D1"),
                                 ("delete", "/api/v1/document-edits/D1")]:
                with self.subTest(path=path, method=method):
                    response = getattr(client, method)(path, headers={"X-Portal-Request": "1"})
                    self.assertIn(response.status_code, (401, 403))
        connect.assert_not_called()

    def test_document_numbers_with_slash_reach_the_routes(self):
        from app.api import app
        repo = MagicMock()
        repo.transaction.return_value = nullcontext()
        repo.lines.return_value = [line(1, "A", "2", "10")]
        repo.override.return_value = {"original": [line(1, "A", "2", "10")]}
        app.dependency_overrides[edits._admin] = lambda: {"username": "admin"}
        self.addCleanup(app.dependency_overrides.pop, edits._admin, None)
        client = TestClient(app)
        with patch("app.document_edit_api.open_connection", MagicMock()), \
                patch("app.document_edit_api.DocumentOverrideRepository", return_value=repo), \
                patch("app.api.clear_report_cache"):
            for method in ("get", "delete"):
                with self.subTest(method=method):
                    repo.lines.reset_mock()
                    response = getattr(client, method)("/api/v1/document-edits/001RT102569%2F000023",
                                                       headers={"X-Portal-Request": "1"})
                    self.assertEqual(response.status_code, 200, response.text)
                    repo.lines.assert_called_with("001RT102569/000023", **({"for_update": True} if method == "delete" else {}))


if __name__ == "__main__":
    unittest.main()
