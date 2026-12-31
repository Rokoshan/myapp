-- P&L report speed-ups; the API and the POS sales import also create these on first use.
-- Daily sales summary of the P&L report (app/repositories/sales_summary.py) and the stored reports
-- (app/pnl_report_api.py). The CREATE statements are safe to run again. The sales_bill (bill_date, branch_key)
-- index is declared in schema.sql; the ALTER adds it to databases created before it (skip it when
-- SHOW INDEX FROM sales_bill already lists ix_sales_bill_date_branch).
CREATE TABLE IF NOT EXISTS pnl_sales_daily (
  bill_date DATE NOT NULL,
  branch_key VARCHAR(3) NOT NULL,
  category VARCHAR(10) NOT NULL,
  amount DECIMAL(24,8) NOT NULL,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (bill_date, branch_key, category)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS pnl_report_cache (
  report_year SMALLINT UNSIGNED NOT NULL PRIMARY KEY,
  payload LONGTEXT NOT NULL,
  generated_at DATETIME(6) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

ALTER TABLE sales_bill ADD INDEX ix_sales_bill_date_branch (bill_date, branch_key);
