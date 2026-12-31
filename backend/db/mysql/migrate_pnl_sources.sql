-- P&L source data imported by app.jobs.pnl_import_job. Requires shopinfo, branch_aliases
-- (migrate_branch_aliases.sql) and petty_cash_lines (migrate_petty_cash.sql, used by pnl_lines).
-- Every import replaces one source period: a month for expenses, a year for the annual workbooks.
-- A period with errors is not imported and keeps its previously imported rows.

-- Dropbox "Financial Summary_Zeed <branch>_<year>" month sheets, with withholding tax adjusted.
CREATE TABLE IF NOT EXISTS pnl_expense_lines (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    period_month DATE NOT NULL,          -- first day of the imported month sheet
    branchkey VARCHAR(2) NOT NULL,       -- central kitchen entries are 1 (CK)
    expense_date DATE NOT NULL,
    item TEXT NULL,
    category VARCHAR(100) NULL,          -- category as written in the sheet
    cost_group VARCHAR(100) NULL,        -- P&L group from the item keywords, else the category
    vat_label VARCHAR(20) NULL,          -- 'Vat' / 'Non Vat' as written in the sheet
    amount DECIMAL(15,2) NOT NULL,
    imported_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    KEY ix_pnl_expense_period_branch (period_month, branchkey),
    CONSTRAINT fk_pnl_expense_branch FOREIGN KEY (branchkey) REFERENCES shopinfo (branchkey),
    CONSTRAINT chk_pnl_expense_period CHECK (DAYOFMONTH(period_month) = 1)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- OneDrive Branch/ค่าใช้จ่ายประจำเดือนของสาขา_<year>.xlsx (branch codes: branch_aliases source 'branch_expense').
CREATE TABLE IF NOT EXISTS pnl_branch_expense_lines (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    period_month DATE NOT NULL,
    branchkey VARCHAR(2) NOT NULL,
    expense_type VARCHAR(100) NOT NULL,  -- Entertain, ค่าอาหารพนักงาน, เงินสดย่อย(เบ็ดเตล็ด), ...
    amount DECIMAL(15,2) NOT NULL,
    imported_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    KEY ix_pnl_branch_expense_period_branch (period_month, branchkey),
    CONSTRAINT fk_pnl_branch_expense_branch FOREIGN KEY (branchkey) REFERENCES shopinfo (branchkey),
    CONSTRAINT chk_pnl_branch_expense_period CHECK (DAYOFMONTH(period_month) = 1)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Dropbox สรุปค่าเช่าร้าน ประจำปี <Buddhist year>_คิทเช่น/คูซีน.xlsx (sheet names: source 'rental').
CREATE TABLE IF NOT EXISTS pnl_rental_lines (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    period_month DATE NOT NULL,          -- month of the row date (column A)
    branchkey VARCHAR(2) NOT NULL,
    item VARCHAR(100) NOT NULL,          -- column header, e.g. ค่าเช่า, ค่าไฟฟ้า, ส่วนลดค่าเช่า
    cost_group VARCHAR(100) NOT NULL,    -- grouping of item, e.g. ค่าเช่า, ค่าไฟ, ค่าน้ำ
    amount DECIMAL(15,2) NOT NULL,       -- discounts are negative as written in the workbook
    imported_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    KEY ix_pnl_rental_period_branch (period_month, branchkey),
    CONSTRAINT fk_pnl_rental_branch FOREIGN KEY (branchkey) REFERENCES shopinfo (branchkey),
    CONSTRAINT chk_pnl_rental_period CHECK (DAYOFMONTH(period_month) = 1)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- OneDrive Human Resource/ตารางข้อมูลเงินเดือนรวม.xlsx, sheet <year> (branch names: source 'salary').
CREATE TABLE IF NOT EXISTS pnl_salary_lines (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    period_year SMALLINT UNSIGNED NOT NULL,
    period_month DATE NULL,              -- NULL for the annual bonus
    branchkey VARCHAR(2) NOT NULL,
    salary_type ENUM('salary', 'bonus', 'other') NOT NULL,  -- other: ตารางเงินหักจาก SV
    amount DECIMAL(15,2) NULL,
    service_amount DECIMAL(15,2) NULL,   -- the <Mon>_SV column of salary rows
    imported_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    KEY ix_pnl_salary_year_branch (period_year, branchkey),
    KEY ix_pnl_salary_period_branch (period_month, branchkey),
    CONSTRAINT fk_pnl_salary_branch FOREIGN KEY (branchkey) REFERENCES shopinfo (branchkey),
    CONSTRAINT chk_pnl_salary_period CHECK (
        period_month IS NULL OR (DAYOFMONTH(period_month) = 1 AND YEAR(period_month) = period_year)),
    CONSTRAINT chk_pnl_salary_bonus_month CHECK ((salary_type = 'bonus') = (period_month IS NULL))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- One row per source period: the latest check and the last successful import.
CREATE TABLE IF NOT EXISTS pnl_imports (
    source ENUM('expenses', 'branch_expense', 'rental', 'salary') NOT NULL,
    period_key VARCHAR(7) NOT NULL,      -- '2026-10' for expenses, '2026' for the annual workbooks
    status ENUM('imported', 'rejected', 'empty', 'failed') NOT NULL,
    row_count INT UNSIGNED NOT NULL DEFAULT 0,       -- rows of the last successful import
    total_amount DECIMAL(15,2) NOT NULL DEFAULT 0,   -- total of the last successful import
    error_count INT UNSIGNED NOT NULL DEFAULT 0,
    issue_hash CHAR(64) NULL,            -- current issues; NULL when there are none
    notified_hash CHAR(64) NULL,         -- issue_hash last emailed
    checked_at DATETIME NOT NULL,
    imported_at DATETIME NULL,
    PRIMARY KEY (source, period_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Every P&L source as one list of cost lines, amounts as stored in each source table.
-- line_type separates what a report may sign or exclude differently:
--   expense (expenses, branch_expense, rental, petty_cash), salary, service (the <Mon>_SV column of
--   salary rows), bonus (annual: period_month NULL) and other (ตารางเงินหักจาก SV).
-- branch_expense has a เงินสดย่อย(เบ็ดเตล็ด) type and petty_cash holds the same spending itemised;
-- the P&L uses petty_cash for a branch-month that has it and branch_expense only otherwise.
CREATE OR REPLACE VIEW pnl_lines AS
SELECT 'expenses' AS source, YEAR(period_month) AS period_year, period_month, branchkey,
       'expense' AS line_type, COALESCE(cost_group, 'ไม่ระบุหมวด') AS cost_group, item, amount
FROM pnl_expense_lines
UNION ALL
SELECT 'branch_expense', YEAR(period_month), period_month, branchkey,
       'expense', expense_type, expense_type, amount
FROM pnl_branch_expense_lines
UNION ALL
SELECT 'rental', YEAR(period_month), period_month, branchkey,
       'expense', cost_group, item, amount
FROM pnl_rental_lines
UNION ALL
SELECT 'salary', period_year, period_month, branchkey,
       salary_type, salary_type, salary_type, amount
FROM pnl_salary_lines
WHERE amount IS NOT NULL
UNION ALL
SELECT 'salary', period_year, period_month, branchkey,
       'service', 'service', 'service', service_amount
FROM pnl_salary_lines
WHERE salary_type = 'salary' AND service_amount IS NOT NULL
UNION ALL
SELECT 'petty_cash', YEAR(period_month), period_month, branchkey,
       'expense', expense_type, item, amount
FROM petty_cash_lines;

-- Monthly totals per branch for the P&L report (bonus rows keep period_month NULL).
CREATE OR REPLACE VIEW pnl_monthly AS
SELECT period_year, period_month, branchkey, source, line_type, cost_group,
       SUM(amount) AS amount, COUNT(*) AS line_count
FROM pnl_lines
GROUP BY period_year, period_month, branchkey, source, line_type, cost_group;
