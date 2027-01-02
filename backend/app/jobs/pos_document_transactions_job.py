"""Import all document groups for --month/--year (Gregorian, together) or the month of the day before --date YYYY-MM-DD.

Default month: the month of the day before the run date (Bangkok, app/jobs/job_period.py), so the
03:00 cron run on the 1st re-imports the previous month (December on 1 January) and the new month
starts on the 2nd.
Every document detail page is opened (V2). Only the selected month is replaced,
after all groups and documents succeed, in one transaction. Other months are
retained. Documents edited on the admin page /document-edits (document_overrides)
are kept as edited and not replaced. Failures roll back the replacement and are logged with tracebacks.
Carry-forward (ใบยกยอดสินค้า) lines are kept only for materials in the previous
month's ending_template (Central Kitchen: ck, other branches: branch); if that
template is missing the month is not imported.
After a successful import, Central Kitchen direct-receipt prices are recorded into
ingredient_prices (app.services.update_ingredient_prices) and recipes using changed prices are
recosted (central kitchen outputs get new prices), then zero material_cost
rows of the month are priced from ingredient_prices (app.services.update_document_prices).
Both email PRICE_ISSUE_REPORT_TO.
Set LOG_LEVEL=DEBUG to log every document page.
"""

import argparse
import asyncio
import logging
from datetime import date
from time import perf_counter

from app.jobs.job_period import add_period_arguments, job_period, parse_period_arguments
from app.jobs.pnl_report_refresh import refresh_pnl_report
from app.logging_config import configure_logging
from app.services import update_document_prices

logger = logging.getLogger("app.jobs.pos_document_transactions_job")


async def main(headless: bool = True, month: int = None, year: int = None, max_concurrency: int = 10,
               run_date: date | None = None):
    log_path = configure_logging(log_file="pos-document-transactions.log")
    started = perf_counter()
    month, year = job_period(month, year, run_date)
    logger.info(
        "POS document transactions job started month=%d year=%d concurrency=%d log_file=%s",
        month, year, max_concurrency, log_path,
    )
    scraper = None
    try:
        from app.engines.pos_scraper import POSScraper

        scraper = POSScraper(headless=headless, import_location='backoffice')
        await scraper.import_documents_transactions_V2(month=month, year=year, max_concurrency=max_concurrency)
    except Exception:
        logger.exception("POS document transactions job failed elapsed_seconds=%.3f", perf_counter() - started)
        raise
    finally:
        if scraper is not None:
            try:
                await scraper.close()
            except Exception:
                logger.exception("POS document transactions browser cleanup failed")
                raise
    try:
        from app.services import update_ingredient_prices

        receipts = await asyncio.to_thread(update_ingredient_prices.update_month, month, year)
        logger.info("POS ingredient prices synced prices=%d errors=%d", len(receipts.prices), len(receipts.errors))
        result = await asyncio.to_thread(update_document_prices.update_month, month, year)
        logger.info("POS document prices updated rows=%d issues=%d", result.updated, len(result.issues))
    except Exception:
        logger.exception("POS price update failed elapsed_seconds=%.3f", perf_counter() - started)
        raise
    # A January carry-forward also replaces the previous year's December closing stock.
    years = [year - 1, year] if month == 1 and year > 1 else [year]
    if month == 12:
        years.append(year + 1)
    await asyncio.to_thread(refresh_pnl_report, years)
    logger.info("POS document transactions job completed elapsed_seconds=%.3f", perf_counter() - started)


def cli(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Replace POS document transactions for one month.")
    add_period_arguments(parser)
    parser.add_argument('--concurrency', type=int, choices=range(1, 51), metavar="N", default=10,
                        help="Document detail pages opened at once (1-50, default: 10)")
    args = parse_period_arguments(parser, argv)
    asyncio.run(main(month=args.month, year=args.year, max_concurrency=args.concurrency, run_date=args.run_date))

if __name__ == '__main__':
    cli()