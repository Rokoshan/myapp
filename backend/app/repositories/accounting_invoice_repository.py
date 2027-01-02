"""MySQL storage of accounting invoices and receipts (app/services/accounting_invoice.py).

Issued documents are frozen: payload_json keeps parties, lines and totals as issued and pdf keeps the PDF made at
issue time. A set is one branch and month; its sequence numbers never repeat. The tables are also created by
backend/db/mysql/migrate_accounting_invoices.sql.
"""

import json
from datetime import date

from app.repositories.recipe_repository import DUPLICATE_KEY, RecipeRepository
from app.services.accounting_invoice import (
    CANCELLED, ISSUED, RECEIPT_TYPES, TRANSFER_OUT_TYPE, DuplicateDocumentError,
)

TABLES = (
    "CREATE TABLE IF NOT EXISTS accounting_parties ("
    "id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY, name VARCHAR(255) NOT NULL, "
    "tax_id VARCHAR(20) NULL, branch_label VARCHAR(100) NULL, address VARCHAR(1000) NULL, phone VARCHAR(50) NULL, "
    "branchkey VARCHAR(10) NULL, is_issuer TINYINT(1) NOT NULL DEFAULT 0, is_customer TINYINT(1) NOT NULL DEFAULT 1, "
    "active TINYINT(1) NOT NULL DEFAULT 1, "
    "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4",
    "CREATE TABLE IF NOT EXISTS accounting_category_sheets ("
    "accounting_category VARCHAR(200) NOT NULL PRIMARY KEY, sheet_no TINYINT UNSIGNED NOT NULL, "
    "updated_by VARCHAR(64) NULL, updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4",
    "CREATE TABLE IF NOT EXISTS accounting_display_units ("
    "material_code VARCHAR(100) NOT NULL PRIMARY KEY, display_unit VARCHAR(50) NOT NULL, updated_by VARCHAR(64) NULL, "
    "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4",
    "CREATE TABLE IF NOT EXISTS accounting_invoice_sets ("
    "id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY, branchkey VARCHAR(10) NOT NULL, "
    "period_year SMALLINT UNSIGNED NOT NULL, period_month TINYINT UNSIGNED NOT NULL, created_by VARCHAR(64) NULL, "
    "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
    "UNIQUE KEY ux_accounting_invoice_sets (branchkey, period_year, period_month)"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4",
    "CREATE TABLE IF NOT EXISTS accounting_invoices ("
    "id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY, set_id BIGINT UNSIGNED NOT NULL, "
    "doc_no VARCHAR(20) NOT NULL, seq TINYINT UNSIGNED NOT NULL, sheet_no TINYINT UNSIGNED NOT NULL, "
    "status VARCHAR(10) NOT NULL, issue_date DATE NOT NULL, total DECIMAL(14,2) NOT NULL, payload_json JSON NOT NULL, "
    "pdf LONGBLOB NULL, replaces_id BIGINT UNSIGNED NULL, replaced_by_id BIGINT UNSIGNED NULL, "
    "cancel_reason VARCHAR(500) NULL, cancelled_by VARCHAR(64) NULL, cancelled_at DATETIME NULL, "
    "created_by VARCHAR(64) NULL, created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
    "UNIQUE KEY ux_accounting_invoices_doc_no (doc_no), UNIQUE KEY ux_accounting_invoices_seq (set_id, seq), "
    "CONSTRAINT fk_accounting_invoices_set FOREIGN KEY (set_id) REFERENCES accounting_invoice_sets (id)"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4",
    "CREATE TABLE IF NOT EXISTS accounting_receipts ("
    "id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY, invoice_id BIGINT UNSIGNED NOT NULL, "
    "doc_no VARCHAR(20) NOT NULL, issue_date DATE NOT NULL, total DECIMAL(14,2) NOT NULL, payload_json JSON NOT NULL, "
    "pdf LONGBLOB NULL, created_by VARCHAR(64) NULL, created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
    "UNIQUE KEY ux_accounting_receipts_invoice (invoice_id), UNIQUE KEY ux_accounting_receipts_doc_no (doc_no), "
    "CONSTRAINT fk_accounting_receipts_invoice FOREIGN KEY (invoice_id) REFERENCES accounting_invoices (id)"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4",
)
PARTY_COLUMNS = "id, name, tax_id, branch_label, address, phone, branchkey, is_issuer, is_customer"
INVOICE_COLUMNS = ("i.id, i.set_id, i.doc_no, i.seq, i.sheet_no, i.status, i.issue_date, i.total, i.replaces_id, "
                   "i.replaced_by_id, i.cancel_reason, i.cancelled_by, i.cancelled_at, i.created_by, i.created_at")


