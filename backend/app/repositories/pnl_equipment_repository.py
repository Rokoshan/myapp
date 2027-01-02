"""Restaurant equipment bought outside the purchasing system (Records page, admin only); P&L exp_equipment."""

from datetime import date

from app.repositories.recipe_repository import RecipeRepository

# Amount before VAT: totals of rows with VAT include 7% VAT.
NET_SQL = "CASE WHEN has_vat THEN total / 1.07 ELSE total END"


class PnlEquipmentRepository(RecipeRepository):
    def ensure_equipment_table(self) -> None:
        self._execute(
            "CREATE TABLE IF NOT EXISTS pnl_equipment_lines ("
            "id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY, "
            "branchkey VARCHAR(10) NOT NULL, entry_date DATE NOT NULL, item_name VARCHAR(255) NOT NULL, "
            "quantity DECIMAL(12,3) NOT NULL, unit VARCHAR(25) NULL, "
            "unit_price DECIMAL(14,2) NOT NULL, total DECIMAL(14,2) NOT NULL, "
            "has_vat TINYINT(1) NOT NULL DEFAULT 0, note VARCHAR(500) NULL, "
            "created_by VARCHAR(64) NULL, updated_by VARCHAR(64) NULL, "
            "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
            "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP, "
            "KEY ix_pnl_equipment_date (entry_date, branchkey)"
            ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4")

    def list_equipment(self, start: date, end: date, branchkey: str | None = None) -> list[dict]:
        """Rows with entry_date in [start, end), newest first; net_amount = total before VAT."""
        self.ensure_equipment_table()
        branch = " AND branchkey = %s" if branchkey else ""
        return self._all(
            "SELECT id, branchkey, entry_date, item_name, quantity, unit, unit_price, total, has_vat, note, "
            f"ROUND({NET_SQL}, 2) AS net_amount, created_by, updated_by, created_at, updated_at "
            f"FROM pnl_equipment_lines WHERE entry_date >= %s AND entry_date < %s{branch} "
            "ORDER BY entry_date DESC, id DESC", (start, end, branchkey) if branchkey else (start, end))

    def get_equipment(self, row_id: int) -> dict | None:
        self.ensure_equipment_table()
        return self._one("SELECT * FROM pnl_equipment_lines WHERE id = %s", (row_id,))

    def create_equipment(self, row: dict, actor: str) -> int:
        row_id, _ = self._execute(
            "INSERT INTO pnl_equipment_lines (branchkey, entry_date, item_name, quantity, unit, unit_price, total, "
            "has_vat, note, created_by, updated_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (row["branchkey"], row["entry_date"], row["item_name"], row["quantity"], row["unit"], row["unit_price"],
             row["total"], row["has_vat"], row.get("note"), actor, actor))
        return row_id

    def update_equipment(self, row_id: int, row: dict, actor: str) -> bool:
        _, count = self._execute(
            "UPDATE pnl_equipment_lines SET branchkey = %s, entry_date = %s, item_name = %s, quantity = %s, "
            "unit = %s, unit_price = %s, total = %s, has_vat = %s, note = %s, updated_by = %s WHERE id = %s",
            (row["branchkey"], row["entry_date"], row["item_name"], row["quantity"], row["unit"], row["unit_price"],
             row["total"], row["has_vat"], row.get("note"), actor, row_id))
        return count > 0

    def delete_equipment(self, row_id: int) -> bool:
        _, count = self._execute("DELETE FROM pnl_equipment_lines WHERE id = %s", (row_id,))
        return count > 0
