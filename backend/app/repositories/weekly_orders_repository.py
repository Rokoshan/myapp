"""Read-only delivery reports; quantities remain decimal strings in the API."""

import calendar
from datetime import date, datetime, timedelta
from decimal import Decimal

from pydantic import BaseModel

EXCLUDED_REPORT_BRANCH = "Central Kitchen"

class WeeklyOrderItem(BaseModel):
    material_code: str
    material_name: str
    material_unit: str
    quantities: list[Decimal]


class WeeklyOrderBranch(BaseModel):
    branch: str
    items: list[WeeklyOrderItem]


class WeeklyOrdersReport(BaseModel):
    year: int
    month: int
    week: int
    days: list[date]
    branches: list[WeeklyOrderBranch]
    totals: list[WeeklyOrderItem]


def delivery_week(year: int, month: int, week: int) -> list[date]:
    """Week 1 contains the month's first day, including a preceding month/year."""
    first = date(year, month, 1)
    monday = first - timedelta(days=first.weekday())
    last = date(year, month, calendar.monthrange(year, month)[1])
    count = (last - monday).days // 7 + 1
    if not 1 <= week <= count:
        raise ValueError(f"week must be between 1 and {count} for this month")
    start = monday + timedelta(weeks=week - 1)
    return [start + timedelta(days=offset) for offset in range(6)]


def report_period(monday: date) -> tuple[int, int, int]:
    """(year, month, week) of a Monday-Saturday delivery week, named by its Saturday's month.

    For example Monday 2026-11-30 is December 2026 week 1, as in the report page.
    """
    if monday.weekday() != 0:
        raise ValueError("delivery week must start on a Monday")
    saturday = monday + timedelta(days=5)
    first = date(saturday.year, saturday.month, 1)
    week = (monday - (first - timedelta(days=first.weekday()))).days // 7 + 1
    return saturday.year, saturday.month, week


class WeeklyOrderRunsRepository:
    """Per-delivery-week job state so cron reruns resume instead of repeating finished work.

    status: pending (not imported yet) -> imported (data saved, report not sent) -> completed.
    failed means the last allowed attempt of the week did not import.
    weekly_order_missing_branches keeps branches without an order in the latest attempt; an admin
    may mark them skipped (intentionally not ordering) so later attempts import without them.
    Times are stored as Asia/Bangkok local DATETIME values.
    """

    LOCK_NAME = "pos_weekly_order_job"
    CREATE_TABLE = (
        "CREATE TABLE IF NOT EXISTS weekly_order_runs ("
        " delivery_week_start DATE NOT NULL PRIMARY KEY,"
        " status ENUM('pending','imported','completed','failed') NOT NULL DEFAULT 'pending',"
        " attempts INT UNSIGNED NOT NULL DEFAULT 0,"
        " last_error VARCHAR(1000) NULL,"
        " imported_at DATETIME NULL,"
        " report_sent_at DATETIME NULL,"
        " updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"
        ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
    )
    CREATE_MISSING_BRANCHES_TABLE = (
        "CREATE TABLE IF NOT EXISTS weekly_order_missing_branches ("
        " delivery_week_start DATE NOT NULL,"
        " branch VARCHAR(25) NOT NULL,"
        " detected_at DATETIME NOT NULL,"
        " skipped_by VARCHAR(64) NULL,"
        " skipped_at DATETIME NULL,"
        " PRIMARY KEY (delivery_week_start, branch)"
        ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
    )

    def __init__(self, client):
        self.client = client

    def ensure_table(self) -> None:
        with self.client.get_cursor() as cursor:
            cursor.execute(self.CREATE_TABLE)
            cursor.execute(self.CREATE_MISSING_BRANCHES_TABLE)

    def record_missing_branches(self, week_start: date, branches: list[str], detected_at: datetime) -> None:
        """Keep unskipped rows equal to `branches`; skipped rows stay as the admin's decision."""
        with self.client.get_cursor() as cursor:
            placeholders = ", ".join(["%s"] * len(branches))
            cursor.execute(
                "DELETE FROM weekly_order_missing_branches WHERE delivery_week_start = %s AND skipped_by IS NULL"
                + (f" AND branch NOT IN ({placeholders})" if branches else ""),
                (week_start, *branches),
            )
            if branches:
                cursor.executemany(
                    "INSERT IGNORE INTO weekly_order_missing_branches (delivery_week_start, branch, detected_at) "
                    "VALUES (%s, %s, %s)",
                    [(week_start, branch, detected_at) for branch in branches],
                )

    def missing_branches(self, week_start: date) -> list[dict]:
        with self.client.get_cursor() as cursor:
            cursor.execute(
                "SELECT branch, detected_at, skipped_by, skipped_at FROM weekly_order_missing_branches "
                "WHERE delivery_week_start = %s ORDER BY branch",
                (week_start,),
            )
            return cursor.fetchall()

    def skipped_branches(self, week_start: date) -> set[str]:
        return {row["branch"] for row in self.missing_branches(week_start) if row["skipped_by"]}

    def set_skipped(self, week_start: date, branches: list[str], username: str | None,
                    at: datetime | None) -> None:
        """Mark branches skipped by `username`, or back to waiting when username is None."""
        with self.client.get_cursor() as cursor:
            cursor.execute(
                "UPDATE weekly_order_missing_branches SET skipped_by = %s, skipped_at = %s "
                f"WHERE delivery_week_start = %s AND branch IN ({', '.join(['%s'] * len(branches))})",
                (username, at if username else None, week_start, *branches),
            )

    def status(self, week_start: date) -> str | None:
        with self.client.get_cursor() as cursor:
            cursor.execute(
                "SELECT status FROM weekly_order_runs WHERE delivery_week_start = %s", (week_start,),
            )
            row = cursor.fetchone()
        return row["status"] if row else None

    def record_attempt(self, week_start: date, status: str, error: str | None = None) -> None:
        with self.client.get_cursor() as cursor:
            cursor.execute(
                "INSERT INTO weekly_order_runs (delivery_week_start, status, attempts, last_error, imported_at) "
                "VALUES (%s, %s, 1, %s, IF(%s = 'imported', NOW(), NULL)) AS new "
                "ON DUPLICATE KEY UPDATE attempts = weekly_order_runs.attempts + 1, status = new.status, "
                "last_error = new.last_error, "
                "imported_at = COALESCE(new.imported_at, weekly_order_runs.imported_at)",
                (week_start, status, error[:1000] if error else None, status),
            )

    def mark_completed(self, week_start: date) -> None:
        with self.client.get_cursor() as cursor:
            cursor.execute(
                "UPDATE weekly_order_runs SET status = 'completed', report_sent_at = NOW(), last_error = NULL "
                "WHERE delivery_week_start = %s",
                (week_start,),
            )

    def try_lock(self, connection) -> bool:
        """Session lock held by `connection`; prevents overlapping cron runs."""
        cursor = connection.cursor()
        try:
            cursor.execute("SELECT GET_LOCK(%s, 0)", (self.LOCK_NAME,))
            return cursor.fetchone()[0] == 1
        finally:
            cursor.close()