class AccountingInvoiceRepository(RecipeRepository):
    def ensure_tables(self) -> None:
        for sql in TABLES:
            self._execute(sql)

    def document_rows(self, branch_name: str, start: date, end: date) -> list[dict]:
        """Receipts of the branch and its transfers out in [start, end), direction in/out."""
        receipt_types = list(RECEIPT_TYPES)
        return self._all(
            "SELECT document_no, document_type, document_date, material_code, material_name, material_unit, qty, "
            "material_cost, CASE WHEN document_type = %s THEN 'out' ELSE 'in' END AS direction "
            "FROM document_transactions WHERE document_date >= %s AND document_date < %s AND ("
            "(document_type IN (%s, %s, %s) AND branch = %s) OR (document_type = %s AND from_branch = %s)) "
            "ORDER BY document_no, line_no",
            (TRANSFER_OUT_TYPE, start, end, *receipt_types, branch_name, TRANSFER_OUT_TYPE, branch_name))

    def document_materials(self, start: date) -> list[dict]:
        """Materials of receipts and transfers from `start`, for the unit settings."""
        types = [*RECEIPT_TYPES, TRANSFER_OUT_TYPE]
        return self._all(
            "SELECT material_code, MAX(material_name) AS material_name FROM document_transactions "
            "WHERE document_date >= %s AND document_type IN (%s, %s, %s, %s) GROUP BY material_code",
            (start, *types))

    def parties(self) -> list[dict]:
        self.ensure_tables()
        return [_party(row) for row in self._all(
            f"SELECT {PARTY_COLUMNS} FROM accounting_parties WHERE active = 1 ORDER BY name, id")]

    def sheet_map(self) -> dict[str, int]:
        self.ensure_tables()
        return {row["accounting_category"]: int(row["sheet_no"])
                for row in self._all("SELECT accounting_category, sheet_no FROM accounting_category_sheets")}

    def save_sheet_map(self, items: list[dict], username: str) -> None:
        self.ensure_tables()
        with self.transaction():
            for item in items:
                if item["sheet_no"] is None:
                    self._execute("DELETE FROM accounting_category_sheets WHERE accounting_category = %s",
                                  (item["category"],))
                else:
                    self._execute(
                        "INSERT INTO accounting_category_sheets (accounting_category, sheet_no, updated_by) "
                        "VALUES (%s, %s, %s) ON DUPLICATE KEY UPDATE sheet_no = VALUES(sheet_no), "
                        "updated_by = VALUES(updated_by)", (item["category"], item["sheet_no"], username))

    def display_units(self) -> dict[str, dict]:
        self.ensure_tables()
        return {row["material_code"]: row for row in self._all(
            "SELECT material_code, display_unit, updated_by, updated_at FROM accounting_display_units")}

    def save_display_units(self, items: list[dict], username: str) -> None:
        self.ensure_tables()
        with self.transaction():
            for item in items:
                if item["display_unit"] is None:
                    self._execute("DELETE FROM accounting_display_units WHERE material_code = %s",
                                  (item["material_code"],))
                else:
                    self._execute(
                        "INSERT INTO accounting_display_units (material_code, display_unit, updated_by) "
                        "VALUES (%s, %s, %s) ON DUPLICATE KEY UPDATE display_unit = VALUES(display_unit), "
                        "updated_by = VALUES(updated_by)", (item["material_code"], item["display_unit"], username))

    def period_invoices(self, year: int, month: int) -> list[dict]:
        """Invoices of the month (no PDF) with set branch and receipt, oldest sequence first."""
        self.ensure_tables()
        return self._all(
            f"SELECT {INVOICE_COLUMNS}, s.branchkey, s.period_year, s.period_month, "
            "JSON_UNQUOTE(JSON_EXTRACT(i.payload_json, '$.title')) AS title, "
            "JSON_UNQUOTE(JSON_EXTRACT(i.payload_json, '$.customer.name')) AS customer_name, "
            "r.id AS receipt_id, r.doc_no AS receipt_no, r.issue_date AS receipt_date "
            "FROM accounting_invoices i JOIN accounting_invoice_sets s ON s.id = i.set_id "
            "LEFT JOIN accounting_receipts r ON r.invoice_id = i.id "
            "WHERE s.period_year = %s AND s.period_month = %s ORDER BY CAST(s.branchkey AS UNSIGNED), i.seq",
            (year, month))

    def create_set(self, branchkey: str, year: int, month: int, username: str) -> int:
        """New set; DuplicateDocumentError when the branch already has a set for the month."""
        try:
            set_id, _ = self._execute(
                "INSERT INTO accounting_invoice_sets (branchkey, period_year, period_month, created_by) "
                "VALUES (%s, %s, %s, %s)", (branchkey, year, month, username))
        except Exception as exc:
            if getattr(exc, "errno", None) == DUPLICATE_KEY:
                raise DuplicateDocumentError(branchkey) from exc
            raise
        return set_id

    def existing_sets(self, year: int, month: int) -> list[str]:
        """Branchkeys that already have a set for the month."""
        self.ensure_tables()
        return [row["branchkey"] for row in self._all(
            "SELECT branchkey FROM accounting_invoice_sets WHERE period_year = %s AND period_month = %s",
            (year, month))]

    def invoice_set(self, set_id: int) -> dict | None:
        self.ensure_tables()
        return self._one("SELECT id, branchkey, period_year, period_month FROM accounting_invoice_sets WHERE id = %s",
                         (set_id,))

    def lock_set(self, set_id: int) -> dict:
        return self._one("SELECT * FROM accounting_invoice_sets WHERE id = %s FOR UPDATE", (set_id,))

    def next_seq(self, set_id: int) -> int:
        row = self._one("SELECT COALESCE(MAX(seq), 0) AS seq FROM accounting_invoices WHERE set_id = %s", (set_id,))
        return int(row["seq"]) + 1

    def insert_invoice(self, set_id: int, payload: dict, pdf: bytes, username: str,
                       replaces_id: int | None = None) -> int:
        try:
            invoice_id, _ = self._execute(
                "INSERT INTO accounting_invoices (set_id, doc_no, seq, sheet_no, status, issue_date, total, "
                "payload_json, pdf, replaces_id, created_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (set_id, payload["doc_no"], payload["seq"], payload["sheet_no"], ISSUED, payload["issue_date"],
                 payload["total"], json.dumps(payload, ensure_ascii=False), pdf, replaces_id, username))
        except Exception as exc:
            if getattr(exc, "errno", None) == DUPLICATE_KEY:
                raise DuplicateDocumentError(payload["doc_no"]) from exc
            raise
        return invoice_id
    def invoice(self, invoice_id: int, lock: bool = False) -> dict | None:
        """Call ensure_tables() first: it commits, so it is not run here (used inside transactions)."""
        return self._one(
            f"SELECT {INVOICE_COLUMNS}, i.payload_json, s.branchkey, s.period_year, s.period_month "
            "FROM accounting_invoices i JOIN accounting_invoice_sets s ON s.id = i.set_id WHERE i.id = %s"
            + (" FOR UPDATE" if lock else ""), (invoice_id,))

    def invoice_pdf(self, invoice_id: int) -> dict | None:
        self.ensure_tables()
        return self._one("SELECT doc_no, pdf FROM accounting_invoices WHERE id = %s", (invoice_id,))

    def set_payloads(self, set_id: int) -> list[dict]:
        """Payloads of the issued (not cancelled) invoices of a set by sequence."""
        self.ensure_tables()
        return [row["payload_json"] for row in self._all(
            "SELECT payload_json FROM accounting_invoices WHERE set_id = %s AND status = %s ORDER BY seq",
            (set_id, ISSUED))]

    def cancel_invoice(self, invoice_id: int, replaced_by_id: int, reason: str, username: str) -> None:
        self._execute(
            "UPDATE accounting_invoices SET status = %s, replaced_by_id = %s, cancel_reason = %s, cancelled_by = %s, "
            "cancelled_at = UTC_TIMESTAMP() WHERE id = %s AND status = %s",
            (CANCELLED, replaced_by_id, reason, username, invoice_id, ISSUED))

    def receipt_of(self, invoice_id: int) -> dict | None:
        return self._one("SELECT id, doc_no FROM accounting_receipts WHERE invoice_id = %s", (invoice_id,))

    def insert_receipt(self, invoice_id: int, payload: dict, pdf: bytes, username: str) -> int:
        try:
            receipt_id, _ = self._execute(
                "INSERT INTO accounting_receipts (invoice_id, doc_no, issue_date, total, payload_json, pdf, created_by) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (invoice_id, payload["doc_no"], payload["issue_date"], payload["total"],
                 json.dumps(payload, ensure_ascii=False), pdf, username))
        except Exception as exc:
            if getattr(exc, "errno", None) == DUPLICATE_KEY:
                raise DuplicateDocumentError(payload["doc_no"]) from exc
            raise
        return receipt_id

    def receipt_pdf(self, receipt_id: int) -> dict | None:
        self.ensure_tables()
        return self._one("SELECT doc_no, pdf FROM accounting_receipts WHERE id = %s", (receipt_id,))


def _party(row: dict) -> dict:
    return {**row, "is_issuer": bool(row["is_issuer"]), "is_customer": bool(row["is_customer"])}
