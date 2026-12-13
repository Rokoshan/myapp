import unittest
from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock

from app.repositories.stockonly_repository import StockOnlyRepository


class StockOnlyRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.client = MagicMock()
        self.connection = self.client.get_connection.return_value.__enter__.return_value
        self.cursor = self.connection.cursor.return_value
        self.cursor.rowcount = 1
        self.cursor.fetchone.side_effect = [{"row_count": 0}, None]
        self.repository = StockOnlyRepository(self.client)
        self.day = date(2026, 12, 1)
        self.record = {
            "payment_type": "Cash", "productgroup": "Food", "productdept": "Rice",
            "product_code": "P001", "product_name": "Rice", "quantity": "2",
            "unit_price": "1,200.00", "total_price": "2,400.00",
        }

    def test_saves_all_lines_and_completion_in_one_transaction(self):
        self.assertTrue(self.repository.save_day("2", self.day, [self.record, self.record]))
        values = self.cursor.executemany.call_args.args[1]
        self.assertEqual(values[0], (
            "Cash", "Food", "Rice", self.day, "2", 1, "P001", "Rice",
            2, Decimal("1200.00"), Decimal("2400.00"),
        ))
        self.assertEqual(values[1][5], 2)
        self.connection.commit.assert_called_once()
        self.connection.rollback.assert_not_called()

    def test_empty_day_is_completed_without_product_rows(self):
        self.assertTrue(self.repository.save_day("2", self.day, []))
        self.cursor.executemany.assert_not_called()
        self.assertEqual(self.cursor.execute.call_args.args[1], (0, "2", self.day))
        self.connection.commit.assert_called_once()

    def test_existing_status_or_legacy_rows_are_not_duplicated(self):
        for created, existing in [(0, None), (1, {"1": 1})]:
            with self.subTest(created=created):
                self.cursor.rowcount = created
                self.cursor.fetchone.side_effect = [{"row_count": 0}, existing]
                self.assertFalse(self.repository.save_day("2", self.day, [self.record]))
        self.cursor.executemany.assert_not_called()
        self.connection.commit.assert_not_called()

    def test_insert_failure_rolls_back_completion_and_products(self):
        self.cursor.executemany.side_effect = RuntimeError("insert failed")
        with self.assertRaisesRegex(RuntimeError, "insert failed"):
            self.repository.save_day("2", self.day, [self.record])
        self.connection.rollback.assert_called_once()
        self.connection.commit.assert_not_called()
        self.cursor.close.assert_called_once()

    def test_invalid_numbers_do_not_start_transaction(self):
        for field, value in [("quantity", "1.5"), ("unit_price", "-"), ("total_price", "NaN")]:
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    self.repository.save_day("2", self.day, [{**self.record, field: value}])
        self.client.get_connection.assert_not_called()

    def test_imported_dates_include_empty_status_days(self):
        cursor = self.client.get_cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [{"document_date": self.day}]
        self.assertEqual(self.repository.imported_dates("2", self.day, self.day), {self.day})
        self.assertIn("UNION SELECT document_date FROM stock_only_import_status", cursor.execute.call_args.args[0])
