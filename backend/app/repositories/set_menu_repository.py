"""MySQL access for promotion set menus and the set components recorded on POS bills."""

from datetime import date

from app.repositories.recipe_repository import RecipeRepository

# POS writes set components right after the set row with "**" appended to the name.
COMPONENT_NAME_SQL = "RTRIM({column}) LIKE '%%**'"

CREATE_TABLES = (
    "CREATE TABLE IF NOT EXISTS set_menus ("
    " set_code VARCHAR(100) NOT NULL PRIMARY KEY,"
    " set_name VARCHAR(255) NULL,"
    " note VARCHAR(500) NULL,"
    " is_active TINYINT(1) NOT NULL DEFAULT 1,"
    " updated_by VARCHAR(64) NULL,"
    " created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,"
    " updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4",
    "CREATE TABLE IF NOT EXISTS set_menu_items ("
    " set_code VARCHAR(100) NOT NULL,"
    " line_no SMALLINT UNSIGNED NOT NULL,"
    " product_code VARCHAR(100) NOT NULL,"
    " choice_group VARCHAR(50) NULL,"
    " quantity DECIMAL(15,3) NOT NULL DEFAULT 1,"
    " PRIMARY KEY (set_code, line_no),"
    " CONSTRAINT fk_set_menu_items_set FOREIGN KEY (set_code) REFERENCES set_menus (set_code) ON DELETE CASCADE"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4",
    "CREATE TABLE IF NOT EXISTS set_menu_not_sets ("
    " product_code VARCHAR(100) NOT NULL PRIMARY KEY,"
    " product_name VARCHAR(255) NULL,"
    " updated_by VARCHAR(64) NULL,"
    " updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4",
)


def is_component_name(name: str | None) -> bool:
    return (name or "").rstrip().endswith("**")


class SetMenuRepository(RecipeRepository):
    _tables_ready = False

    def ensure_tables(self) -> None:
        if SetMenuRepository._tables_ready:
            return
        for statement in CREATE_TABLES:
            self._execute(statement)
        SetMenuRepository._tables_ready = True

    def list_sets(self, active_only: bool = False) -> list[dict]:
        """Set menus with their lines (items ordered by line_no)."""
        self.ensure_tables()
        sets = self._all(
            "SELECT set_code, set_name, note, is_active, updated_by, created_at, updated_at FROM set_menus"
            + (" WHERE is_active = 1" if active_only else "") + " ORDER BY set_code")
        lines = self._all("SELECT set_code, line_no, product_code, choice_group, quantity FROM set_menu_items "
                          "ORDER BY set_code, line_no")
        by_set: dict[str, list[dict]] = {}
        for line in lines:
            by_set.setdefault(line["set_code"], []).append(line)
        for item in sets:
            item["items"] = by_set.get(item["set_code"], [])
        return sets

    def save_set(self, set_code: str, set_name: str | None, note: str | None, is_active: bool,
                 items: list[dict], username: str | None) -> None:
        """Insert or replace a set menu and all its lines."""
        self.ensure_tables()
        with self.transaction():
            self._execute(
                "INSERT INTO set_menus (set_code, set_name, note, is_active, updated_by) VALUES (%s, %s, %s, %s, %s) "
                "ON DUPLICATE KEY UPDATE set_name = VALUES(set_name), note = VALUES(note), "
                "is_active = VALUES(is_active), updated_by = VALUES(updated_by), updated_at = CURRENT_TIMESTAMP",
                (set_code, set_name, note, is_active, username))
            self._execute("DELETE FROM set_menu_items WHERE set_code = %s", (set_code,))
            # Defining a set overrides an earlier "not a set" mark.
            self._execute("DELETE FROM set_menu_not_sets WHERE product_code = %s", (set_code,))
            for line_no, item in enumerate(items, start=1):
                self._execute(
                    "INSERT INTO set_menu_items (set_code, line_no, product_code, choice_group, quantity) "
                    "VALUES (%s, %s, %s, %s, %s)",
                    (set_code, line_no, item["product_code"], item.get("choice_group"), item["quantity"]))

    def delete_set(self, set_code: str) -> bool:
        self.ensure_tables()
        with self.transaction():
            _, count = self._execute("DELETE FROM set_menus WHERE set_code = %s", (set_code,))
        return count > 0

    def list_not_sets(self) -> list[dict]:
        """Codes an admin marked as not a set although bills show ** components after them."""
        self.ensure_tables()
        return self._all("SELECT product_code, product_name, updated_by, updated_at FROM set_menu_not_sets "
                         "ORDER BY product_code")

    def mark_not_set(self, product_code: str, product_name: str | None, username: str) -> bool:
        """False when the code is a defined set (delete or keep the set instead)."""
        self.ensure_tables()
        with self.transaction():
            if self._one("SELECT 1 AS found FROM set_menus WHERE set_code = %s", (product_code,)):
                return False
            self._execute(
                "INSERT INTO set_menu_not_sets (product_code, product_name, updated_by) VALUES (%s, %s, %s) "
                "ON DUPLICATE KEY UPDATE product_name = VALUES(product_name), updated_by = VALUES(updated_by), "
                "updated_at = CURRENT_TIMESTAMP", (product_code, product_name, username))
        return True

    def unmark_not_set(self, product_code: str) -> bool:
        self.ensure_tables()
        with self.transaction():
            _, count = self._execute("DELETE FROM set_menu_not_sets WHERE product_code = %s", (product_code,))
        return count > 0

    def set_component_rows(self, start: date, end: date, branch_key: str | None = None) -> list[dict]:
        """Every line of bills in [start, end) that contain set components, in bill line order."""
        branch = " AND b.branch_key = %s" if branch_key else ""
        return self._all(
            "SELECT b.branch_key, p.bill_id, p.product_no, p.product_code, p.product_name, p.quantity, p.total_price "
            "FROM sales_bill_product p JOIN sales_bill b ON b.bill_id = p.bill_id "
            f"WHERE b.bill_date >= %s AND b.bill_date < %s{branch} AND EXISTS (SELECT 1 FROM sales_bill_product c "
            f"WHERE c.bill_id = p.bill_id AND {COMPONENT_NAME_SQL.format(column='c.product_name')}) "
            "ORDER BY p.bill_id, p.product_no",
            (start, end, branch_key) if branch_key else (start, end))
