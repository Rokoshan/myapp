"""MySQL queries for the stock movement Power Query endpoints (waste totals and sales usage)."""

import json
from datetime import date

from app.repositories.ending_mockup_repository import EndingMockupRepository
from app.repositories.food_cost_repository import FoodCostRepository

CK_CODE = "CK"


def _branch(column: str, branch_key: str | None) -> tuple[str, tuple]:
    return (f" AND {column} = %s", (branch_key,)) if branch_key else ("", ())


class StockMovementRepository(FoodCostRepository):
    def branch_names(self) -> dict[str, str]:
        """{branch_key: name} from shopinfo; the central kitchen is keyed 'CK' like waste documents."""
        names = {}
        for row in self._all("SELECT branchkey, branch, branch_thai, short_pos_branch FROM shopinfo"):
            name = (row["branch_thai"] or row["branch"] or str(row["branchkey"])).strip()
            names[str(row["branchkey"])] = name
            if (row["short_pos_branch"] or "") == CK_CODE:
                names[CK_CODE] = name
        names.setdefault(CK_CODE, "Central Kitchen")
        return names

    def waste_totals(self, start: date, end: date, branch_code: str | None = None) -> list[dict]:
        """Per branch and status: document count and total of waste documents dated in [start, end)."""
        where, params = _branch("branch_code", branch_code)
        return self._all(
            "SELECT branch_code, status, COUNT(*) AS document_count, SUM(total) AS total_amount "
            f"FROM waste_documents WHERE document_date >= %s AND document_date < %s{where} "
            "GROUP BY branch_code, status", (start, end, *params))

    def waste_materials(self, start: date, end: date, branch_code: str | None = None) -> list[dict]:
        """Confirmed waste lines in [start, end) per branch, material and recorded unit."""
        where, params = _branch("d.branch_code", branch_code)
        return self._all(
            "SELECT d.branch_code, l.material_code, MAX(l.material_name) AS material_name, l.material_unit, "
            "SUM(l.quantity) AS quantity, SUM(l.amount) AS amount, COUNT(DISTINCT d.id) AS document_count "
            "FROM waste_lines l JOIN waste_documents d ON d.id = l.document_id "
            f"WHERE d.status = 'CONFIRMED' AND d.document_date >= %s AND d.document_date < %s{where} "
            "GROUP BY d.branch_code, l.material_code, l.material_unit "
            "ORDER BY d.branch_code, l.material_code, l.material_unit", (start, end, *params))

    def daily_sales(self, start: date, end: date, branch_key: str | None = None) -> list[dict]:
        """Quantity sold per branch, bill date and product in [start, end), set components (**) included."""
        where, params = _branch("b.branch_key", branch_key)
        return self._all(
            "SELECT b.branch_key, b.bill_date, p.product_code, MAX(p.product_name) AS product_name, "
            "SUM(p.quantity) AS quantity FROM sales_bill_product p JOIN sales_bill b ON b.bill_id = p.bill_id "
            f"WHERE b.bill_date >= %s AND b.bill_date < %s{where} "
            "GROUP BY b.branch_key, b.bill_date, p.product_code", (start, end, *params))

    def daily_stockonly(self, start: date, end: date, branch_key: str | None = None) -> list[dict]:
        """POS stock-only items (served without a sale, by payment type) in the daily_sales row shape."""
        where, params = _branch("branch_key", branch_key)
        return self._all(
            "SELECT branch_key, document_date AS bill_date, product_code, MAX(product_name) AS product_name, "
            f"SUM(qty) AS quantity FROM stock_only WHERE document_date >= %s AND document_date < %s{where} "
            "AND product_code IS NOT NULL GROUP BY branch_key, document_date, product_code", (start, end, *params))

    def branch_recipe_versions(self, before: date) -> list[dict]:
        """Published versions of active BRANCH recipes effective before `before` (formula_json parsed)."""
        rows = self._all(
            "SELECT r.recipe_code, NULLIF(r.branch_key, '') AS branch_key, r.output_material_code, v.version_no, "
            "v.effective_from, v.output_quantity, v.output_unit_code, v.formula_json "
            "FROM recipes r JOIN recipe_versions v ON v.recipe_id = r.id "
            "WHERE r.recipe_type = 'BRANCH' AND r.is_active = 1 AND v.status = 'PUBLISHED' "
            "AND v.effective_from < %s", (before,))
        for row in rows:
            if isinstance(row["formula_json"], (str, bytes, bytearray)):
                row["formula_json"] = json.loads(row["formula_json"])
        return rows

    def set_codes(self) -> set[str]:
        self.ensure_tables()
        return {row["set_code"].strip() for row in self._all("SELECT set_code FROM set_menus")}

    def shop(self, branch_key: str) -> dict | None:
        return self._one("SELECT branchkey, branch, branch_thai FROM shopinfo WHERE branchkey = %s", (branch_key,))

    def template_materials(self, start: date, end: date) -> tuple[dict[str, str | None], list[date]]:
        """({code: name}, template dates) of branch ending_template rows dated in [start, end)."""
        rows = self._all(
            "SELECT material_code, material_name, template_date FROM ending_template "
            "WHERE department_template = 'branch' AND template_date >= %s AND template_date < %s "
            "ORDER BY template_date", (start, end))
        return ({row["material_code"]: row["material_name"] for row in rows},
                sorted({row["template_date"] for row in rows}))

    def branch_documents(self, branch: str, start: date, end: date) -> list[dict]:
        """Receipts in [start, end) and carry-forwards dated start (opening) or end (closing) of a branch."""
        return self._all(
            "SELECT document_type, document_date = %s AS is_closing, material_code, MAX(material_name) AS material_name,"
            " material_unit, SUM(qty) AS quantity FROM document_transactions WHERE branch = %s AND ("
            " (document_type IN ('ใบรับสินค้าตรง', 'ใบรับสินค้าจากโอนถ่าย', 'ใบรับสินค้าจากสั่งซื้อ')"
            "  AND document_date >= %s AND document_date < %s)"
            " OR (document_type = 'ใบยกยอดสินค้า' AND document_date IN (%s, %s)))"
            " GROUP BY document_type, is_closing, material_code, material_unit",
            (end, branch, start, end, start, end))

    def mockup_closing(self, branch_key: str, ending_date: date) -> list[dict] | None:
        """Lines of the branch's usable Ending Mockup snapshot for `ending_date` (last day of the month),
        None without one. An empty list is a valid snapshot whose counts were all 0."""
        EndingMockupRepository(self.connection).ensure_tables()
        if self._one("SELECT 1 FROM ending_mockup_status WHERE ending_date = %s AND branchkey = %s "
                     "AND status IN ('mockup', 'unpriced')", (ending_date, branch_key)) is None:
            return None
        return self._all(
            "SELECT material_code, material_name, material_unit, quantity FROM ending_mockup_lines "
            "WHERE ending_date = %s AND branchkey = %s ORDER BY line_no", (ending_date, branch_key))

    def branch_transfers_out(self, branch: str, start: date, end: date) -> list[dict]:
        """Transfer documents sent by the branch (from_branch) in [start, end)."""
        return self._all(
            "SELECT material_code, MAX(material_name) AS material_name, material_unit, SUM(qty) AS quantity "
            "FROM document_transactions WHERE from_branch = %s AND document_type = 'เอกสารโอนย้ายสินค้า' "
            "AND document_date >= %s AND document_date < %s GROUP BY material_code, material_unit",
            (branch, start, end))

    def branch_daily_movements(self, branch: str, start: date, end: date) -> list[dict]:
        """Receipts (kind 'in') and transfers sent (kind 'out') of a branch per day in [start, end)."""
        return self._all(
            "SELECT IF(document_type = 'เอกสารโอนย้ายสินค้า', 'out', 'in') AS kind, document_date AS day, "
            "material_code, MAX(material_name) AS material_name, material_unit, SUM(qty) AS quantity "
            "FROM document_transactions WHERE document_date >= %s AND document_date < %s AND ("
            " (branch = %s AND document_type IN ('ใบรับสินค้าตรง', 'ใบรับสินค้าจากโอนถ่าย', 'ใบรับสินค้าจากสั่งซื้อ'))"
            " OR (from_branch = %s AND document_type = 'เอกสารโอนย้ายสินค้า'))"
            " GROUP BY kind, day, material_code, material_unit", (start, end, branch, branch))

    def material_documents(self, branch: str, material_code: str, start: date, end: date) -> list[dict]:
        """Receipts and transfers sent of one material of a branch in [start, end) per document and unit, plus its
        carry-forwards dated start and end."""
        return self._all(
            "SELECT document_date, document_no, MAX(document_ref) AS document_ref, document_type, from_branch, "
            "branch, MAX(material_name) AS material_name, material_unit, SUM(qty) AS quantity "
            "FROM document_transactions WHERE material_code = %s AND ("
            " (document_date >= %s AND document_date < %s AND ("
            "  (branch = %s AND document_type IN ('ใบรับสินค้าตรง', 'ใบรับสินค้าจากโอนถ่าย', 'ใบรับสินค้าจากสั่งซื้อ'))"
            "  OR (from_branch = %s AND document_type = 'เอกสารโอนย้ายสินค้า')))"
            " OR (branch = %s AND document_type = 'ใบยกยอดสินค้า' AND document_date IN (%s, %s)))"
            " GROUP BY document_date, document_no, document_type, from_branch, branch, material_unit"
            " ORDER BY document_date, document_no",
            (material_code, start, end, branch, branch, branch, start, end))

    def material_waste(self, branch_code: str, material_code: str, start: date, end: date) -> list[dict]:
        """Confirmed waste of one material of a branch in [start, end) per document and unit."""
        return self._all(
            "SELECT d.document_date, d.document_no, MAX(l.material_name) AS material_name, l.material_unit, "
            "SUM(l.quantity) AS quantity FROM waste_lines l JOIN waste_documents d ON d.id = l.document_id "
            "WHERE d.status = 'CONFIRMED' AND d.branch_code = %s AND l.material_code = %s "
            "AND d.document_date >= %s AND d.document_date < %s "
            "GROUP BY d.document_date, d.document_no, l.material_unit ORDER BY d.document_date, d.document_no",
            (branch_code, material_code, start, end))

    def branch_opening(self, branch: str, day: date) -> list[dict]:
        """Carry-forward (ใบยกยอดสินค้า) lines of a branch dated `day`."""
        return self._all(
            "SELECT material_code, MAX(material_name) AS material_name, material_unit, SUM(qty) AS quantity "
            "FROM document_transactions WHERE branch = %s AND document_type = 'ใบยกยอดสินค้า' AND document_date = %s "
            "GROUP BY material_code, material_unit", (branch, day))

    def received_codes(self, branch: str, before: date) -> set[str]:
        """Material codes the branch has ever received before `before`."""
        return {row["material_code"] for row in self._all(
            "SELECT DISTINCT material_code FROM document_transactions WHERE branch = %s AND document_date < %s "
            "AND document_type IN ('ใบรับสินค้าตรง', 'ใบรับสินค้าจากโอนถ่าย', 'ใบรับสินค้าจากสั่งซื้อ', 'ใบยกยอดสินค้า')",
            (branch, before))}

    def daily_waste_materials(self, branch_code: str, start: date, end: date) -> list[dict]:
        """Confirmed waste per day and material of a branch in [start, end)."""
        return self._all(
            "SELECT d.document_date AS day, l.material_code, MAX(l.material_name) AS material_name, l.material_unit, "
            "SUM(l.quantity) AS quantity FROM waste_lines l JOIN waste_documents d ON d.id = l.document_id "
            "WHERE d.status = 'CONFIRMED' AND d.branch_code = %s AND d.document_date >= %s AND d.document_date < %s "
            "GROUP BY d.document_date, l.material_code, l.material_unit", (branch_code, start, end))

    def bill_dates(self, branch_key: str, start: date, end: date) -> list[date]:
        """Days in [start, end) with at least one POS bill of the branch."""
        return [row["bill_date"] for row in self._all(
            "SELECT DISTINCT bill_date FROM sales_bill WHERE branch_key = %s AND bill_date >= %s AND bill_date < %s "
            "ORDER BY bill_date", (branch_key, start, end))]

    def _ensure_continuity_exclusions(self) -> None:
        self._execute(
            "CREATE TABLE IF NOT EXISTS stock_continuity_exclusions ("
            "product_code VARCHAR(100) NOT NULL PRIMARY KEY, product_name VARCHAR(255) NULL, "
            "updated_by VARCHAR(64) NULL, "
            "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"
            ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4")

    def continuity_exclusions(self) -> dict[str, dict]:
        """{product_code: {product_name, updated_by, updated_at}} hidden from the sales continuity report."""
        self._ensure_continuity_exclusions()
        return {row["product_code"]: row for row in self._all(
            "SELECT product_code, product_name, updated_by, updated_at FROM stock_continuity_exclusions")}

    def save_continuity_exclusions(self, items: list[dict], username: str) -> None:
        """Hide (excluded True) or show again (excluded False) every item; all or nothing."""
        self._ensure_continuity_exclusions()
        with self.transaction():
            for item in items:
                if item["excluded"]:
                    self._execute(
                        "INSERT INTO stock_continuity_exclusions (product_code, product_name, updated_by) "
                        "VALUES (%s, %s, %s) ON DUPLICATE KEY UPDATE product_name = VALUES(product_name), "
                        "updated_by = VALUES(updated_by)", (item["product_code"], item["product_name"], username))
                else:
                    self._execute("DELETE FROM stock_continuity_exclusions WHERE product_code = %s",
                                  (item["product_code"],))

    def catalog(self, year: int, month: int) -> dict[str, dict]:
        """{product_code: snapshot item} of the month's product snapshot, else the latest one before it
        (else the latest one)."""
        months = [(row["year"], row["month"]) for row in self.snapshot_months()]
        chosen = next((m for m in months if m <= (year, month)), months[0] if months else None)
        if chosen is None:
            return {}
        return {str(item["product_code"]).strip(): item for item in self.snapshot_products(*chosen)}

    def _ensure_display_units(self) -> None:
        self._execute(
            "CREATE TABLE IF NOT EXISTS stock_display_units ("
            "material_code VARCHAR(100) NOT NULL PRIMARY KEY, display_unit VARCHAR(50) NOT NULL, "
            "updated_by VARCHAR(64) NULL, "
            "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"
            ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4")

    def display_units(self) -> dict[str, dict]:
        """{material_code: {display_unit, updated_by, updated_at}} chosen in Settings."""
        self._ensure_display_units()
        return {row["material_code"]: row for row in self._all(
            "SELECT material_code, display_unit, updated_by, updated_at FROM stock_display_units")}

    def save_display_units(self, items: list[dict], username: str) -> None:
        """Set (display_unit) or reset to the Order From unit (display_unit None) every item; all or nothing."""
        self._ensure_display_units()
        with self.transaction():
            for item in items:
                if item["display_unit"] is None:
                    self._execute("DELETE FROM stock_display_units WHERE material_code = %s",
                                  (item["material_code"],))
                else:
                    self._execute(
                        "INSERT INTO stock_display_units (material_code, display_unit, updated_by) "
                        "VALUES (%s, %s, %s) ON DUPLICATE KEY UPDATE display_unit = VALUES(display_unit), "
                        "updated_by = VALUES(updated_by)", (item["material_code"], item["display_unit"], username))
