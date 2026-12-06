"""Run sales imports; optional CLI arguments: --month 11 --year 2026.

Past months are imported through the last day; the current month through yesterday.
"""

import argparse
import asyncio
import logging
from time import perf_counter
from datetime import date

from app.logging_config import configure_logging

logger = logging.getLogger("app.jobs.pos_sales_job")


async def main(headless: bool = False, import_location: str = '', month: int = None, year: int = None):
    log_path = configure_logging(log_file="pos-sales.log")
    started = perf_counter()
    logger.info("POS sales job started headless=%s location=%s log_file=%s", headless, import_location, log_path)
    scraper = None
    month = month or date.today().month
    year = year or date.today().year
    try:
        from app.engines.pos_scraper import POSScraper

        scraper = POSScraper(headless=headless, import_location=import_location)
        await scraper.import_update_sales(month=month, year=year)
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
    logger.info("POS sales job completed elapsed_seconds=%.3f", perf_counter() - started)


def cli(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Import POS sales for a month and year.")
    parser.add_argument('--month', type=int, choices=range(1, 13), help="Month (default: current month)")
    parser.add_argument('--year', type=int, choices=range(1, 10000), metavar="YEAR", help="Year (default: current year)")
    args = parser.parse_args(argv)
    asyncio.run(main(
        headless=True, import_location='backoffice',
        month=args.month, year=args.year,
    ))


if __name__ == '__main__':
    cli()