-- Accounting invoices (ใบส่งของ/ใบแจ้งหนี้/ใบกำกับภาษี) and receipts per branch and month.
-- See backend/app/services/accounting_invoice.py and backend/app/accounting_invoice_api.py.
-- The API also creates these tables when missing (CREATE TABLE IF NOT EXISTS).

-- Issuers and customers printed on the documents. Add rows with SQL; branchkey links a customer to a branch
-- (the page preselects it), is_issuer / is_customer say where the party can be chosen.
CREATE TABLE IF NOT EXISTS accounting_parties (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(255) NOT NULL,
    tax_id VARCHAR(20) NULL,
    branch_label VARCHAR(100) NULL,      -- e.g. สำนักงานใหญ่ / สาขาที่ 00001
    address VARCHAR(1000) NULL,
    phone VARCHAR(50) NULL,
    branchkey VARCHAR(10) NULL,
    is_issuer TINYINT(1) NOT NULL DEFAULT 0,
    is_customer TINYINT(1) NOT NULL DEFAULT 1,
    active TINYINT(1) NOT NULL DEFAULT 1,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- MongoDB ingredients.accountingCategory -> invoice sheet 1-5 ('' = ingredients without a category).
CREATE TABLE IF NOT EXISTS accounting_category_sheets (
    accounting_category VARCHAR(200) NOT NULL PRIMARY KEY,
    sheet_no TINYINT UNSIGNED NOT NULL,
    updated_by VARCHAR(64) NULL,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Unit shown on the invoices per material (default: the Order From unit); separate from stock display units.
CREATE TABLE IF NOT EXISTS accounting_display_units (
    material_code VARCHAR(100) NOT NULL PRIMARY KEY,
    display_unit VARCHAR(50) NOT NULL,
    updated_by VARCHAR(64) NULL,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- One set per branch and data month; its invoices are DV{branchkey}{YY}{MM}-{seq}.
CREATE TABLE IF NOT EXISTS accounting_invoice_sets (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    branchkey VARCHAR(10) NOT NULL,
    period_year SMALLINT UNSIGNED NOT NULL,
    period_month TINYINT UNSIGNED NOT NULL,
    created_by VARCHAR(64) NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY ux_accounting_invoice_sets (branchkey, period_year, period_month)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Frozen invoices: payload_json holds parties, lines and totals as issued, pdf the PDF made at issue time.
-- A replacement gets the next seq; the replaced invoice becomes CANCELLED with replaced_by_id.
CREATE TABLE IF NOT EXISTS accounting_invoices (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    set_id BIGINT UNSIGNED NOT NULL,
    doc_no VARCHAR(20) NOT NULL,
    seq TINYINT UNSIGNED NOT NULL,
    sheet_no TINYINT UNSIGNED NOT NULL,
    status VARCHAR(10) NOT NULL,         -- ISSUED / CANCELLED
    issue_date DATE NOT NULL,
    total DECIMAL(14,2) NOT NULL,
    payload_json JSON NOT NULL,
    pdf LONGBLOB NULL,
    replaces_id BIGINT UNSIGNED NULL,
    replaced_by_id BIGINT UNSIGNED NULL,
    cancel_reason VARCHAR(500) NULL,
    cancelled_by VARCHAR(64) NULL,
    cancelled_at DATETIME NULL,
    created_by VARCHAR(64) NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY ux_accounting_invoices_doc_no (doc_no),
    UNIQUE KEY ux_accounting_invoices_seq (set_id, seq),
    CONSTRAINT fk_accounting_invoices_set FOREIGN KEY (set_id) REFERENCES accounting_invoice_sets (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- One receipt per invoice: RC{branchkey}{YY}{MM}{receipt MM}-{invoice seq}.
CREATE TABLE IF NOT EXISTS accounting_receipts (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    invoice_id BIGINT UNSIGNED NOT NULL,
    doc_no VARCHAR(20) NOT NULL,
    issue_date DATE NOT NULL,
    total DECIMAL(14,2) NOT NULL,
    payload_json JSON NOT NULL,
    pdf LONGBLOB NULL,
    created_by VARCHAR(64) NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY ux_accounting_receipts_invoice (invoice_id),
    UNIQUE KEY ux_accounting_receipts_doc_no (doc_no),
    CONSTRAINT fk_accounting_receipts_invoice FOREIGN KEY (invoice_id) REFERENCES accounting_invoices (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Example parties (edit before running):
-- INSERT INTO accounting_parties (name, tax_id, branch_label, address, phone, branchkey, is_issuer, is_customer)
-- VALUES ('บริษัท ผู้ออกเอกสาร จำกัด', '0000000000000', 'สำนักงานใหญ่', 'ที่อยู่ผู้ออกเอกสาร', '02-000-0000', NULL, 1, 0),
--        ('บริษัท ลูกค้า จำกัด', '0000000000000', 'สาขาที่ 00001', 'ที่อยู่สาขา', NULL, '7', 0, 1);
