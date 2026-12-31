"""Import POS stock-only reports into stock_only for every branch.

Only branch-days missing from stock_only / stock_only_import_status are scraped,
through yesterday (Asia/Bangkok), so cron can safely rerun it. Days without data
are logged as "ไม่มีข้อมูล" and recorded so they are not scraped again.
Default month/year: the month of yesterday in Bangkok time, so a run on the 1st
still imports the last day of the previous month.

Usage:
  python -m app.jobs.pos_stockonly_job
  python -m app.jobs.pos_stockonly_job --month 11 --year 2026 --concurrency 5 --attempts 3
"""

import argparse
import asyncio
import logging
from datetime import datetime, timedelta
from time import perf_counter
from zoneinfo import ZoneInfo

from app.jobs.pnl_report_refresh import refresh_pnl_report
from app.logging_config import configure_logging

logger = logging.getLogger("app.jobs.pos_stockonly_job")
BANGKOK = ZoneInfo("Asia/Bangkok")


def default_month_year() -> tuple[int, int]:
    yesterday = datetime.now(BANGKOK).date() - timedelta(days=1)
    return yesterday.month, yesterday.year


async def main(headless: bool = True, month: int = None, year: int = None,
               max_concurrency: int = 5, max_attempts: int = 3):
    log_path = configure_logging(log_file="pos-stockonly.log")
    default_month, default_year = default_month_year()
    month = month or default_month
    year = year or default_year
    started = perf_counter()
    logger.info(
        "POS stock-only job started month=%d year=%d concurrency=%d attempts=%d log_file=%s",
        month, year, max_concurrency, max_attempts, log_path,
    )
    scraper = None
    try:
        from app.engines.pos_scraper import POSScraper

        scraper = POSScraper(headless=headless, import_location='backoffice')
        imported = await scraper.import_stockonly(
            year=year, month=month, max_concurrency=max_concurrency, max_attempts=max_attempts,
        )
    except Exception:
        logger.exception("POS stock-only job failed elapsed_seconds=%.3f", perf_counter() - started)
        raise
    finally:
        if scraper is not None:
            try:
                await scraper.close()
            except Exception:
                logger.exception("POS stock-only browser cleanup failed")
                raise
            # Branch-days are committed one by one, so refresh after a failed run too.
            await asyncio.to_thread(refresh_pnl_report, [year])
    logger.info(
        "POS stock-only job completed branches=%d rows=%d elapsed_seconds=%.3f",
        len(imported), sum(len(rows) for rows in imported.values()), perf_counter() - started,
    )


def cli(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Import missing POS stock-only branch-days for one month.")
    parser.add_argument('--month', type=int, choices=range(1, 13), help="Month (default: month of yesterday, Bangkok)")
    parser.add_argument('--year', type=int, choices=range(1, 10000), metavar="YEAR",
                        help="Gregorian year (default: year of yesterday, Bangkok)")
    parser.add_argument('--concurrency', type=int, choices=range(1, 21), metavar="N", default=5,
                        help="Report pages opened at once (1-20, default: 5)")
    parser.add_argument('--attempts', type=int, choices=range(1, 11), metavar="N", default=3,
                        help="Attempts per branch-day (1-10, default: 3)")
    args = parser.parse_args(argv)
    asyncio.run(main(month=args.month, year=args.year,
                     max_concurrency=args.concurrency, max_attempts=args.attempts))

if __name__ == '__main__':
    cli()
