"""Run sales imports; optional CLI arguments: --month 11 --year 2026 [--force].

Past months are imported through the last day; the current month through yesterday.
--force re-scrapes every day even when already complete, e.g. to re-import corrected POS data:
python -m app.jobs.pos_sales_job --month 12 --year 2026 --force
"""

import argparse
import asyncio
import logging
from time import perf_counter
from datetime import date

from app.jobs.pnl_report_refresh import refresh_pnl_report
from app.logging_config import configure_logging

logger = logging.getLogger("app.jobs.pos_sales_job")


async def main(headless: bool = False, import_location: str = '', month: int = None, year: int = None,
               force: bool = False):
    log_path = configure_logging(log_file="pos-sales.log")
    started = perf_counter()
    logger.info("POS sales job started headless=%s location=%s force=%s log_file=%s",
                headless, import_location, force, log_path)
    scraper = None
    month = month or date.today().month
    year = year or date.today().year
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
    parser.add_argument('--month', type=int, choices=range(1, 13), help="Month (default: current month)")
    parser.add_argument('--year', type=int, choices=range(1, 10000), metavar="YEAR", help="Year (default: current year)")
    parser.add_argument('--force', action='store_true',
                        help="Re-scrape every day of the month, including days already marked complete")
    args = parser.parse_args(argv)
    asyncio.run(main(
        headless=True, import_location='backoffice',
        month=args.month, year=args.year, force=args.force,
    ))


if __name__ == '__main__':
    cli()