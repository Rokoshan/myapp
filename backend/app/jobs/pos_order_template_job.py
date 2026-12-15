"""Daily POS order template sync (ck, store, market, weekly) for cron.

Each template is rewritten only when its content hash changed, so cron can rerun it safely. Every run then
upserts material_order_from_monthly for the current Bangkok month (rows are updated, never deleted).
Templates that loaded are saved even if another failed; the job then exits 1 (0 when all succeeded).

Usage:
  python -m app.jobs.pos_order_template_job
  python -m app.jobs.pos_order_template_job --template ck --template weekly --concurrency 2
  python -m app.jobs.pos_order_template_job --dry-run      # scrape and log counts, do not save

crontab (daily 05:30 server time; use absolute paths, cron has a minimal PATH):
  30 5 * * * cd /path/to/backend && /path/to/venv/bin/python -m app.jobs.pos_order_template_job >> logs/pos_order_template_cron.log 2>&1
Job log: backend/logs/pos_order_template_job.log; the cron log only catches output before logging starts.
"""

import argparse
import asyncio
import logging
from time import perf_counter

from app.logging_config import configure_logging
from app.services.order_templates import POS_ORDERFROMS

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
        # Every run, so a new month gets its rows even when no template changed.
        with repository.transaction():
            count = repository.upsert_monthly()
        logger.info("Monthly orderfrom upserted rowcount=%d", count)
    return failures


async def main(headless: bool = True, import_location: str = "inventory", template_types: list[str] | None = None,
               max_concurrency: int = 4, dry_run: bool = False):
    log_path = configure_logging(log_file="pos_order_template_job.log")
    started = perf_counter()
    logger.info("POS order template job started templates=%s concurrency=%d dry_run=%s headless=%s log_file=%s",
                ",".join(template_types or POS_ORDERFROMS), max_concurrency, dry_run, headless, log_path)
    scraper = None
    try:
        from app.engines.pos_scraper import POSScraper

        scraper = POSScraper(headless=headless, import_location=import_location)
        templates, failures = await scraper.import_order_template(
            max_concurrency=max_concurrency, template_types=template_types)
        if dry_run:
            for orderfrom, rows in templates.items():
                logger.info("Dry run: order template %s rows=%d (not saved)", orderfrom, len(rows))
        else:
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


def cli(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Sync POS order templates (saved only when a template changed).")
    parser.add_argument("--template", action="append", choices=POS_ORDERFROMS, dest="templates",
                        help="Template to sync; repeat for several (default: all)")
    parser.add_argument("--concurrency", type=int, choices=range(1, 5), metavar="N", default=4,
                        help="Templates scraped at once (1-4, default: 4)")
    parser.add_argument("--dry-run", action="store_true", help="Scrape and log row counts without saving")
    parser.add_argument("--headed", action="store_true", help="Show the browser (debugging; not for cron)")
    args = parser.parse_args(argv)
    templates = list(dict.fromkeys(args.templates)) if args.templates else None
    try:
        asyncio.run(main(headless=not args.headed, template_types=templates,
                         max_concurrency=args.concurrency, dry_run=args.dry_run))
    except Exception:
        # Already logged with traceback; a non-zero exit lets cron/monitoring detect the failure.
        raise SystemExit(1)


if __name__ == "__main__":
    cli()
