import unittest
from contextlib import nullcontext
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import MagicMock, patch

from fastapi import HTTPException

from app import waste_api as waste


DAY = date(2026, 12, 10)


class WastePricingTest(unittest.TestCase):
    def setUp(self):
        self.repo = MagicMock()
        self.ingredients = MagicMock()
        self.repo.order_materials.return_value = [
            {"material_code": "CRAB", "material_name": "Crab", "material_unit": "bag"},
        ]
        self.ingredients.find_ingredients.return_value = {"CRAB": {
            "baseUnit": "g", "units": [{"code": "bag", "factorToBase": "100"}],
        }}
        self.ingredients.get_price_history_by_codes.return_value = {"CRAB": [{
            "baseUnit": "g", "baseQuantity": "1000", "price": {"amount": "2817.50"},
            "effectiveAt": datetime(2026, 12, 9, 17),
        }]}

    def test_snapshot_uses_document_date_and_converts_order_unit(self):
        data = waste.WasteSave(document_date=DAY, lines=[{"material_code": "CRAB", "quantity": "1.5"}])
        with patch("app.waste_api._ingredients", return_value=self.ingredients):
            lines, total = waste._priced_lines(self.repo, "7", data)
        self.ingredients.get_price_history_by_codes.assert_called_once_with(["CRAB"], DAY)
        self.assertEqual(lines, [("CRAB", "Crab", "bag", Decimal("1.5"), Decimal("281.7500"),
                                  DAY, Decimal("422.63"))])
        self.assertEqual(total, Decimal("422.63"))

    def test_only_central_kitchen_can_select_material_outside_order_from(self):
        self.repo.order_materials.return_value = []
        quote = waste._quotes(self.repo, self.ingredients, "CK", ["CRAB"], DAY)["CRAB"]
        self.assertEqual((quote["material_unit"], quote["unit_price"]), ("g", Decimal("2.8175")))
        with self.assertRaises(HTTPException) as exc:
            waste._quotes(self.repo, self.ingredients, "7", ["CRAB"], DAY)
        self.assertEqual(exc.exception.status_code, 422)

    def test_line_unit_converts_price_and_rejects_unknown_unit(self):
        self.ingredients.find_ingredients.return_value["CRAB"]["units"].append(
            {"code": "btl", "name": "ขวด", "factorToBase": "250"})
        for unit, expected in (("g", ("g", Decimal("2.8175"), Decimal("2.82"))),
                               ("ขวด", ("ขวด", Decimal("704.3750"), Decimal("704.38")))):
            with self.subTest(unit=unit):
                data = waste.WasteSave(document_date=DAY,
                                       lines=[{"material_code": "CRAB", "quantity": "1", "unit": unit}])
                with patch("app.waste_api._ingredients", return_value=self.ingredients):
                    lines, total = waste._priced_lines(self.repo, "7", data)
                self.assertEqual((lines[0][2], lines[0][4], total), expected)
        data = waste.WasteSave(document_date=DAY, lines=[{"material_code": "CRAB", "quantity": "1", "unit": "box"}])
        with patch("app.waste_api._ingredients", return_value=self.ingredients), \
                self.assertRaises(HTTPException) as exc:
            waste._priced_lines(self.repo, "7", data)
        self.assertEqual(exc.exception.status_code, 422)

    def test_missing_price_does_not_become_zero(self):
        self.ingredients.get_price_history_by_codes.return_value = {}
        with self.assertRaises(HTTPException) as exc:
            waste._quotes(self.repo, self.ingredients, "7", ["CRAB"], DAY)
        self.assertEqual(exc.exception.status_code, 422)


class WasteLockTest(unittest.TestCase):
    def test_cancel_records_actor_and_rejects_cancelled_or_stale_documents(self):
        repo = MagicMock()
        repo.transaction.return_value = nullcontext()
        user = {"username": "chef"}
        with patch("app.waste_api.open_connection", MagicMock()), \
                patch("app.waste_api.WasteRepository", return_value=repo), \
                patch("app.waste_api._authorize"):
            for status, revision in (("CANCELLED", 2), ("CONFIRMED", 1)):
                with self.subTest(status=status, revision=revision):
                    repo.document.return_value = {"status": status, "revision": 2}
                    with self.assertRaises(HTTPException) as exc:
                        waste.cancel("7", 123, waste.WasteRevision(revision=revision), user)
                    self.assertEqual(exc.exception.status_code, 409)
            repo.cancel.assert_not_called()
            repo.document.return_value = {"status": "CONFIRMED", "revision": 2}
            repo.lines.return_value = []
            waste.cancel("7", 123, waste.WasteRevision(revision=2), user)
        repo.cancel.assert_called_once_with(123, "chef")

    def test_confirmed_and_stale_documents_cannot_be_edited(self):
        repo = MagicMock()
        for status, revision in (("CONFIRMED", 2), ("DRAFT", 1)):
            with self.subTest(status=status):
                repo.document.return_value = {"status": status, "revision": 2}
                with self.assertRaises(HTTPException) as exc:
                    waste._draft(repo, "7", 123, revision)
                self.assertEqual(exc.exception.status_code, 409)
                repo.document.assert_called_with("7", 123, lock=True)


class WasteRepositoryTest(unittest.TestCase):
    def test_order_materials_prepares_order_from_tables_first(self):
        from app.repositories.waste_repository import WasteRepository

        repo = WasteRepository(MagicMock())
        calls = []
        with patch.object(repo, "ensure_tables", side_effect=lambda: calls.append("ensure")), \
                patch.object(repo, "_all", side_effect=lambda *a: calls.append("query") or []):
            repo.order_materials(["CRAB"])
        self.assertEqual(calls, ["ensure", "query"])
