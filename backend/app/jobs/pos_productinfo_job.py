import logging
import asyncio
from time import perf_counter
from datetime import date

from app.logging_config import configure_logging

logger = logging.getLogger("app.jobs.pos_productinfo_job")

async def main(headless: bool = False, import_location: str = 'backoffice'):
    log_path = configure_logging(log_file="pos_productinfo_job.log")
    started  = perf_counter()
    logger.info("POS product info job started headless=%s location=%s log_file=%s", headless, import_location, log_path)
    scraper = None
    try:
        from app.engines.pos_scraper import POSScraper
        
        scraper = POSScraper(headless=headless, import_location=import_location)
        snapshot = await scraper.import_product_info()
        await asyncio.to_thread(
            scraper.tran_repo.upsert_product_monthly_snapshot,
            **snapshot,
        )
    except Exception as e:
        logger.exception("POS product info job failed elapsed_seconds=%.3f", perf_counter() - started)
        raise
    finally:
        if scraper is not None:
            try:
                await scraper.close()
            except Exception:
                logger.exception("POS browser cleanup failed elapsed_seconds=%.3f", perf_counter() - started)
                raise
    logger.info("POS product info job completed elapsed_seconds=%.3f", perf_counter() - started)

if __name__ == "__main__":
    asyncio.run(main(headless = True))
