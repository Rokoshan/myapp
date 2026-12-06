"""Scheduled Updated Ending and Import Ending Template to SQL

Cron starts this every end of the month on 29 or 30 ; the job is update ending counting template on pos side and import ending template to SQL for further using on p&l cost calculation system.

SQL import runs only after every POS template is saved and verified. template_date
is the run date; if the run month already has a template, it is fully replaced.
Import errors roll back the SQL transaction (including the replacement delete).
Success and failure are both emailed to
SYSTEM_ERROR_REPORT_TO (comma-separated; empty falls back to EMAIL). The success
email reports imported rows separately for CK and Branch. Failures are then
propagated; already saved POS changes are not rolled back.

--date YYYY-MM-DD (default: today, Asia/Bangkok) backfills a past run: materials are
taken from the 1st of the previous month through that date and template_date is that
date. --sql-only skips POS and only re-imports ending_template (POS holds a single
current template, so backfilling it would overwrite today's selection), e.g.
  docker compose run --rm scraper python -m app.jobs.pos_updated_ending_job --date 2026-10-31 --sql-only
"""

import argparse
import asyncio
import logging
from datetime import date
from time import perf_counter

from app.logging_config import configure_logging

logger = logging.getLogger("app.jobs.pos_updated_ending_job")


async def main(headless: bool = False, import_location: str = '',
               run_date: date | None = None, sql_only: bool = False):
    log_path = configure_logging(log_file="pos-updated-ending.log")
    started = perf_counter()
    logger.info(
        "POS updated ending job started headless=%s location=%s run_date=%s sql_only=%s log_file=%s",
        headless, import_location, run_date, sql_only, log_path,
    )
    scraper = None
    try:
        from app.engines.pos_scraper import POSScraper

        scraper = POSScraper(headless=headless, import_location=import_location)
        await scraper.update_ending(max_concurrency=5, max_attempts=3, run_date=run_date, sql_only=sql_only)
    except Exception:
        logger.exception("POS updated ending job failed elapsed_seconds=%.3f", perf_counter() - started)
        raise
    finally:
        if scraper is not None:
            try:
                await scraper.close()
            except Exception:
                logger.exception("POS updated ending browser cleanup failed elapsed_seconds=%.3f", perf_counter() - started)
                raise
    logger.info("POS updated ending job completed elapsed_seconds=%.3f", perf_counter() - started)

def cli(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Update the POS ending template and import ending_template.")
    parser.add_argument('--date', type=date.fromisoformat, metavar="YYYY-MM-DD",
                        help="Run date (default: today, Asia/Bangkok)")
    parser.add_argument('--sql-only', action='store_true',
                        help="Only re-import ending_template; do not update POS")
    args = parser.parse_args(argv)
    asyncio.run(main(headless=True, import_location='inventory', run_date=args.date, sql_only=args.sql_only))

if __name__ == '__main__':
    cli()