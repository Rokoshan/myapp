-- Apply to the application's MySQL database. This migration does not import data.
CREATE TABLE IF NOT EXISTS pnl_expense_sources (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    source_type ENUM('RENTAL', 'GENERAL_EXPENSE') NOT NULL,
    source_key VARCHAR(255) COLLATE utf8mb4_0900_bin NOT NULL,
    source_filename VARCHAR(255) NOT NULL,
    imported_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uq_pnl_expense_source (source_type, source_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS pnl_expense_categories (
    category_code VARCHAR(50) PRIMARY KEY,
    category_name VARCHAR(255) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS pnl_expense_lines (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    source_id BIGINT UNSIGNED NOT NULL,
    source_sheet VARCHAR(31) COLLATE utf8mb4_0900_bin NOT NULL,
    source_row INT UNSIGNED NOT NULL,
    source_date DATE NULL,
    source_branch VARCHAR(100) NOT NULL,
    source_item TEXT NOT NULL,
    source_category VARCHAR(255) NULL,
    source_vat_label VARCHAR(32) NULL,
    source_amount DECIMAL(15,2) NOT NULL,
    branchkey VARCHAR(2) NULL,
    report_month DATE NULL,
    category_code VARCHAR(50) NULL,
    pnl_amount DECIMAL(15,2) NULL,
    UNIQUE KEY uq_pnl_expense_source_row (source_id, source_sheet, source_row),
    KEY ix_pnl_expense_month_branch_category (report_month, branchkey, category_code),
    CONSTRAINT fk_pnl_expense_source FOREIGN KEY (source_id) REFERENCES pnl_expense_sources (id),
    CONSTRAINT fk_pnl_expense_category FOREIGN KEY (category_code) REFERENCES pnl_expense_categories (category_code),
    CONSTRAINT chk_pnl_expense_source_row CHECK (source_row >= 2),
    CONSTRAINT chk_pnl_expense_report_month CHECK (report_month IS NULL OR DAYOFMONTH(report_month) = 1),
    CONSTRAINT chk_pnl_expense_reporting_fields CHECK (
        pnl_amount IS NULL OR (report_month IS NOT NULL AND branchkey IS NOT NULL AND category_code IS NOT NULL)
    )
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE OR REPLACE VIEW pnl_monthly_expenses AS
SELECT
    report_month,
    branchkey,
    expense.category_code,
    categories.category_name,
    SUM(pnl_amount) AS expense_total
FROM pnl_expense_lines AS expense
JOIN pnl_expense_categories AS categories ON categories.category_code = expense.category_code
WHERE pnl_amount IS NOT NULL
GROUP BY report_month, branchkey, expense.category_code, categories.category_name;

-- Import contract (one line per data row of the exported workbook):
-- RENTAL: Date, Branch, Items, group, Values -> source_date, source_branch,
--         source_item, source_category, source_amount. source_vat_label stays NULL.
-- GENERAL_EXPENSE: Date, branchkey, Items, Category, Vat, Expenses ->
--         source_date, source_branch, source_item, source_category, source_vat_label, source_amount.
-- source_sheet and source_row are the actual export tab and 1-based Excel row (not the displayed index).
-- Use stable source keys per logical export, e.g. 2026 for annual rental and 2026-10
-- for monthly general expenses; add a stable suffix if there are multiple exports per period.
-- An identical replay must preserve the line identities. For a changed/reordered export,
-- reconcile reviewed rows before replacing the snapshot; do not append it or carry reviews by row number alone.
-- Map branch aliases to shopinfo.branchkey (or a separately confirmed reporting cost center).
-- General expense exports use 1 (CK) for retained central entries. Preserve raw codes in
-- source_branch, including 0 from legacy exports; do not treat legacy 0 as a mapped branch automatically.
-- Set report_month independently of source_date when the accounting period is confirmed.
-- Set pnl_amount only for reviewed P&L entries; keep pending, non-P&L and overlapping entries NULL.
-- Preserve negative amounts as credits. A VAT label does not identify the net or recoverable VAT amount.