class WeeklyOrdersRepository:
    def __init__(self, client):
        self.client = client

    def report(self, year: int, month: int, week: int) -> WeeklyOrdersReport:
        days = delivery_week(year, month, week)
        with self.client.get_cursor() as cursor:
            # Include configured branches with no deliveries and historical order branches.
            cursor.execute(
                "SELECT branch FROM shopinfo WHERE branch IS NOT NULL AND branch <> '' "
                "AND branch <> %s UNION SELECT DISTINCT branch FROM weekly_orders "
                "WHERE branch <> %s ORDER BY branch",
                (EXCLUDED_REPORT_BRANCH, EXCLUDED_REPORT_BRANCH),
            )
            branches = {row["branch"]: {} for row in cursor.fetchall()}
            cursor.execute(
                "SELECT branch, delivery_date, material_code, material_unit, "
                "MAX(material_name) AS material_name, SUM(qty) AS qty "
                "FROM weekly_orders WHERE delivery_date BETWEEN %s AND %s AND branch <> %s "
                "GROUP BY branch, delivery_date, material_code, material_unit "
                "ORDER BY branch, material_code, material_unit, delivery_date",
                (days[0], days[-1], EXCLUDED_REPORT_BRANCH),
            )
            rows = cursor.fetchall()

        totals, names = {}, {}
        for row in rows:
            key = (row["material_code"], row["material_unit"])
            names[key] = max(names.get(key, ""), row["material_name"])
            day_index = (row["delivery_date"] - days[0]).days
            quantity = Decimal(row["qty"])
            quantities = branches.setdefault(row["branch"], {}).setdefault(key, [Decimal(0)] * 6)
            quantities[day_index] += quantity
            totals.setdefault(key, [Decimal(0)] * 6)[day_index] += quantity

        def items(values):
            return [
                WeeklyOrderItem(
                    material_code=code, material_name=names[(code, unit)],
                    material_unit=unit, quantities=quantities,
                )
                for (code, unit), quantities in sorted(values.items())
            ]

        return WeeklyOrdersReport(
            year=year, month=month, week=week, days=days,
            branches=[
                WeeklyOrderBranch(branch=branch, items=items(values))
                for branch, values in sorted(branches.items())
            ],
            totals=items(totals),
        )
