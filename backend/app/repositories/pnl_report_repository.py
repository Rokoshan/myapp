"""MySQL queries for the branch P&L report (app/services/pnl_report.py)."""

from datetime import date, datetime, timedelta, timezone

from app.repositories import sales_summary
from app.repositories.ending_mockup_repository import CARRY_FORWARD, EndingMockupRepository
from app.repositories.pnl_equipment_repository import NET_SQL as EQUIPMENT_NET_SQL, PnlEquipmentRepository
from app.services.pnl_report import EQUIPMENT_GROUP

CENTRAL_KITCHEN = "Central Kitchen"
WASTE_CONFIRMED = "CONFIRMED"
# Category of a material code; must match app.services.pnl_report.stock_category.
STOCK_CATEGORY_SQL = (
    "CASE WHEN UPPER({column}) LIKE 'BV%%' THEN 'drink' "
    "WHEN UPPER({column}) LIKE 'DS%%' THEN 'dessert' "
    "WHEN UPPER(LEFT({column}, 4)) IN ('WHGU', 'WHMS', 'WHPK', 'WHUT') THEN 'supplies' ELSE 'food' END"
)
REPORT_CACHE_SQL = (
    "CREATE TABLE IF NOT EXISTS pnl_report_cache ("
    "report_year SMALLINT UNSIGNED NOT NULL PRIMARY KEY, payload LONGTEXT NOT NULL, "
    "generated_at DATETIME(6) NOT NULL"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
)
_report_cache_ready = False


