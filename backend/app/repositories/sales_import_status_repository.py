"""sales_import_status: completeness state of each branch-day of POS sales (see app/services/sales_completeness.py)."""

from datetime import date

from app.db import mysql_client

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS sales_import_status (
    branch_key VARCHAR(3) NOT NULL,
    sale_date DATE NOT NULL,
    bill_count INT UNSIGNED NOT NULL,
    expected_count DECIMAL(10,1) NULL,
    status ENUM('complete', 'suspect', 'final') NOT NULL,
    attempts SMALLINT UNSIGNED NOT NULL DEFAULT 0,
    first_checked_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_checked_at DATETIME NOT NULL,
    PRIMARY KEY (branch_key, sale_date),
    KEY ix_sales_import_status_status (status, sale_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""


class SalesImportStatusRepository:
    _table_ready = False

    def __init__(self, client=mysql_client):
        self.client = client

    def ensure_table(self) -> None:
        if SalesImportStatusRepository._table_ready:
            return
        with self.client.get_cursor() as cursor:
            cursor.execute(CREATE_TABLE)
        SalesImportStatusRepository._table_ready = True

    def statuses(self, branch_key: str, start: date, end: date) -> dict[date, dict]:
        """Status rows of a branch with start <= sale_date <= end."""
        self.ensure_table()
        with self.client.get_cursor() as cursor:
            cursor.execute(
                "SELECT branch_key, sale_date, bill_count, expected_count, status, attempts, last_checked_at "
                "FROM sales_import_status WHERE branch_key = %s AND sale_date BETWEEN %s AND %s",
                (branch_key, start, end))
            return {row['sale_date']: row for row in cursor.fetchall()}

    def suspect_days(self, before: date, since: date) -> dict[str, list[date]]:
        """branch_key -> suspect sale dates with since <= sale_date < before."""
        self.ensure_table()
        with self.client.get_cursor() as cursor:
            cursor.execute(
                "SELECT branch_key, sale_date FROM sales_import_status "
                "WHERE status = 'suspect' AND sale_date >= %s AND sale_date < %s", (since, before))
            result: dict[str, list[date]] = {}
            for row in cursor.fetchall():
                result.setdefault(str(row['branch_key']), []).append(row['sale_date'])
            return result

    def bill_counts(self, branch_key: str, start: date, end: date) -> dict[date, int]:
        """Bills per day of a branch with start <= bill_date <= end (days without bills are absent)."""
        with self.client.get_cursor() as cursor:
            cursor.execute(
                "SELECT bill_date, COUNT(*) AS bills FROM sales_bill "
                "WHERE branch_key = %s AND bill_date BETWEEN %s AND %s GROUP BY bill_date",
                (branch_key, start, end))
            return {row['bill_date']: int(row['bills']) for row in cursor.fetchall()}

    def save(self, rows: list[dict]) -> None:
        if not rows:
            return
        self.ensure_table()
        with self.client.get_cursor() as cursor:
            cursor.executemany(
                "INSERT INTO sales_import_status "
                "(branch_key, sale_date, bill_count, expected_count, status, attempts, last_checked_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) ON DUPLICATE KEY UPDATE "
                "bill_count = VALUES(bill_count), expected_count = VALUES(expected_count), status = VALUES(status), "
                "attempts = VALUES(attempts), last_checked_at = VALUES(last_checked_at)",
                [(r['branch_key'], r['sale_date'], r['bill_count'], r['expected_count'], r['status'], r['attempts'],
                  r['last_checked_at']) for r in rows])
