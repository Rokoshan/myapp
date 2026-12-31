"""Daily POS sales of the P&L report (pnl_sales_daily) and the sales_bill date index.

pnl_sales_daily holds per bill day and branch the sales excluding VAT per category (food/drink/dessert/service;
a bill's amount is split over categories by the price of its products, set components skipped), plus a DAY_MARKER
row for every summarised day that has bills. The POS import refreshes the days it writes in its own transaction
(app/repositories/transaction_repository.py); PnlReportRepository.sales sums the table per month and first
summarises the days that are missing (e.g. bills imported before this table existed).
"""

import threading
from collections.abc import Iterable
from datetime import date

from mysql.connector import Error as MySQLError

from app.repositories.set_menu_repository import COMPONENT_NAME_SQL

SALES_CATEGORY_SQL = (
    "CASE WHEN UPPER(p.product_code) LIKE 'BV%%' THEN 'drink' "
    "WHEN UPPER(p.product_code) LIKE 'DS%%' THEN 'dessert' ELSE 'food' END"
)
# Bill amount excluding VAT and service charge, as FoodCostRepository.monthly_net_sales_by_branch.
BILL_NET_SQL = (
    "CASE WHEN COALESCE(b.net_sales, 0) <> 0 AND b.sales_no_vat IS NOT NULL "
    "THEN (COALESCE(b.total_sales, 0) - COALESCE(b.discount, 0)) * b.sales_no_vat / b.net_sales "
    "ELSE COALESCE(b.total_sales, 0) - COALESCE(b.discount, 0) END"
)
SERVICE_NET_SQL = (
    "CASE WHEN COALESCE(b.net_sales, 0) <> 0 AND b.sales_no_vat IS NOT NULL "
    "THEN COALESCE(b.service_charge, 0) * b.sales_no_vat / b.net_sales ELSE COALESCE(b.service_charge, 0) END"
)
DAY_MARKER = "_day"
SALES_DATE_INDEX = "ix_sales_bill_date_branch"
DUPLICATE_KEY_NAME = 1061

CREATE_SQL = (
    "CREATE TABLE IF NOT EXISTS pnl_sales_daily ("
    "bill_date DATE NOT NULL, branch_key VARCHAR(3) NOT NULL, category VARCHAR(10) NOT NULL, "
    "amount DECIMAL(24,8) NOT NULL, "
    "updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP, "
    "PRIMARY KEY (bill_date, branch_key, category)"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
)
_COMPONENT = COMPONENT_NAME_SQL.format(column="p.product_name")
_DAY_BILLS = "b.branch_key = %s AND b.bill_date = %s"
# Rows are upserted so two sessions summarising the same day cannot fail on the primary key.
INSERT_CATEGORIES_SQL = (
    "INSERT INTO pnl_sales_daily (bill_date, branch_key, category, amount) SELECT * FROM ("
    "SELECT b.bill_date, b.branch_key, c.category, SUM(c.amount / t.amount * (" + BILL_NET_SQL + ")) AS amount "
    "FROM (SELECT p.bill_id, " + SALES_CATEGORY_SQL + " AS category, SUM(p.total_price) AS amount "
    "      FROM sales_bill_product p JOIN sales_bill b ON b.bill_id = p.bill_id "
    "      WHERE " + _DAY_BILLS + " AND NOT " + _COMPONENT + " GROUP BY p.bill_id, category) c "
    "JOIN (SELECT p.bill_id, SUM(p.total_price) AS amount FROM sales_bill_product p "
    "      JOIN sales_bill b ON b.bill_id = p.bill_id "
    "      WHERE " + _DAY_BILLS + " AND NOT " + _COMPONENT + " "
    "      GROUP BY p.bill_id HAVING SUM(p.total_price) <> 0) t ON t.bill_id = c.bill_id "
    "JOIN sales_bill b ON b.bill_id = c.bill_id "
    "GROUP BY b.bill_date, b.branch_key, c.category) AS s "
    "ON DUPLICATE KEY UPDATE amount = s.amount"
)
INSERT_SERVICE_SQL = (
    "INSERT INTO pnl_sales_daily (bill_date, branch_key, category, amount) SELECT * FROM ("
    "SELECT b.bill_date, b.branch_key, 'service', SUM(" + SERVICE_NET_SQL + ") AS amount FROM sales_bill b "
    "WHERE " + _DAY_BILLS + " GROUP BY b.bill_date, b.branch_key "
    "HAVING SUM(COALESCE(b.service_charge, 0)) <> 0) AS s "
    "ON DUPLICATE KEY UPDATE amount = s.amount"
)
INSERT_MARKER_SQL = (
    "INSERT INTO pnl_sales_daily (bill_date, branch_key, category, amount) "
    "SELECT %s, %s, %s, 0 FROM DUAL WHERE EXISTS (SELECT 1 FROM sales_bill b WHERE " + _DAY_BILLS + ") "
    "ON DUPLICATE KEY UPDATE amount = 0"
)

_ensured = False
_ensure_lock = threading.Lock()


def ensure_tables(connection) -> None:
    """Create pnl_sales_daily and the sales_bill (bill_date, branch_key) index once per process.
    DDL commits implicitly, so call this outside a transaction."""
    global _ensured
    if _ensured:
        return
    with _ensure_lock:
        if _ensured:
            return
        cursor = connection.cursor()
        try:
            cursor.execute(CREATE_SQL)
            cursor.execute(
                "SELECT COUNT(*) FROM information_schema.statistics WHERE table_schema = DATABASE() "
                "AND table_name = 'sales_bill' AND index_name = %s", (SALES_DATE_INDEX,))
            if not cursor.fetchone()[0]:
                try:
                    cursor.execute(f"ALTER TABLE sales_bill ADD INDEX {SALES_DATE_INDEX} (bill_date, branch_key)")
                except MySQLError as error:
                    if error.errno != DUPLICATE_KEY_NAME:  # another process added it first
                        raise
        finally:
            cursor.close()
        _ensured = True


def refresh_days(cursor, days: Iterable[tuple[str, date]]) -> None:
    """Recompute the (branch_key, bill_date) days from sales_bill; run inside the caller's transaction."""
    for branch_key, day in sorted(set(days)):
        cursor.execute("DELETE FROM pnl_sales_daily WHERE bill_date = %s AND branch_key = %s", (day, branch_key))
        cursor.execute(INSERT_CATEGORIES_SQL, (branch_key, day, branch_key, day))
        cursor.execute(INSERT_SERVICE_SQL, (branch_key, day))
        cursor.execute(INSERT_MARKER_SQL, (day, branch_key, DAY_MARKER, branch_key, day))
