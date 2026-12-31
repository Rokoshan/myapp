"""Admin edits of POS documents in document_transactions that later imports must keep (admin page /document-edits).

An edited document is locked by document_no in document_overrides, which also holds the POS lines from before
the first edit (original_json) so the edit can be undone. document_override_history records every edit/undo
with the lines before and after. The POS document import (TransactionRepository.run_document_transactions_import_v2)
neither deletes nor re-inserts locked documents, and app.services.update_document_prices does not change their
material_cost (UNLOCKED_SQL).
"""

import json
import threading
from datetime import date
from decimal import Decimal

from app.repositories.recipe_repository import RecipeRepository, _escape_like

COLLATION = "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci"  # as document_transactions
CREATE_OVERRIDES_SQL = (
    "CREATE TABLE IF NOT EXISTS document_overrides ("
    "document_no VARCHAR(25) NOT NULL PRIMARY KEY, reason VARCHAR(500) NULL, original_json JSON NOT NULL, "
    "created_by VARCHAR(64) NULL, updated_by VARCHAR(64) NULL, "
    "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
    "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"
    f") {COLLATION}"
)
CREATE_HISTORY_SQL = (
    "CREATE TABLE IF NOT EXISTS document_override_history ("
    "id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY, document_no VARCHAR(25) NOT NULL, "
    "action VARCHAR(10) NOT NULL, reason VARCHAR(500) NULL, before_json JSON NOT NULL, after_json JSON NOT NULL, "
    "edited_by VARCHAR(64) NULL, edited_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
    "KEY ix_document_override_history_no (document_no, id)"
    f") {COLLATION}"
)
# Condition on document_transactions rows that no admin edit has locked.
UNLOCKED_SQL = (
    "NOT EXISTS (SELECT 1 FROM document_overrides o WHERE o.document_no = document_transactions.document_no)"
)
COLUMNS = (
    'document_no', 'line_no', 'document_date', 'invoice_ref', 'document_ref', 'document_type',
    'material_code', 'material_name', 'material_unit', 'qty', 'material_cost', 'discount', 'vat',
    'remark', 'from_branch', 'branch',
)
INSERT_SQL = (
    f"INSERT INTO document_transactions ({', '.join(COLUMNS)}) VALUES ({', '.join(['%s'] * len(COLUMNS))})"
)

_ensured = False
_ensure_lock = threading.Lock()


def ensure_tables(connection) -> None:
    """Create the override tables once per process. DDL commits implicitly, so call this outside a transaction."""
    global _ensured
    if _ensured:
        return
    with _ensure_lock:
        if _ensured:
            return
        cursor = connection.cursor()
        try:
            cursor.execute(CREATE_OVERRIDES_SQL)
            cursor.execute(CREATE_HISTORY_SQL)
        finally:
            cursor.close()
        _ensured = True


def ensure_tables_for(mysql_client) -> None:
    """ensure_tables with a connection from app.db.MySQLClient."""
    if not _ensured:
        with mysql_client.get_connection() as connection:
            ensure_tables(connection)


def _plain(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, date):
        return value.isoformat()
    return value


def lines_json(rows: list[dict]) -> str:
    return json.dumps([{key: _plain(row.get(key)) for key in COLUMNS} for row in rows], ensure_ascii=False)


def _loads(value) -> list:
    return json.loads(value) if isinstance(value, (str, bytes, bytearray)) else value or []


def line_signature(lines) -> list[tuple]:
    """Comparable (material_code, qty, material_cost) per line of rows or JSON lines (decoded or raw)."""
    return [(line['material_code'], Decimal(str(line['qty'])), Decimal(str(line['material_cost'])))
            for line in _loads(lines)]


