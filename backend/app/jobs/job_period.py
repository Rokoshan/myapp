"""Month/year of the daily POS import jobs, which cron runs after midnight (Asia/Bangkok).

Without --month the job imports the month of the day before the run date, so the 03:00 run on
1 January 2027 still imports December 2026 (its last day), and the run on 2 January imports January.
--date YYYY-MM-DD replaces the run date (default: today in Bangkok), e.g. --date 2027-01-01 -> 12/2026.
--month/--year select the month directly; they must be given together (so a run near a year boundary never
mixes a chosen month with a guessed year) and cannot be combined with --date.
"""

import argparse
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

BANGKOK = ZoneInfo("Asia/Bangkok")


def bangkok_today() -> date:
    return datetime.now(BANGKOK).date()


def job_period(month: int | None = None, year: int | None = None,
               run_date: date | None = None) -> tuple[int, int]:
    """(month, year) to import: the given pair, else the month of the day before run_date."""
    if (month is None) != (year is None):
        raise ValueError("month and year must be given together")
    if month is not None:
        return month, year
    day = (run_date or bangkok_today()) - timedelta(days=1)
    return day.month, day.year


def add_period_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--month", type=int, choices=range(1, 13),
                        help="Month, with --year (default: month of the day before --date, Bangkok)")
    parser.add_argument("--year", type=int, choices=range(1, 10000), metavar="YEAR",
                        help="Gregorian year, with --month (default: year of the day before --date, Bangkok)")
    parser.add_argument("--date", type=date.fromisoformat, metavar="YYYY-MM-DD", dest="run_date",
                        help="Run date (default: today, Bangkok); imports the month of the previous day, "
                             "so a run on the 1st imports the previous month")


def parse_period_arguments(parser: argparse.ArgumentParser, argv: list[str] | None) -> argparse.Namespace:
    args = parser.parse_args(argv)
    if (args.month is None) != (args.year is None):
        parser.error("--month and --year must be given together")
    if args.run_date is not None and args.month is not None:
        parser.error("--date cannot be combined with --month/--year")
    return args
