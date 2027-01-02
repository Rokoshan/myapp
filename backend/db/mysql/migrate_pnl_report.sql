-- Branch keys of the HaveAZeed P&L dashboard (BRANCH_KEYS), used by /api/v1/pnl-report as the branch key.
-- Requires migrate_branch_aliases.sql. Safe to run again.
INSERT IGNORE INTO branch_aliases (source, alias, branchkey) VALUES
 ('dashboard', 'Terminal', '7'),
 ('dashboard', 'Mercury', '6'),
 ('dashboard', 'Rama9', '3'),
 ('dashboard', 'AllSeasons', '5'),
 ('dashboard', 'Rama3', '10'),
 ('dashboard', 'Silom', '11'),
 ('dashboard', 'Discovery', '12'),
 ('dashboard', 'Icon', '13'),
 ('dashboard', 'OneBangkok', '14');

-- Restaurant equipment records (Records page, admin only) booked in exp_equipment before VAT.
-- The API also creates this table on first use (app/repositories/pnl_equipment_repository.py).
-- For existing installations without the unit column, apply migrate_pnl_equipment_unit.sql before deploying.
CREATE TABLE IF NOT EXISTS pnl_equipment_lines (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  branchkey VARCHAR(10) NOT NULL,
  entry_date DATE NOT NULL,
  item_name VARCHAR(255) NOT NULL,
  quantity DECIMAL(12,3) NOT NULL,
  unit VARCHAR(25) NULL,
  unit_price DECIMAL(14,2) NOT NULL,
  total DECIMAL(14,2) NOT NULL,
  has_vat TINYINT(1) NOT NULL DEFAULT 0,
  note VARCHAR(500) NULL,
  created_by VARCHAR(64) NULL,
  updated_by VARCHAR(64) NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  KEY ix_pnl_equipment_date (entry_date, branchkey)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
