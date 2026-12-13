"""Persistence and completed branch-day tracking for stock-only reports."""

import logging
from datetime import date
from decimal import Decimal, InvalidOperation

from app.db import mysql_client

logger = logging.getLogger(__name__)

CREATE_STATUS_TABLE = """
CREATE TABLE IF NOT EXISTS stock_only_import_status (
    branch_key VARCHAR(2) NOT NULL,
    document_date DATE NOT NULL,
    row_count INT UNSIGNED NOT NULL DEFAULT 0,
    completed_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (branch_key, document_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
"""


class StockOnlyRepository:
    def __init__(self, client=mysql_client):
        self.client = client

    def ensure_table(self) -> None:
        with self.client.get_cursor() as cursor:
            cursor.execute(CREATE_STATUS_TABLE)

    def imported_dates(self, branch_key: str, start: date, end: date) -> set[date]:
        with self.client.get_cursor() as cursor:
            cursor.execute(
                "SELECT DISTINCT document_date FROM stock_only "
                "WHERE branch_key = %s AND document_date BETWEEN %s AND %s "
                "UNION SELECT document_date FROM stock_only_import_status "
                "WHERE branch_key = %s AND document_date BETWEEN %s AND %s",
                (branch_key, start, end, branch_key, start, end),
            )
            return {row["document_date"] for row in cursor.fetchall()}

    @staticmethod
    def _number(value: str, field: str) -> Decimal:
        try:
            number = Decimal(value.strip().replace(",", ""))
        except InvalidOperation as exc:
            raise ValueError(f"Invalid stock-only {field}: {value!r}") from exc
        if not number.is_finite():
            raise ValueError(f"Invalid stock-only {field}: {value!r}")
        return number

    def save_day(self, branch_key: str, document_date: date, records: list[dict]) -> bool:
        """Save a complete report once, including an empty report; return False if already imported."""
        values = []
        for line_no, record in enumerate(records, 1):
            qty = self._number(record["quantity"], "quantity")
            if qty != qty.to_integral_value():
                raise ValueError(f"Stock-only quantity must be an integer: {qty}")
            values.append((
                record["payment_type"], record["productgroup"], record["productdept"],
                document_date, branch_key, line_no, record["product_code"], record["product_name"],
                int(qty), self._number(record["unit_price"], "unit_price"),
                self._number(record["total_price"], "total_price"),
            ))
        with self.client.get_connection() as connection:
            cursor = connection.cursor(dictionary=True)
            try:
                connection.start_transaction()
                cursor.execute(
                    "INSERT INTO stock_only_import_status (branch_key, document_date) VALUES (%s, %s) "
                    "ON DUPLICATE KEY UPDATE branch_key = branch_key",
                    (branch_key, document_date),
                )
                created = cursor.rowcount == 1
                cursor.execute(
                    "SELECT row_count FROM stock_only_import_status "
                    "WHERE branch_key = %s AND document_date = %s FOR UPDATE",
                    (branch_key, document_date),
                )
                cursor.fetchone()
                cursor.execute(
                    "SELECT 1 FROM stock_only WHERE branch_key = %s AND document_date = %s LIMIT 1",
                    (branch_key, document_date),
                )
                if not created or cursor.fetchone() is not None:
                    connection.rollback()
                    return False
                if values:
                    cursor.executemany(
                        "INSERT INTO stock_only (payment_type, product_group, product_dept, document_date, "
                        "branch_key, line_no, product_code, product_name, qty, price, total_price) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                        values,
                    )
                cursor.execute(
                    "UPDATE stock_only_import_status SET row_count = %s, completed_at = CURRENT_TIMESTAMP(6) "
                    "WHERE branch_key = %s AND document_date = %s",
                    (len(values), branch_key, document_date),
                )
                connection.commit()
                return True
            except Exception:
                connection.rollback()
                logger.exception("Stock-only save failed branch=%s date=%s", branch_key, document_date)
                raise
            finally:
                cursor.close()
