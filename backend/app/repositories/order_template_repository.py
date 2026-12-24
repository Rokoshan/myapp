"""MySQL access for order templates: which template (orderfrom) each material is ordered from."""

import logging
from datetime import date

from mysql.connector import Error as MySQLError

from app.repositories.recipe_repository import RecipeRepository
from app.repositories.transaction_repository import TransactionRepository
from app.services.order_templates import (
    COMPARED, ORDERFROMS, POS_ORDERFROMS, SUPPLIER, bangkok_month, content_hash, diff_items, normalize_items,
)

logger = logging.getLogger(__name__)
SYNC_USER = "pos-sync"
_ORDER = "FIELD(orderfrom, " + ", ".join(f"'{name}'" for name in ORDERFROMS) + ")"


class SourceAssignmentError(ValueError):
    def __init__(self, errors: dict[str, str]):
        super().__init__(f"{len(errors)} invalid order source assignment(s)")
        self.errors = errors


def _first(column: str) -> str:
    return f"SUBSTRING_INDEX(GROUP_CONCAT({column} ORDER BY {_ORDER} SEPARATOR '\\n'), '\\n', 1)"


# A template selection wins while valid, otherwise a sole template wins. Manual sources apply only
# when no template contains the material; ambiguous templates without a selection remain unresolved.
MATERIAL_ORDER_FROM_SQL = (
    "SELECT g.material_code,"
    " COALESCE(c.material_name, g.material_name) AS material_name,"
    " COALESCE(c.material_unit, g.material_unit) AS material_unit,"
    " CASE WHEN c.orderfrom IS NOT NULL THEN c.orderfrom WHEN g.orderfrom_count = 1 THEN g.orderfrom_options"
    " END AS orderfrom,"
    " CASE WHEN c.orderfrom IS NOT NULL THEN 'SELECTED' WHEN g.orderfrom_count = 1 THEN 'SINGLE'"
    " ELSE 'UNRESOLVED' END AS orderfrom_status,"
    " g.orderfrom_count, g.orderfrom_options,"
    " s.orderfrom AS selected_orderfrom, s.updated_by AS selected_by, s.updated_at AS selected_at"
    " FROM (SELECT material_code,"
    f" {_first('material_name')} AS material_name, {_first('material_unit')} AS material_unit,"
    " COUNT(*) AS orderfrom_count,"
    f" GROUP_CONCAT(orderfrom ORDER BY {_ORDER} SEPARATOR ',') AS orderfrom_options"
    " FROM order_template_items GROUP BY material_code) g"
    " LEFT JOIN material_order_sources s ON s.material_code = g.material_code"
    " LEFT JOIN order_template_items c ON c.material_code = s.material_code AND c.orderfrom = s.orderfrom"
    " UNION ALL SELECT m.material_code, m.material_name, m.material_unit, m.orderfrom, 'MANUAL',"
    " 1, m.orderfrom, m.orderfrom, m.updated_by, m.updated_at"
    " FROM material_order_manual_sources m"
    " WHERE NOT EXISTS (SELECT 1 FROM order_template_items t WHERE t.material_code = m.material_code)"
)

