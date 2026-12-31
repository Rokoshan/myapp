"""Import all document groups for --month/--year (Gregorian, default: current).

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

from app.jobs.pnl_report_refresh import refresh_pnl_report
from app.logging_config import configure_logging
from app.services import update_document_prices

logger = logging.getLogger("app.jobs.pos_document_transactions_job")


async def main(headless: bool = True, month: int = None, year: int = None, max_concurrency: int = 10):
    log_path = configure_logging(log_file="pos-document-transactions.log")
    started = perf_counter()
    logger.info(
        "POS document transactions job started month=%s year=%s concurrency=%d log_file=%s",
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
    today = date.today()
    year, month = year or today.year, month or today.month
    # The month's closing stock is the next month's opening stock (also January of the next year).
    await asyncio.to_thread(refresh_pnl_report, [year, year + 1] if month == 12 else [year])
    logger.info("POS document transactions job completed elapsed_seconds=%.3f", perf_counter() - started)


def cli(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Replace POS document transactions for one month.")
    parser.add_argument('--month', type=int, choices=range(1, 13), help="Month (default: current month)")
    parser.add_argument('--year', type=int, choices=range(1, 10000), metavar="YEAR", help="Gregorian year (default: current year)")
    parser.add_argument('--concurrency', type=int, choices=range(1, 51), metavar="N", default=10,
                        help="Document detail pages opened at once (1-50, default: 10)")
    args = parser.parse_args(argv)
    asyncio.run(main(month=args.month, year=args.year, max_concurrency=args.concurrency))

if __name__ == '__main__':
    cli()