class DocumentOverrideRepository(RecipeRepository):
    def ensure_tables(self) -> None:
        ensure_tables(self.connection)

    def list_documents(self, start: date, end: date, *, document_type: str | None = None, branch: str | None = None,
                       q: str | None = None, locked_only: bool = False, limit: int = 3000) -> list[dict]:
        """One row per document dated in [start, end) with its line count and amount (qty x cost)."""
        where, params = ["d.document_date >= %s AND d.document_date < %s"], [start, end]
        if document_type:
            where.append("d.document_type = %s")
            params.append(document_type)
        if branch:
            where.append("(d.branch = %s OR d.from_branch = %s)")
            params += [branch, branch]
        if q:
            where.append("(d.document_no LIKE %s OR d.invoice_ref LIKE %s OR d.document_ref LIKE %s)")
            params += [f"%{_escape_like(q)}%"] * 3
        if locked_only:
            where.append("o.document_no IS NOT NULL")
        return self._all(
            "SELECT d.document_no, MIN(d.document_date) AS document_date, MIN(d.document_type) AS document_type, "
            "MIN(d.branch) AS branch, MIN(d.from_branch) AS from_branch, MIN(d.invoice_ref) AS invoice_ref, "
            "MIN(d.document_ref) AS document_ref, COUNT(*) AS line_count, "
            "ROUND(SUM(d.qty * d.material_cost), 2) AS amount, o.document_no IS NOT NULL AS locked, "
            "o.reason, o.updated_by, o.updated_at "
            "FROM document_transactions d LEFT JOIN document_overrides o ON o.document_no = d.document_no "
            f"WHERE {' AND '.join(where)} "
            "GROUP BY d.document_no, o.document_no, o.reason, o.updated_by, o.updated_at "
            "ORDER BY document_date DESC, d.document_no DESC LIMIT %s", (*params, limit))

    def document_types(self) -> list[str]:
        return [row["document_type"] for row in self._all(
            "SELECT DISTINCT document_type FROM document_transactions ORDER BY document_type")]

    def branches(self) -> list[str]:
        return [row["branch"] for row in self._all(
            "SELECT branch FROM document_transactions UNION SELECT from_branch FROM document_transactions "
            "WHERE from_branch IS NOT NULL ORDER BY branch")]

    def materials(self, q: str, limit: int = 30) -> list[dict]:
        like = f"%{_escape_like(q)}%"
        return self._all(
            "SELECT material_code, MAX(material_name) AS material_name, material_unit FROM document_transactions "
            "WHERE material_code LIKE %s OR material_name LIKE %s GROUP BY material_code, material_unit "
            "ORDER BY material_code, material_unit LIMIT %s", (like, like, limit))

    def lines(self, document_no: str, *, for_update: bool = False) -> list[dict]:
        return self._all(
            f"SELECT {', '.join(COLUMNS)} FROM document_transactions WHERE document_no = %s ORDER BY line_no"
            + (" FOR UPDATE" if for_update else ""), (document_no,))

    def replace_lines(self, document_no: str, rows: list[dict]) -> None:
        cursor = self.connection.cursor()
        try:
            cursor.execute("DELETE FROM document_transactions WHERE document_no = %s", (document_no,))
            if rows:
                cursor.executemany(INSERT_SQL, [tuple(row.get(key) for key in COLUMNS) for row in rows])
        finally:
            cursor.close()

    def override(self, document_no: str, *, for_update: bool = False) -> dict | None:
        row = self._one("SELECT * FROM document_overrides WHERE document_no = %s"
                        + (" FOR UPDATE" if for_update else ""), (document_no,))
        if row is not None:
            row["original"] = _loads(row.pop("original_json"))
        return row

    def save_override(self, document_no: str, original: list[dict] | None, reason: str | None, actor: str) -> None:
        """Lock the document; original (the POS lines) is stored only on the first edit."""
        if original is None:
            self._execute("UPDATE document_overrides SET reason = %s, updated_by = %s WHERE document_no = %s",
                          (reason, actor, document_no))
        else:
            self._execute(
                "INSERT INTO document_overrides (document_no, reason, original_json, created_by, updated_by) "
                "VALUES (%s, %s, %s, %s, %s)", (document_no, reason, lines_json(original), actor, actor))

    def delete_override(self, document_no: str) -> None:
        self._execute("DELETE FROM document_overrides WHERE document_no = %s", (document_no,))

    def add_history(self, document_no: str, action: str, reason: str | None, before: list[dict],
                    after: list[dict], actor: str) -> None:
        self._execute(
            "INSERT INTO document_override_history (document_no, action, reason, before_json, after_json, edited_by) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (document_no, action, reason, lines_json(before), lines_json(after), actor))

    def history(self, document_no: str) -> list[dict]:
        rows = self._all(
            "SELECT id, action, reason, before_json, after_json, edited_by, edited_at "
            "FROM document_override_history WHERE document_no = %s ORDER BY id DESC", (document_no,))
        for row in rows:
            row["before"], row["after"] = _loads(row.pop("before_json")), _loads(row.pop("after_json"))
        return rows