CREATE_TABLES = (
    "CREATE TABLE IF NOT EXISTS order_template_items ("
    " orderfrom VARCHAR(20) NOT NULL,"
    " material_code VARCHAR(100) NOT NULL,"
    " material_name VARCHAR(255) NULL,"
    " material_unit VARCHAR(50) NULL,"
    " source VARCHAR(10) NOT NULL,"
    " pos_document_id INT NULL,"
    " line_no SMALLINT UNSIGNED NULL,"
    " note VARCHAR(500) NULL,"
    " first_seen_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,"
    " updated_by VARCHAR(64) NULL,"
    " updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,"
    " PRIMARY KEY (orderfrom, material_code),"
    " KEY idx_order_template_items_material (material_code)"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4",
    "CREATE TABLE IF NOT EXISTS order_template_sync ("
    " orderfrom VARCHAR(20) NOT NULL PRIMARY KEY,"
    " content_hash CHAR(64) NOT NULL,"
    " item_count INT NOT NULL,"
    " checked_at DATETIME NOT NULL,"
    " changed_at DATETIME NOT NULL"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4",
    "CREATE TABLE IF NOT EXISTS order_template_changes ("
    " id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,"
    " orderfrom VARCHAR(20) NOT NULL,"
    " material_code VARCHAR(100) NOT NULL,"
    " change_type VARCHAR(10) NOT NULL,"
    " old_name VARCHAR(255) NULL,"
    " new_name VARCHAR(255) NULL,"
    " old_unit VARCHAR(50) NULL,"
    " new_unit VARCHAR(50) NULL,"
    " changed_by VARCHAR(64) NULL,"
    " changed_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,"
    " KEY idx_order_template_changes_at (changed_at),"
    " KEY idx_order_template_changes_material (material_code)"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4",
    "CREATE TABLE IF NOT EXISTS material_order_sources ("
    " material_code VARCHAR(100) NOT NULL PRIMARY KEY,"
    " orderfrom VARCHAR(20) NOT NULL,"
    " updated_by VARCHAR(64) NULL,"
    " updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4",
    "CREATE TABLE IF NOT EXISTS material_order_manual_sources ("
    " material_code VARCHAR(100) NOT NULL PRIMARY KEY,"
    " material_name VARCHAR(255) NULL,"
    " material_unit VARCHAR(50) NULL,"
    " orderfrom VARCHAR(20) NOT NULL,"
    " updated_by VARCHAR(64) NULL,"
    " updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4",
    "CREATE TABLE IF NOT EXISTS material_order_from_monthly ("
    " year SMALLINT UNSIGNED NOT NULL,"
    " month TINYINT UNSIGNED NOT NULL,"
    " material_code VARCHAR(100) NOT NULL,"
    " material_name VARCHAR(255) NULL,"
    " material_unit VARCHAR(50) NULL,"
    " orderfrom VARCHAR(20) NULL,"
    " orderfrom_status VARCHAR(10) NOT NULL,"
    " orderfrom_options VARCHAR(100) NULL,"
    " first_seen_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,"
    " updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,"
    " PRIMARY KEY (year, month, material_code),"
    " KEY idx_material_order_from_monthly_material (material_code)"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4",
)
CREATE_VIEW = "CREATE OR REPLACE VIEW material_order_from AS " + MATERIAL_ORDER_FROM_SQL
# Each document line with the orderfrom of its material in the document's month (NULL when not snapshotted).
CREATE_DOCUMENT_VIEW = (
    "CREATE OR REPLACE VIEW document_transactions_order_from AS"
    " SELECT d.*, s.orderfrom, s.orderfrom_status, s.orderfrom_options"
    " FROM document_transactions d LEFT JOIN material_order_from_monthly s"
    " ON s.year = YEAR(d.document_date) AND s.month = MONTH(d.document_date) AND s.material_code = d.material_code"
)
# Upsert, never delete: a material removed from every template mid-month keeps its row for that month, and
# unchanged rows are not rewritten (updated_at only moves when a value changes).
UPSERT_MONTHLY_SQL = (
    "INSERT INTO material_order_from_monthly (year, month, material_code, material_name, material_unit, orderfrom,"
    " orderfrom_status, orderfrom_options) SELECT %s, %s, m.material_code, m.material_name, m.material_unit,"
    f" m.orderfrom, m.orderfrom_status, m.orderfrom_options FROM ({MATERIAL_ORDER_FROM_SQL}) m"
    " ON DUPLICATE KEY UPDATE material_name = VALUES(material_name), material_unit = VALUES(material_unit),"
    " orderfrom = VALUES(orderfrom), orderfrom_status = VALUES(orderfrom_status),"
    " orderfrom_options = VALUES(orderfrom_options)"
)
ITEM_COLUMNS = "material_code, material_name, material_unit, pos_document_id, line_no"


