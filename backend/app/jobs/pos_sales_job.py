"""Run sales imports; optional CLI arguments: --month 11 --year 2026 (together) [--force] or --date 2027-01-01.

Default month: the month of the day before the run date (Bangkok, app/jobs/job_period.py), so the
03:00 cron run on the 1st still finishes the previous month (December on 1 January).
Past months are imported through the last day; the current month through yesterday.
--force re-scrapes every day even when already complete, e.g. to re-import corrected POS data:
python -m app.jobs.pos_sales_job --month 12 --year 2026 --force
"""

import argparse
import asyncio
import logging
from datetime import date
from time import perf_counter

from app.jobs.job_period import add_period_arguments, job_period, parse_period_arguments
from app.jobs.pnl_report_refresh import refresh_pnl_report
from app.logging_config import configure_logging

logger = logging.getLogger("app.jobs.pos_sales_job")


async def main(headless: bool = False, import_location: str = '', month: int = None, year: int = None,
               force: bool = False, run_date: date | None = None):
    log_path = configure_logging(log_file="pos-sales.log")
    started = perf_counter()
    month, year = job_period(month, year, run_date)
    logger.info("POS sales job started month=%d year=%d headless=%s location=%s force=%s log_file=%s",
                month, year, headless, import_location, force, log_path)
    scraper = None
    try:
        from app.engines.pos_scraper import POSScraper

        scraper = POSScraper(headless=headless, import_location=import_location)
        await scraper.import_update_sales(month=month, year=year, force=force)
    except Exception:
        logger.exception("POS sales job failed elapsed_seconds=%.3f", perf_counter() - started)
        raise
    finally:
        if scraper is not None:
            try:
                await scraper.close()
            except Exception:
                logger.exception("POS browser cleanup failed elapsed_seconds=%.3f", perf_counter() - started)
                raise
            # Days are committed one by one, so refresh after a failed run too.
            await asyncio.to_thread(refresh_pnl_report, [year])
    logger.info("POS sales job completed elapsed_seconds=%.3f", perf_counter() - started)

def cli(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Import POS sales for a month and year.")
    add_period_arguments(parser)
    parser.add_argument('--force', action='store_true',
                        help="Re-scrape every day of the month, including days already marked complete")
    args = parse_period_arguments(parser, argv)
    asyncio.run(main(
        headless=True, import_location='backoffice',
        month=args.month, year=args.year, force=args.force, run_date=args.run_date,
    ))

if __name__ == '__main__':
    cli()