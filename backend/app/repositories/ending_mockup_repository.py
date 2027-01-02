"""Branch/period state and replaceable POS closing stock snapshots."""

from datetime import date, timedelta
from decimal import Decimal

from app.repositories.recipe_repository import RecipeRepository

CARRY_FORWARD = "ใบยกยอดสินค้า"

CREATE_STATUS = """
CREATE TABLE IF NOT EXISTS ending_mockup_status (
    ending_date DATE NOT NULL,
    branchkey VARCHAR(10) NOT NULL,
    status ENUM('pending', 'mockup', 'unpriced', 'final') NOT NULL DEFAULT 'pending',
    row_count INT UNSIGNED NULL,
    checked_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    last_error TEXT NULL,
    PRIMARY KEY (ending_date, branchkey)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""
CREATE_LINES = """
CREATE TABLE IF NOT EXISTS ending_mockup_lines (
    ending_date DATE NOT NULL,
    branchkey VARCHAR(10) NOT NULL,
    line_no INT UNSIGNED NOT NULL,
    material_code VARCHAR(64) NOT NULL,
    material_name VARCHAR(255) NOT NULL,
    quantity DECIMAL(20,6) NOT NULL,
    material_unit VARCHAR(64) NOT NULL,
    unit_cost DECIMAL(20,2) NULL,
    PRIMARY KEY (ending_date, branchkey, line_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""
CREATE_MANUAL = """
CREATE TABLE IF NOT EXISTS ending_mockup_manual (
    ending_date DATE NOT NULL,
    branchkey VARCHAR(10) NOT NULL,
    PRIMARY KEY (ending_date, branchkey)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

MockupLine = tuple[str, str, Decimal, str, Decimal | None]


class EndingMockupRepository(RecipeRepository):
    def ensure_tables(self) -> None:
        self._execute(CREATE_STATUS)
        self._execute(CREATE_LINES)
        self._execute(CREATE_MANUAL)

    def pending_branches(self, ending_date: date, branchkeys: set[str], *,
                         include_manual: bool = False) -> tuple[set[str], int]:
        """Register configured branches and stop those with the next month's actual carry-forward."""
        if not branchkeys:
            return set(), 0
        keys = sorted(branchkeys)
        placeholders = ", ".join(["%s"] * len(keys))
        values = ", ".join(["(%s, %s)"] * len(keys))
        with self.transaction():
            self._execute(
                f"INSERT INTO ending_mockup_status (ending_date, branchkey) VALUES {values} "
                "ON DUPLICATE KEY UPDATE branchkey = branchkey",
                tuple(value for key in keys for value in (ending_date, key)),
            )
            _, finalized = self._execute(
                "UPDATE ending_mockup_status m JOIN shopinfo s ON s.branchkey = m.branchkey "
                "SET m.status = 'final', m.checked_at = CURRENT_TIMESTAMP(6), m.last_error = NULL "
                f"WHERE m.ending_date = %s AND m.branchkey IN ({placeholders}) AND m.status <> 'final' "
                "AND EXISTS (SELECT 1 FROM document_transactions d WHERE d.branch = s.branch "
                "AND d.document_type = %s AND d.document_date = %s)",
                (ending_date, *keys, CARRY_FORWARD, ending_date + timedelta(days=1)),
            )
            rows = self._all(
                "SELECT m.branchkey FROM ending_mockup_status m WHERE m.ending_date = %s "
                f"AND m.branchkey IN ({placeholders}) AND m.status <> 'final'"
                + ("" if include_manual else " AND NOT EXISTS (SELECT 1 FROM ending_mockup_manual x "
                   "WHERE x.ending_date = m.ending_date AND x.branchkey = m.branchkey)"),
                (ending_date, *keys),
            )
        return {row["branchkey"] for row in rows}, finalized

    def record_attempt(self, ending_date: date, branchkey: str, detail: str) -> None:
        """Record why this attempt did not replace the previous snapshot."""
        with self.transaction():
            self._execute(
                "UPDATE ending_mockup_status SET checked_at = CURRENT_TIMESTAMP(6), last_error = %s "
                "WHERE ending_date = %s AND branchkey = %s AND status <> 'final' "
                "AND NOT EXISTS (SELECT 1 FROM ending_mockup_manual x WHERE "
                "x.ending_date = ending_mockup_status.ending_date AND x.branchkey = ending_mockup_status.branchkey)",
                (detail, ending_date, branchkey),
            )

    def replace(self, ending_date: date, branchkey: str, lines: list[MockupLine],
                unpriced_count: int, *, manual: bool = False) -> tuple[bool, int | None]:
        with self.transaction():
            key = (ending_date, branchkey)
            state = self._one(
                "SELECT status, row_count FROM ending_mockup_status "
                "WHERE ending_date = %s AND branchkey = %s FOR UPDATE", key,
            )
            if state is None:
                raise RuntimeError(f"Missing ending mockup state for {ending_date} branch={branchkey}")
            if state["status"] == "final":
                return False, state["row_count"]
            if not manual and self._one(
                "SELECT branchkey FROM ending_mockup_manual WHERE ending_date = %s AND branchkey = %s FOR UPDATE",
                key,
            ):
                return False, state["row_count"]
            if manual:
                if self._one(
                    "SELECT d.document_no FROM document_transactions d JOIN shopinfo s ON s.branch = d.branch "
                    "WHERE s.branchkey = %s AND d.document_type = %s AND d.document_date = %s LIMIT 1",
                    (branchkey, CARRY_FORWARD, ending_date + timedelta(days=1)),
                ):
                    return False, state["row_count"]
                self._execute(
                    "INSERT INTO ending_mockup_manual (ending_date, branchkey) VALUES (%s, %s) "
                    "ON DUPLICATE KEY UPDATE branchkey = branchkey", key,
                )
            self._execute("DELETE FROM ending_mockup_lines WHERE ending_date = %s AND branchkey = %s", key)
            if lines:
                cursor = self.connection.cursor()
                try:
                    cursor.executemany(
                        "INSERT INTO ending_mockup_lines (ending_date, branchkey, line_no, material_code, "
                        "material_name, quantity, material_unit, unit_cost) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                        [(*key, line_no, *line) for line_no, line in enumerate(lines, 1)],
                    )
                finally:
                    cursor.close()
            self._execute(
                "UPDATE ending_mockup_status SET status = %s, row_count = %s, "
                "checked_at = CURRENT_TIMESTAMP(6), last_error = %s WHERE ending_date = %s AND branchkey = %s",
                ("unpriced" if unpriced_count else "mockup", len(lines),
                 f"{unpriced_count} rows without a resolved cost" if unpriced_count else None, *key),
            )
        return True, state["row_count"]
