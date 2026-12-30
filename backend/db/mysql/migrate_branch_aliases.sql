-- Branch names used by each P&L source, mapped to shopinfo.branchkey. Re-runnable.
CREATE TABLE IF NOT EXISTS branch_aliases (
    source VARCHAR(30) NOT NULL,   -- 'petty_cash', 'rental', 'salary', 'branch_expense'
    alias VARCHAR(100) NOT NULL,
    branchkey VARCHAR(2) NOT NULL,
    PRIMARY KEY (source, alias),
    FOREIGN KEY (branchkey) REFERENCES shopinfo (branchkey)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
INSERT INTO branch_aliases (source, alias, branchkey) VALUES
    ('petty_cash', 'AllSeasons', '5'), -- ชื่อสาขาในไฟล์ petty_cash
    ('petty_cash', 'Silom',      '11'),
    ('petty_cash', 'Rama9',      '3'),
    ('petty_cash', 'Siam',     '12'),
    ('petty_cash', 'Terminal21', '7'),
    ('petty_cash', 'Icon',      '13'),
    ('petty_cash', 'Mercury',     '6'),
    ('petty_cash', 'OneBangkok', '14'),
    ('petty_cash', 'Rama3', '10'),
    ('rental',     'AS',   '5'),   -- ชื่อแผ่นในไฟล์ค่าเช่า
    ('rental',     'SLM',   '11'),
    ('rental',     'R9', '3'),
    ('rental',     'SDC', '12'),
    ('rental',     'T21', '7'),
    ('rental',     'ICS', '13'),
    ('rental',     'MV', '6'),
    ('rental',     'One Bkk', '14'),
    ('rental',     'TR3', '10'),
    ('rental',     'CK', '1'),
    ('salary',     'All Season', '5'),  -- ชื่อในไฟล์เงินเดือน
    ('salary',     'Silom Complex', '11'),
    ('salary',     'Central Rama 9', '3'),
    ('salary',     'Siam Discovery', '12'),
    ('salary',     'Terminal 21', '7'),
    ('salary',     'Icon Siam', '13'),
    ('salary',     'Mercury Ville', '6'),
    ('salary',     'One Bangkok', '14'),
    ('salary',     'Terminal21 Rama3', '10'),
    ('salary',     'ส่วนกลาง', '1'),
    ('branch_expense', 'ASS', '5'),  -- รหัสสาขาในไฟล์ค่าใช้จ่ายประจำเดือนของสาขา
    ('branch_expense', 'SLM', '11'),
    ('branch_expense', 'RM9', '3'),
    ('branch_expense', 'SDC', '12'),
    ('branch_expense', 'T21', '7'),
    ('branch_expense', 'ICS', '13'),
    ('branch_expense', 'MCR', '6'),
    ('branch_expense', 'OBK', '14'),
    ('branch_expense', 'TR3', '10')
ON DUPLICATE KEY UPDATE branchkey = VALUES(branchkey);