class OrderTemplateRepository(RecipeRepository):
    _tables_ready = False

    def ensure_tables(self) -> None:
        if OrderTemplateRepository._tables_ready:
            return
        for statement in (*CREATE_TABLES, CREATE_VIEW):
            self._execute(statement)
        try:
            self._execute(CREATE_DOCUMENT_VIEW)
        except MySQLError:
            logger.warning("View document_transactions_order_from not created (document_transactions missing?)",
                           exc_info=True)
        OrderTemplateRepository._tables_ready = True

    def upsert_monthly(self, year: int | None = None, month: int | None = None) -> int:
        """Upsert the month's (default: current Bangkok month) orderfrom per material; returns MySQL rowcount.

        Does not commit: call inside transaction().
        """
        if year is None or month is None:
            year, month = bangkok_month()
        self.ensure_tables()
        _, count = self._execute(UPSERT_MONTHLY_SQL, (year, month))
        return count

    # --- writes --------------------------------------------------------------------------------

    def _log(self, orderfrom: str, change_type: str, old: dict | None, new: dict | None, username: str) -> None:
        code = (new or old)["material_code"]
        self._execute(
            "INSERT INTO order_template_changes (orderfrom, material_code, change_type, old_name, new_name, "
            "old_unit, new_unit, changed_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (orderfrom, code, change_type, old and old.get("material_name"), new and new.get("material_name"),
             old and old.get("material_unit"), new and new.get("material_unit"), username))

    def _upsert(self, orderfrom: str, item: dict, source: str, username: str) -> None:
        self._execute(
            "INSERT INTO order_template_items (orderfrom, material_code, material_name, material_unit, source, "
            "pos_document_id, line_no, note, updated_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON DUPLICATE KEY UPDATE material_name = VALUES(material_name), material_unit = VALUES(material_unit), "
            "source = VALUES(source), pos_document_id = VALUES(pos_document_id), line_no = VALUES(line_no), "
            "note = VALUES(note), updated_by = VALUES(updated_by)",
            (orderfrom, item["material_code"], item.get("material_name"), item.get("material_unit"), source,
             item.get("pos_document_id"), item.get("line_no"), item.get("note"), username))

    def sync_template(self, orderfrom: str, rows: list[dict], username: str = SYNC_USER) -> dict:
        """Make a POS template's items equal `rows`; only checked_at is touched when nothing changed."""
        if orderfrom not in POS_ORDERFROMS:
            raise ValueError(f"Unknown POS template: {orderfrom}")
        items = normalize_items(rows)
        if not items:
            raise ValueError(f"Template {orderfrom} has no items; refusing to clear it")
        digest = content_hash(items)
        result = {"orderfrom": orderfrom, "item_count": len(items), "changed": False,
                  "added": 0, "removed": 0, "updated": 0}
        self.ensure_tables()
        with self.transaction():
            state = self._one("SELECT content_hash FROM order_template_sync WHERE orderfrom = %s FOR UPDATE",
                              (orderfrom,))
            if state and state["content_hash"] == digest:
                self._execute("UPDATE order_template_sync SET checked_at = CURRENT_TIMESTAMP WHERE orderfrom = %s",
                              (orderfrom,))
                return result
            old = self._all(f"SELECT {ITEM_COLUMNS} FROM order_template_items WHERE orderfrom = %s FOR UPDATE",
                            (orderfrom,))
            diff = diff_items(old, items)
            for item in diff["removed"]:
                self._execute("DELETE FROM order_template_items WHERE orderfrom = %s AND material_code = %s",
                              (orderfrom, item["material_code"]))
                self._log(orderfrom, "REMOVED", item, None, username)
            for item in items:
                self._upsert(orderfrom, item, "POS", username)
            for item in diff["added"]:
                self._log(orderfrom, "ADDED", None, item, username)
            for before, after in diff["updated"]:
                self._log(orderfrom, "UPDATED", before, after, username)
            self._execute(
                "INSERT INTO order_template_sync (orderfrom, content_hash, item_count, checked_at, changed_at) "
                "VALUES (%s, %s, %s, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP) ON DUPLICATE KEY UPDATE "
                "content_hash = VALUES(content_hash), item_count = VALUES(item_count), "
                "checked_at = VALUES(checked_at), changed_at = VALUES(changed_at)",
                (orderfrom, digest, len(items)))
        result.update(changed=True, **{key: len(value) for key, value in diff.items()})
        return result

    def save_supplier_items(self, items: list[dict], username: str) -> dict:
        """Add or update manual supplier items (others are kept)."""
        self.ensure_tables()
        codes = [item["material_code"] for item in items]
        with self.transaction():
            placeholders = ", ".join(["%s"] * len(codes))
            existing = {row["material_code"]: row for row in self._all(
                f"SELECT {ITEM_COLUMNS}, note FROM order_template_items WHERE orderfrom = %s "
                f"AND material_code IN ({placeholders}) FOR UPDATE", (SUPPLIER, *codes))}
            added = updated = 0
            for item in items:
                before = existing.get(item["material_code"])
                self._upsert(SUPPLIER, item, "MANUAL", username)
                if before is None:
                    added += 1
                    self._log(SUPPLIER, "ADDED", None, item, username)
                elif any(before.get(key) != item.get(key) for key in COMPARED):
                    updated += 1
                    self._log(SUPPLIER, "UPDATED", before, item, username)
            self.upsert_monthly()
        return {"added": added, "updated": updated}

    def delete_supplier_item(self, material_code: str, username: str) -> bool:
        self.ensure_tables()
        with self.transaction():
            before = self._one(f"SELECT {ITEM_COLUMNS} FROM order_template_items WHERE orderfrom = %s "
                               "AND material_code = %s FOR UPDATE", (SUPPLIER, material_code))
            if before is None:
                return False
            self._execute("DELETE FROM order_template_items WHERE orderfrom = %s AND material_code = %s",
                          (SUPPLIER, material_code))
            self._log(SUPPLIER, "REMOVED", before, None, username)
            self.upsert_monthly()
        return True

    def set_source(self, material_code: str, orderfrom: str, username: str) -> bool:
        """False when the material is not in that template."""
        self.ensure_tables()
        with self.transaction():
            if not self._one("SELECT 1 AS found FROM order_template_items WHERE orderfrom = %s "
                             "AND material_code = %s", (orderfrom, material_code)):
                return False
            self._upsert_selected_source(material_code, orderfrom, username)
            self.upsert_monthly()
        return True

    def _upsert_selected_source(self, material_code: str, orderfrom: str, username: str) -> None:
        self._execute(
            "INSERT INTO material_order_sources (material_code, orderfrom, updated_by) VALUES (%s, %s, %s) "
            "ON DUPLICATE KEY UPDATE orderfrom = VALUES(orderfrom), updated_by = VALUES(updated_by), "
            "updated_at = CURRENT_TIMESTAMP", (material_code, orderfrom, username))

    def _upsert_manual_source(self, material_code: str, material: dict, orderfrom: str, username: str) -> None:
        self._execute(
            "INSERT INTO material_order_manual_sources (material_code, material_name, material_unit, "
            "orderfrom, updated_by) VALUES (%s, %s, %s, %s, %s) ON DUPLICATE KEY UPDATE "
            "material_name = VALUES(material_name), material_unit = VALUES(material_unit), "
            "orderfrom = VALUES(orderfrom), updated_by = VALUES(updated_by), updated_at = CURRENT_TIMESTAMP",
            (material_code, material["material_name"], material["material_unit"], orderfrom, username))

    def assign_sources(self, items: list[tuple[str, str]], username: str) -> int:
        """Save many (material_code, orderfrom) choices at once with a single monthly snapshot refresh.

        A material in templates gets a template selection (orderfrom must be one of its templates); a document
        material without templates gets a manual source. All or nothing: raises SourceAssignmentError
        ({code: reason}) and saves nothing when any item is invalid.
        """
        self.ensure_tables()
        codes = [code for code, _ in items]
        if not codes:
            return 0
        marks = ", ".join(["%s"] * len(codes))
        with self.transaction():
            templates: dict[str, set[str]] = {}
            for row in self._all(f"SELECT material_code, orderfrom FROM order_template_items "
                                 f"WHERE material_code IN ({marks})", codes):
                templates.setdefault(row["material_code"], set()).add(row["orderfrom"])
            documents = {row["material_code"]: row for row in self._all(
                "SELECT material_code, MAX(material_name) AS material_name, MAX(material_unit) AS material_unit "
                f"FROM document_transactions WHERE material_code IN ({marks}) GROUP BY material_code", codes)}
            errors = {}
            for code, orderfrom in items:
                if orderfrom not in ORDERFROMS:
                    errors[code] = f"ไม่รู้จักแหล่งสั่ง {orderfrom}"
                elif code in templates and orderfrom not in templates[code]:
                    errors[code] = f"ไม่อยู่ใน Template {orderfrom} (มีใน {', '.join(sorted(templates[code]))})"
                elif code not in templates and code not in documents:
                    errors[code] = "ไม่พบวัตถุดิบในเอกสาร"
            if errors:
                raise SourceAssignmentError(errors)
            for code, orderfrom in items:
                if code in templates:
                    self._upsert_selected_source(code, orderfrom, username)
                else:
                    self._upsert_manual_source(code, documents[code], orderfrom, username)
            self.upsert_monthly()
        return len(items)

    def clear_source(self, material_code: str) -> bool:
        self.ensure_tables()
        with self.transaction():
            _, count = self._execute("DELETE FROM material_order_sources WHERE material_code = %s",
                                     (material_code,))
            if count:
                self.upsert_monthly()
        return count > 0

    def unresolved_document_materials(self) -> list[dict]:
        """Unresolved materials in this year's documents, subject to carry-forward template rules."""
        self.ensure_tables()
        year, _ = bangkok_month()
        return self._all(
            "SELECT d.material_code, MAX(d.material_name) AS material_name, MAX(d.material_unit) AS material_unit,"
            " m.orderfrom_options, COALESCE(m.orderfrom_count, 0) AS orderfrom_count"
            " FROM document_transactions d"
            f" LEFT JOIN ({MATERIAL_ORDER_FROM_SQL}) m ON m.material_code = d.material_code"
            " WHERE d.document_date >= %s AND d.document_date < %s"
            " AND m.orderfrom IS NULL AND TRIM(d.material_code) <> ''"
            " AND (d.document_type <> %s OR EXISTS ("
            " SELECT 1 FROM ending_template e WHERE e.material_code = d.material_code"
            " AND e.department_template = CASE WHEN d.branch = %s THEN 'ck' ELSE 'branch' END"
            " AND e.template_date >= LAST_DAY(d.document_date - INTERVAL 2 MONTH) + INTERVAL 1 DAY"
            " AND e.template_date < LAST_DAY(d.document_date - INTERVAL 1 MONTH) + INTERVAL 1 DAY))"
            " GROUP BY d.material_code, m.orderfrom_options, m.orderfrom_count ORDER BY d.material_code",
            (date(year, 1, 1), date(year + 1, 1, 1), TransactionRepository.CARRY_FORWARD_DOCUMENT_TYPE,
             TransactionRepository.CENTRAL_KITCHEN_BRANCH))

    def set_manual_source(self, material_code: str, orderfrom: str, username: str) -> bool:
        """Assign a document material without a template; do not overwrite a resolved template."""
        if orderfrom not in ORDERFROMS:
            raise ValueError(f"Unknown orderfrom: {orderfrom}")
        self.ensure_tables()
        with self.transaction():
            if self._one("SELECT 1 AS found FROM order_template_items WHERE material_code = %s LIMIT 1",
                         (material_code,)):
                return False
            material = self._one(
                "SELECT MAX(material_name) AS material_name, MAX(material_unit) AS material_unit "
                "FROM document_transactions WHERE material_code = %s HAVING COUNT(*) > 0", (material_code,))
            if material is None:
                return False
            self._upsert_manual_source(material_code, material, orderfrom, username)
            self.upsert_monthly()
        return True

    def delete_manual_source(self, material_code: str) -> bool:
        self.ensure_tables()
        with self.transaction():
            _, count = self._execute("DELETE FROM material_order_manual_sources WHERE material_code = %s",
                                     (material_code,))
            if count:
                year, month = bangkok_month()
                self._execute(
                    "UPDATE material_order_from_monthly SET orderfrom = NULL, orderfrom_status = 'UNRESOLVED', "
                    "orderfrom_options = NULL WHERE year = %s AND month = %s AND material_code = %s "
                    "AND orderfrom_status = 'MANUAL'", (year, month, material_code))
                self.upsert_monthly()
        return count > 0

    # --- reads ---------------------------------------------------------------------------------

    def list_items(self) -> list[dict]:
        self.ensure_tables()
        return self._all(
            f"SELECT orderfrom, {ITEM_COLUMNS}, source, note, first_seen_at, updated_by, updated_at "
            f"FROM order_template_items ORDER BY {_ORDER}, line_no IS NULL, line_no, material_code")

    def sync_status(self) -> list[dict]:
        self.ensure_tables()
        return self._all("SELECT orderfrom, item_count, checked_at, changed_at FROM order_template_sync "
                         f"ORDER BY {_ORDER}")

    def materials(self) -> list[dict]:
        """Same rows as the material_order_from view (used by Excel Power Query)."""
        self.ensure_tables()
        return self._all(f"SELECT * FROM ({MATERIAL_ORDER_FROM_SQL}) m ORDER BY material_code")

    def monthly(self, year: int, month: int | None = None) -> list[dict]:
        self.ensure_tables()
        return self._all(
            "SELECT year, month, material_code, material_name, material_unit, orderfrom, orderfrom_status, "
            "orderfrom_options, first_seen_at, updated_at FROM material_order_from_monthly WHERE year = %s"
            + (" AND month = %s" if month else "") + " ORDER BY year, month, material_code",
            (year, month) if month else (year,))

    def list_changes(self, limit: int) -> list[dict]:
        self.ensure_tables()
        return self._all(
            "SELECT id, orderfrom, material_code, change_type, old_name, new_name, old_unit, new_unit, "
            "changed_by, changed_at FROM order_template_changes ORDER BY id DESC LIMIT %s", (limit,))

    def known_material(self, material_code: str) -> dict | None:
        """Name/unit of a code already in any template (POS templates first)."""
        self.ensure_tables()
        return self._one(
            "SELECT material_name, material_unit FROM order_template_items WHERE material_code = %s "
            f"ORDER BY {_ORDER} LIMIT 1", (material_code,))
