"""MySQL queries and product exclusions for the Food Cost page."""

import json
from datetime import date

from app.repositories.recipe_repository import EFFECTIVE_VERSION_ID
from app.repositories.set_menu_repository import COMPONENT_NAME_SQL, SetMenuRepository


class FoodCostRepository(SetMenuRepository):
    def _ensure_exclusions(self) -> None:
        self._execute(
            "CREATE TABLE IF NOT EXISTS food_cost_exclusions ("
            "product_code VARCHAR(100) NOT NULL PRIMARY KEY, product_name VARCHAR(255) NULL, "
            "note VARCHAR(500) NULL, updated_by VARCHAR(64) NULL, "
            "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"
            ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4")

    def list_exclusions(self) -> list[dict]:
        self._ensure_exclusions()
        return self._all(
            "SELECT product_code, product_name, note, updated_by, updated_at "
            "FROM food_cost_exclusions ORDER BY product_code")

    def save_exclusions(self, items: list[dict], username: str) -> None:
        """Insert or update every item; all or nothing."""
        self._ensure_exclusions()
        with self.transaction():
            for item in items:
                self._execute(
                    "INSERT INTO food_cost_exclusions (product_code, product_name, note, updated_by) "
                    "VALUES (%s, %s, %s, %s) ON DUPLICATE KEY UPDATE product_name = VALUES(product_name), "
                    "note = VALUES(note), updated_by = VALUES(updated_by), updated_at = CURRENT_TIMESTAMP",
                    (item["product_code"], item["product_name"], item["note"], username))

    def sold_product_name(self, product_code: str) -> str | None:
        """A product name recorded on POS bills for the code (set components ending with ** are skipped)."""
        row = self._one(
            "SELECT product_name FROM sales_bill_product WHERE product_code = %s "
            f"AND NOT {COMPONENT_NAME_SQL.format(column='product_name')} LIMIT 1", (product_code,))
        return row["product_name"].strip() if row and row["product_name"] else None

    def delete_exclusion(self, product_code: str) -> bool:
        self._ensure_exclusions()
        with self.transaction():
            _, count = self._execute("DELETE FROM food_cost_exclusions WHERE product_code = %s", (product_code,))
        return count > 0

    def recipe_costs(self, recipe_type: str, today: date) -> list[dict]:
        """Active recipes of a type with the version effective today and its latest stored costing
        (cost branch = the recipe's own branch scope) dated on or before today."""
        return self._all(
            "SELECT r.id AS recipe_id, r.recipe_code, r.branch_key, r.output_material_code, "
            "cur.id AS version_id, cur.version_no, cur.effective_from, dr.id AS draft_version_id, "
            "COALESCE(cur.recipe_name, (SELECT lv.recipe_name FROM recipe_versions lv WHERE lv.recipe_id = r.id "
            "ORDER BY lv.version_no DESC LIMIT 1)) AS recipe_name, "
            "GREATEST(r.updated_at, COALESCE((SELECT MAX(uv.updated_at) FROM recipe_versions uv "
            "WHERE uv.recipe_id = r.id), r.updated_at)) AS updated_at, "
            "c.cost_date, c.total_cost, c.unit_cost, c.output_quantity, c.output_unit_code "
            f"FROM recipes r LEFT JOIN recipe_versions cur ON cur.id = {EFFECTIVE_VERSION_ID} "
            "LEFT JOIN recipe_versions dr ON dr.draft_recipe_id = r.id "
            "LEFT JOIN recipe_costings c ON c.id = (SELECT c2.id FROM recipe_costings c2 "
            "WHERE c2.recipe_version_id = cur.id AND c2.cost_branch_scope = r.branch_scope AND c2.cost_date <= %s "
            "ORDER BY c2.cost_date DESC, c2.calculated_at DESC, c2.id DESC LIMIT 1) "
            "WHERE r.recipe_type = %s AND r.is_active = 1 ORDER BY r.recipe_code",
            (today, today, recipe_type))

    def document_units(self, material_codes: list[str]) -> list[dict]:
        """Units each material is recorded in on document_transactions, with row count and last date."""
        if not material_codes:
            return []
        marks = ", ".join(["%s"] * len(material_codes))
        return self._all(
            "SELECT material_code, material_unit, COUNT(*) AS rows_count, MAX(document_date) AS last_date "
            f"FROM document_transactions WHERE material_code IN ({marks}) "
            "GROUP BY material_code, material_unit ORDER BY material_code, rows_count DESC",
            material_codes)

    def snapshot_months(self) -> list[dict]:
        # Key columns only: sorting rows that carry the JSON details runs out of sort memory.
        return self._all("SELECT DISTINCT year, month FROM product_monthly_snapshots "
                         "ORDER BY year DESC, month DESC")

    def snapshot_products(self, year: int, month: int) -> list[dict]:
        """Products of the month's snapshot(s), first occurrence of each product_code."""
        cursor = self.connection.cursor()
        try:
            cursor.execute("SELECT details FROM product_monthly_snapshots WHERE year = %s AND month = %s",
                           (year, month))
            blobs = [row[0] for row in cursor.fetchall()]
        finally:
            cursor.close()
        products = {}
        for blob in blobs:
            for item in json.loads(blob) if isinstance(blob, (str, bytes, bytearray)) else blob:
                code = str(item.get("product_code") or "").strip()
                if code and code not in products:
                    products[code] = item
        return list(products.values())

    def monthly_sales(self, start: date, end: date, branch_key: str | None = None) -> list[dict]:
        """Quantity and amount sold per product_code with bill_date in [start, end), optionally one branch.
        Set components (name ending with **) are excluded; they belong to the set row before them."""
        branch = " AND b.branch_key = %s" if branch_key else ""
        return self._all(
            "SELECT p.product_code, MAX(p.product_name) AS product_name, SUM(p.quantity) AS quantity, "
            "SUM(p.total_price) AS amount FROM sales_bill_product p JOIN sales_bill b ON b.bill_id = p.bill_id "
            f"WHERE b.bill_date >= %s AND b.bill_date < %s{branch} "
            f"AND NOT {COMPONENT_NAME_SQL.format(column='p.product_name')} GROUP BY p.product_code",
            (start, end, branch_key) if branch_key else (start, end))

    def monthly_sales_by_branch(self, start: date, end: date) -> list[dict]:
        """monthly_sales of every branch in one query: one row per (branch_key, product_code)."""
        return self._all(
            "SELECT b.branch_key, p.product_code, MAX(p.product_name) AS product_name, SUM(p.quantity) AS quantity, "
            "SUM(p.total_price) AS amount FROM sales_bill_product p JOIN sales_bill b ON b.bill_id = p.bill_id "
            "WHERE b.bill_date >= %s AND b.bill_date < %s "
            f"AND NOT {COMPONENT_NAME_SQL.format(column='p.product_name')} GROUP BY b.branch_key, p.product_code",
            (start, end))

    def sales_shops(self) -> list[dict]:
        """Selling branches from shopinfo (central kitchen excluded); short_name = short_pos_branch."""
        return self._all(
            "SELECT branchkey AS branch_key, COALESCE(NULLIF(short_pos_branch, ''), branchkey) AS short_name, "
            "branch, branch_thai FROM shopinfo WHERE COALESCE(short_pos_branch, '') <> 'CK' "
            "ORDER BY CAST(branchkey AS UNSIGNED), branchkey")
