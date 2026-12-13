"""Daily POS order template sync: python -m app.jobs.pos_order_template_job

Each template (ck, store, market, weekly) is rewritten only when its content hash changed.
Templates that loaded are saved even if another failed; the job then exits non-zero.
"""

import asyncio
import logging
from time import perf_counter

from app.logging_config import configure_logging

logger = logging.getLogger("app.jobs.pos_order_template_job")


def save_templates(templates: dict[str, list[dict]]) -> dict[str, str]:
    """Sync each template; returns {orderfrom: error} for templates that could not be saved."""
    from app.repositories.order_template_repository import OrderTemplateRepository
    from app.repositories.recipe_repository import open_connection

    failures = {}
    with open_connection() as connection:
        repository = OrderTemplateRepository(connection)
        for orderfrom, rows in templates.items():
            try:
                result = repository.sync_template(orderfrom, rows)
            except ValueError as error:
                logger.error("Order template %s not saved: %s", orderfrom, error)
                failures[orderfrom] = str(error)
                continue
            logger.info("Order template %s %s items=%s added=%s removed=%s updated=%s", orderfrom,
                        "changed" if result["changed"] else "unchanged", result["item_count"],
                        result["added"], result["removed"], result["updated"])
    return failures


async def main(headless: bool = False, import_location: str = "inventory"):
    log_path = configure_logging(log_file="pos_order_template_job.log")
    started = perf_counter()
    logger.info("POS order template job started headless=%s log_file=%s", headless, log_path)
    scraper = None
    try:
        from app.engines.pos_scraper import POSScraper

        scraper = POSScraper(headless=headless, import_location=import_location)
        templates, failures = await scraper.import_order_template()
        if templates:
            failures.update(await asyncio.to_thread(save_templates, templates))
        if failures:
            raise RuntimeError("Order templates not loaded: " + "; ".join(f"{k}={v}" for k, v in failures.items()))
    except Exception:
        logger.exception("POS order template job failed elapsed_seconds=%.3f", perf_counter() - started)
        raise
    finally:
        if scraper is not None:
            try:
                await scraper.close()
            except Exception:
                logger.exception("POS browser cleanup failed elapsed_seconds=%.3f", perf_counter() - started)
                raise
    logger.info("POS order template job completed elapsed_seconds=%.3f", perf_counter() - started)


if __name__ == "__main__":
    asyncio.run(main(headless=True))
