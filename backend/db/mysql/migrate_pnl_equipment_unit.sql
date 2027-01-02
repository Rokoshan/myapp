-- Before deploying, run once on existing pnl_equipment_lines tables that do not yet have the unit column.
-- Fresh installations already include the column; existing rows keep a NULL unit.
ALTER TABLE pnl_equipment_lines
    ADD COLUMN unit VARCHAR(25) NULL AFTER quantity;
