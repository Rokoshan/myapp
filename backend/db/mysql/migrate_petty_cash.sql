-- Petty cash imported from OneDrive by app.jobs.petty_cash_job. Requires shopinfo and branch_aliases.
-- petty_cash_lines is replaced per (branchkey, period_month); a workbook with errors leaves the
-- previously imported rows of that branch and month in place.
CREATE TABLE IF NOT EXISTS petty_cash_lines (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    branchkey VARCHAR(2) NOT NULL,
    period_month DATE NOT NULL,          -- first day of the OneDrive month folder
    expense_date DATE NOT NULL,          -- may fall in the previous month (late receipts)
    item TEXT NULL,                      -- NULL for a discount row without an item
    expense_type VARCHAR(20) NOT NULL,   -- อาหาร, เครื่องดื่ม, ขนมหวาน, ค่ารถ, อื่น, ส่วนลด
    amount DECIMAL(15,2) NOT NULL,       -- net of discount; ส่วนลด rows are negative
    source_file VARCHAR(255) NOT NULL,   -- Area1/2026/February/PettyCash_Silom.xlsm
    source_sheet VARCHAR(31) NOT NULL,
    source_row INT UNSIGNED NOT NULL,
    imported_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uq_petty_cash_source_row (source_file, source_sheet, source_row, expense_type),
    KEY ix_petty_cash_period_branch (period_month, branchkey),
    KEY ix_petty_cash_date_branch (expense_date, branchkey),
    CONSTRAINT fk_petty_cash_lines_branch FOREIGN KEY (branchkey) REFERENCES shopinfo (branchkey),
    CONSTRAINT chk_petty_cash_period_month CHECK (DAYOFMONTH(period_month) = 1)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- One row per workbook: the result of the latest check and the last successful import.
CREATE TABLE IF NOT EXISTS petty_cash_imports (
    source_file VARCHAR(255) NOT NULL PRIMARY KEY,
    period_month DATE NOT NULL,
    branchkey VARCHAR(2) NULL,           -- NULL when the file name is not in branch_aliases
    status ENUM('imported', 'rejected') NOT NULL,
    row_count INT UNSIGNED NOT NULL DEFAULT 0,       -- rows of the last successful import
    total_amount DECIMAL(15,2) NOT NULL DEFAULT 0,   -- total of the last successful import
    error_count INT UNSIGNED NOT NULL DEFAULT 0,
    notice_count INT UNSIGNED NOT NULL DEFAULT 0,
    issue_hash CHAR(64) NULL,            -- current errors and notices; NULL when there are none
    notified_hash CHAR(64) NULL,         -- issue_hash last emailed
    checked_at DATETIME NOT NULL,
    imported_at DATETIME NULL,
    KEY ix_petty_cash_imports_period_branch (period_month, branchkey),
    CONSTRAINT fk_petty_cash_imports_branch FOREIGN KEY (branchkey) REFERENCES shopinfo (branchkey),
    CONSTRAINT chk_petty_cash_imports_period CHECK (DAYOFMONTH(period_month) = 1)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