class PnlReportRepository(PnlEquipmentRepository):
    def branches(self) -> list[dict]:
        """Selling branches (central kitchen excluded); key = branch_aliases 'dashboard' alias or branchkey."""
        return self._all(
            "SELECT s.branchkey, COALESCE(a.alias, s.branchkey) AS `key`, s.branch AS name_en, "
            "s.branch_thai AS name_th FROM shopinfo s "
            "LEFT JOIN branch_aliases a ON a.branchkey = s.branchkey AND a.source = 'dashboard' "
            "WHERE s.branchkey <> '1' ORDER BY CAST(s.branchkey AS UNSIGNED), s.branchkey")

    def lines(self, year: int) -> list[dict]:
        """pnl_lines of the year plus restaurant equipment records (source equipment, amount before VAT) and
        petty cash workbook lines (petty_cash_lines from app/jobs/petty_cash_job.py, cost_group = expense_type)."""
        self.ensure_equipment_table()
        rows = self._all(
            "SELECT source, MONTH(period_month) AS month, branchkey, line_type, cost_group, item, "
            "SUM(amount) AS amount FROM pnl_lines WHERE period_year = %s "
            "GROUP BY source, period_month, branchkey, line_type, cost_group, item", (year,))
        rows += self._all(
            "SELECT 'petty_cash' AS source, MONTH(period_month) AS month, branchkey, 'petty_cash' AS line_type, "
            "expense_type AS cost_group, item, SUM(amount) AS amount FROM petty_cash_lines "
            "WHERE period_month >= %s AND period_month < %s GROUP BY period_month, branchkey, expense_type, item",
            (date(year, 1, 1), date(year + 1, 1, 1)))
        return rows + self._all(
            "SELECT 'equipment' AS source, MONTH(entry_date) AS month, branchkey, 'record' AS line_type, "
            "%s AS cost_group, item_name AS item, "
            f"SUM({EQUIPMENT_NET_SQL}) AS amount FROM pnl_equipment_lines "
            "WHERE entry_date >= %s AND entry_date < %s GROUP BY month, branchkey, item_name",
            (EQUIPMENT_GROUP, date(year, 1, 1), date(year + 1, 1, 1)))

    def stock_only(self, year: int) -> list[dict]:
        """stock_only quantities per branch, month, payment_type and product (Comment rows skipped)."""
        return self._all(
            "SELECT branch_key AS branchkey, MONTH(document_date) AS month, payment_type, product_code, "
            "MAX(product_name) AS product_name, SUM(qty) AS quantity FROM stock_only "
            "WHERE document_date >= %s AND document_date < %s AND product_group <> 'Comment' "
            "GROUP BY branch_key, month, payment_type, product_code",
            (date(year, 1, 1), date(year + 1, 1, 1)))

    def waste(self, year: int) -> list[dict]:
        """Confirmed Waste documents (Records) of the selling branches per month and material category."""
        category = STOCK_CATEGORY_SQL.format(column="l.material_code")
        return self._all(
            f"SELECT d.branch_code AS branchkey, MONTH(d.document_date) AS month, {category} AS category, "
            "SUM(l.amount) AS amount FROM waste_documents d JOIN waste_lines l ON l.document_id = d.id "
            "WHERE d.status = %s AND d.document_date >= %s AND d.document_date < %s "
            "GROUP BY d.branch_code, month, category",
            (WASTE_CONFIRMED, date(year, 1, 1), date(year + 1, 1, 1)))

    def waste_lines(self, year: int, month: int, branchkey: str) -> list[dict]:
        """Lines of the branch's confirmed Waste documents of one month."""
        start = date(year, month, 1)
        return self._all(
            "SELECT d.document_no, l.material_code, l.material_name, l.material_unit, l.quantity, l.amount "
            "FROM waste_documents d JOIN waste_lines l ON l.document_id = d.id "
            "WHERE d.status = %s AND d.branch_code = %s AND d.document_date >= %s AND d.document_date < %s "
            "ORDER BY d.document_date, d.document_no, l.line_no",
            (WASTE_CONFIRMED, branchkey, start, date(year + (month == 12), month % 12 + 1, 1)))

    def sales(self, year: int) -> list[dict]:
        """Sales excluding VAT per branch, month and category (food/drink/dessert/service). A bill's amount
        is split over categories by the price of its products; set components (name ending **) are skipped.
        Read from the daily summary pnl_sales_daily (app/repositories/sales_summary.py)."""
        start, end = date(year, 1, 1), date(year + 1, 1, 1)
        self.sync_sales_days(start, end)
        return self._all(
            "SELECT branch_key AS branchkey, MONTH(bill_date) AS month, category, SUM(amount) AS amount "
            "FROM pnl_sales_daily WHERE bill_date >= %s AND bill_date < %s AND category <> %s "
            "GROUP BY branch_key, month, category", (start, end, sales_summary.DAY_MARKER))

    def sync_sales_days(self, start: date, end: date) -> int:
        """Summarise bill days in [start, end) missing from pnl_sales_daily and drop days without bills;
        returns the number of days refreshed."""
        if self.connection.in_transaction:
            self.connection.rollback()
        sales_summary.ensure_tables(self.connection)
        bills = {(row["branch_key"], row["bill_date"]) for row in self._all(
            "SELECT DISTINCT branch_key, bill_date FROM sales_bill WHERE bill_date >= %s AND bill_date < %s",
            (start, end))}
        summarised = {(row["branch_key"], row["bill_date"]) for row in self._all(
            "SELECT branch_key, bill_date FROM pnl_sales_daily "
            "WHERE bill_date >= %s AND bill_date < %s AND category = %s", (start, end, sales_summary.DAY_MARKER))}
        stale = bills ^ summarised
        if not stale:
            return 0
        if self.connection.in_transaction:
            self.connection.rollback()
        self.connection.start_transaction(isolation_level="READ COMMITTED")
        cursor = self.connection.cursor()
        try:
            sales_summary.refresh_days(cursor, stale)
            self.connection.commit()
        except BaseException:
            self.connection.rollback()
            raise
        finally:
            cursor.close()
        return len(stale)

    # --- stored report (pnl_report_cache) ---------------------------------------------------------

    def ensure_report_cache(self) -> None:
        global _report_cache_ready
        if not _report_cache_ready:
            self._execute(REPORT_CACHE_SQL)
            _report_cache_ready = True

    def report_cache_stamp(self, year: int) -> dict | None:
        """generated_at (UTC) and age_seconds of the stored report of the year."""
        self.ensure_report_cache()
        return self._one(
            "SELECT generated_at, TIMESTAMPDIFF(SECOND, generated_at, UTC_TIMESTAMP(6)) AS age_seconds "
            "FROM pnl_report_cache WHERE report_year = %s", (year,))

    def report_cache_payload(self, year: int) -> str | None:
        row = self._one("SELECT payload FROM pnl_report_cache WHERE report_year = %s", (year,))
        return row["payload"] if row else None

    def save_report_cache(self, year: int, payload: str, generated_at: datetime) -> None:
        self.ensure_report_cache()
        with self.transaction():
            self._execute(
                "INSERT INTO pnl_report_cache (report_year, payload, generated_at) VALUES (%s, %s, %s) "
                "ON DUPLICATE KEY UPDATE payload = VALUES(payload), generated_at = VALUES(generated_at)",
                (year, payload, generated_at.astimezone(timezone.utc).replace(tzinfo=None)))

    def clear_report_cache(self) -> None:
        self.ensure_report_cache()
        with self.transaction():
            self._execute("DELETE FROM pnl_report_cache")

    def sales_last_day(self, year: int) -> dict[int, int]:
        """Last bill day of each month of the year that has POS bills."""
        rows = self._all("SELECT MONTH(bill_date) AS month, DAY(MAX(bill_date)) AS day FROM sales_bill "
                         "WHERE bill_date >= %s AND bill_date < %s GROUP BY month",
                         (date(year, 1, 1), date(year + 1, 1, 1)))
        return {row["month"]: row["day"] for row in rows}

    def stock(self, year: int) -> tuple[list[dict], set[int]]:
        """Opening/closing carry-forward value and receipts of the branches per month and category, and the
        months (1-13; 13 = 1 Jan next year) whose carry-forward has a value. Receipts are direct and purchase
        receipts of the branch plus transfers received (from the central kitchen or another branch), less
        transfers sent to other branches (เอกสารโอนย้ายสินค้า of the sending branch, as a negative receipt)."""
        EndingMockupRepository(self.connection).ensure_tables()
        days = [date(year, m, 1) for m in range(1, 13)] + [date(year + 1, 1, 1)]
        marks = ", ".join(["%s"] * len(days))
        carry = self._all(
            f"SELECT s.branchkey, d.document_date, {STOCK_CATEGORY_SQL.format(column="d.material_code")} AS category, "
            "SUM(d.qty * COALESCE(d.material_cost, 0)) AS amount, 'actual' AS source FROM document_transactions d "
            "JOIN shopinfo s ON s.branch = d.branch "
            f"WHERE d.document_type = %s AND d.document_date IN ({marks}) AND d.branch <> %s "
            "GROUP BY s.branchkey, d.document_date, category "
            "UNION ALL "
            "SELECT m.branchkey, DATE_ADD(m.ending_date, INTERVAL 1 DAY) AS document_date, "
            f"{STOCK_CATEGORY_SQL.format(column='l.material_code')} AS category, "
            "SUM(l.quantity * l.unit_cost) AS amount, m.status AS source "
            "FROM ending_mockup_status m JOIN shopinfo s ON s.branchkey = m.branchkey "
            "LEFT JOIN ending_mockup_lines l ON l.ending_date = m.ending_date AND l.branchkey = m.branchkey "
            "WHERE m.ending_date BETWEEN %s AND %s AND m.status IN ('mockup', 'unpriced') "
            "AND NOT EXISTS (SELECT 1 FROM document_transactions d WHERE d.branch = s.branch "
            "AND d.document_type = %s AND d.document_date = DATE_ADD(m.ending_date, INTERVAL 1 DAY)) "
            "GROUP BY m.branchkey, m.ending_date, category, m.status",
            (CARRY_FORWARD, *days, CENTRAL_KITCHEN, days[0] - timedelta(days=1),
             days[-1] - timedelta(days=1), CARRY_FORWARD))
        rows, dates = [], set()
        for row in carry:
            day = row["document_date"]
            index = 13 if day.year > year else day.month
            source, amount = row["source"], row["amount"]
            if (source == "mockup" or (source == "unpriced" and amount is not None)
                    or (source == "actual" and amount)):
                dates.add(index)
            if index <= 12:
                rows.append({**row, "month": index, "kind": "open"})
            if index >= 2:
                rows.append({**row, "month": index - 1, "kind": "close"})
        rows += [{**row, "kind": "pur"} for row in self._all(
            f"SELECT s.branchkey, MONTH(d.document_date) AS month, {STOCK_CATEGORY_SQL.format(column="d.material_code")} AS category, "
            "SUM(d.qty * COALESCE(d.material_cost, 0)) AS amount FROM document_transactions d "
            "JOIN shopinfo s ON s.branch = d.branch "
            "WHERE d.document_date >= %s AND d.document_date < %s AND ("
            "(d.document_type IN ('ใบรับสินค้าตรง', 'ใบรับสินค้าจากสั่งซื้อ') AND d.branch <> %s) OR "
            "(d.document_type = 'ใบรับสินค้าจากโอนถ่าย' AND d.branch <> %s)) "
            "GROUP BY s.branchkey, month, category",
            (date(year, 1, 1), date(year + 1, 1, 1), CENTRAL_KITCHEN, CENTRAL_KITCHEN))]
        rows += [{**row, "amount": -(row["amount"] or 0), "kind": "pur"} for row in self._all(
            f"SELECT s.branchkey, MONTH(d.document_date) AS month, {STOCK_CATEGORY_SQL.format(column="d.material_code")} AS category, "
            "SUM(d.qty * COALESCE(d.material_cost, 0)) AS amount FROM document_transactions d "
            "JOIN shopinfo s ON s.branch = d.from_branch "
            "WHERE d.document_date >= %s AND d.document_date < %s "
            "AND d.document_type = 'เอกสารโอนย้ายสินค้า' AND d.from_branch <> %s "
            "GROUP BY s.branchkey, month, category",
            (date(year, 1, 1), date(year + 1, 1, 1), CENTRAL_KITCHEN))]
        return rows, dates
