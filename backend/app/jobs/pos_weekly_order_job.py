"""Scheduled weekly orders import, then email next week's delivery report as PDF.

Cron starts this every 2 hours; the job itself decides whether there is work to do:
- Works only Wednesday-Saturday, from 08:00 until 20:00 Asia/Bangkok.
- Scrapes this week's POS purchase orders. If any document has an error, none exist, or any
  shopinfo branch (except Central Kitchen) has no document, nothing is imported, the errors are
  emailed to WEEKLY_ORDERS_ERROR_TO and the next cron run retries.
- Branches without a document are saved in weekly_order_missing_branches. The error email links admins
  to PORTAL_URL (default https://PORTAL_DOMAIN) /weekly-orders/missing-branches (wait, or confirm the branch is
  not ordering). Confirmed branches are not required from the next run on; nothing runs immediately.
- When every document is valid, all are imported into weekly_orders, the Monday-Saturday
  delivery report for next week is emailed as PDF to WEEKLY_ORDERS_REPORT_TO, and the week is
  marked completed, so later runs do nothing until next Wednesday.
- If the report email fails after a successful import, the next run only resends the report.
- The Saturday run after 18:00 is the last attempt; a failure then marks the week failed.
Recipients are comma-separated; empty sends to EMAIL. State is kept in weekly_order_runs.

Manual run (ignores the day/time window and a failed week): python -m app.jobs.pos_weekly_order_job --force
"""

import argparse
import asyncio
import logging
import os
from datetime import date, datetime, time, timedelta
from time import perf_counter
from uuid import uuid4
from zoneinfo import ZoneInfo

from app.logging_config import configure_logging

logger = logging.getLogger("app.jobs.pos_weekly_order_job")

BANGKOK = ZoneInfo("Asia/Bangkok")
RUN_WEEKDAYS = (2, 3, 4, 5)  # Wednesday-Saturday
START, CUTOFF = time(8), time(20)
RETRY_INTERVAL = timedelta(hours=2)
DEFAULT_PORTAL_DOMAIN = "haveazeed-portal.dynns.com"
MONTHS = ["January", "February", "March", "April", "May", "June", "July",
        "August", "September", "October", "November", "December"]


def delivery_week_start(today: date) -> date:
    """Monday of the delivery week after `today`."""
    return today + timedelta(days=7 - today.weekday())


def in_window(now: datetime) -> bool:
    return now.weekday() in RUN_WEEKDAYS and START <= now.time() < CUTOFF


def next_attempt(now: datetime) -> datetime | None:
    """Approximate next cron attempt for this delivery week, or None after the last one."""
    candidate = now + RETRY_INTERVAL
    if candidate.date() == now.date() and candidate.time() < CUTOFF:
        return candidate
    following = now.date() + timedelta(days=1)
    if following.weekday() not in RUN_WEEKDAYS:
        return None
    return datetime.combine(following, START, tzinfo=now.tzinfo)


def thai_date(value: date) -> str:
    return f"{value.day}/{value.month}/{value.year + 543}"


def _retry_note(now: datetime) -> str:
    following = next_attempt(now)
    if following is None:
        return ("นี่คือรอบสุดท้ายของสัปดาห์นี้ ข้อมูลยังไม่ถูกนำเข้าและจะไม่ลองใหม่จนถึงวันพุธหน้า "
                "กรุณาแก้ไขเอกสารใน POS แล้วรัน: python -m app.jobs.pos_weekly_order_job --force")
    return (f"ระบบจะลองดึงข้อมูลใหม่ประมาณ {following:%d/%m/%Y %H:%M} น. "
            "กรุณาแก้ไขเอกสารใน POS ก่อนเวลาดังกล่าว ยังไม่มีการนำเข้าข้อมูลใดๆ จนกว่าจะไม่พบ error")


def _respond_url(week_start: date) -> str:
    # Same domain fallback as Caddy, so the buttons survive a container started without PORTAL_URL.
    portal = os.environ.get("PORTAL_URL", "").strip().rstrip("/")
    if not portal:
        portal = f"https://{os.environ.get('PORTAL_DOMAIN', '').strip() or DEFAULT_PORTAL_DOMAIN}"
    return f"{portal}/weekly-orders/missing-branches?week={week_start.isoformat()}"


def _send(receivers_env: str, subject: str, body: str, html_body: str | None = None, attachments=None) -> None:
    from app.services.sending_email import EmailSender, recipients_from_env

    EmailSender(recipients_from_env(receivers_env)).send_email(subject, body, html_body, attachments=attachments)


async def _scrape_and_import(now: datetime, run_id: str, concurrency: int, headless: bool,
                             skipped_branches: set[str]) -> dict:
    from app.engines.pos_scraper import POSScraper

    scraper = POSScraper(headless=headless, import_location='inventory')
    try:
        return await scraper.import_weekly_orders(
            run_id=run_id, year=now.year, max_concurrency=concurrency, current_date=now.date(),
            skipped_branches=skipped_branches,
        )
    finally:
        try:
            await scraper.close()
        except Exception:
            logger.exception("POS weekly orders browser cleanup failed run_id=%s", run_id)


async def _send_report(client, week_start: date, run_id: str) -> None:
    from app.repositories.weekly_orders_repository import WeeklyOrdersRepository, report_period
    from app.services.weekly_orders_pdf import render_weekly_orders_pdf

    year, month, week = report_period(week_start)
    report = WeeklyOrdersRepository(client).report(year, month, week).model_dump(mode="json")
    pdf = await asyncio.to_thread(render_weekly_orders_pdf, report)
    period = f"{MONTHS[month - 1]} - {week} ({thai_date(week_start)}–{thai_date(week_start + timedelta(days=5))})"
    body = (f"รายงานจัดส่งรายสัปดาห์ {period}\n"
            f"ทุกสาขา {len(report['branches'])} สาขา ดูรายละเอียดในไฟล์ PDF ที่แนบมา")
    await asyncio.to_thread(
        _send, "WEEKLY_ORDERS_REPORT_TO", f"[Weekly Orders] รายงานจัดส่ง {period}", body,
        attachments=[(f"weekly-orders-{year}-{month:02d}-week{week}.pdf", pdf)],
    )
    logger.info("Weekly orders report emailed run_id=%s year=%d month=%d week=%d bytes=%d",
                run_id, year, month, week, len(pdf))


async def main(now: datetime | None = None, force: bool = False, max_concurrency: int = 5,
            headless: bool = True) -> str:
    """Returns the outcome: skipped, locked, already_completed, gave_up, errors or completed."""
    log_path = configure_logging(log_file="pos-weekly-orders.log")
    now = now or datetime.now(BANGKOK)
    run_id = uuid4().hex[:12]
    started = perf_counter()
    week_start = delivery_week_start(now.date())
    logger.info("POS weekly orders job started run_id=%s now=%s delivery_week=%s force=%s log_file=%s",
                run_id, now.isoformat(timespec="minutes"), week_start, force, log_path)
    if not force and not in_window(now):
        logger.info("POS weekly orders job skipped run_id=%s reason=outside_window", run_id)
        return "skipped"

    from app.db import mysql_client
    from app.repositories.weekly_orders_repository import WeeklyOrderRunsRepository

    runs = WeeklyOrderRunsRepository(mysql_client)
    with mysql_client.get_connection() as lock_connection:
        if not runs.try_lock(lock_connection):
            logger.warning("POS weekly orders job skipped run_id=%s reason=previous_run_still_active", run_id)
            return "locked"
        runs.ensure_table()
        status = runs.status(week_start)
        if status == "completed":
            logger.info("POS weekly orders job skipped run_id=%s reason=already_completed", run_id)
            return "already_completed"
        if status == "failed" and not force:
            logger.info("POS weekly orders job skipped run_id=%s reason=week_failed", run_id)
            return "gave_up"

        if status != "imported":
            final = next_attempt(now) is None
            try:
                result = await _scrape_and_import(now, run_id, max_concurrency, headless,
                                                  runs.skipped_branches(week_start))
            except Exception as exc:
                logger.exception("POS weekly orders scraping failed run_id=%s", run_id)
                runs.record_attempt(week_start, "failed" if final else "pending", f"{type(exc).__name__}: {exc}")
                try:
                    await asyncio.to_thread(
                        _send, "WEEKLY_ORDERS_ERROR_TO", "[Weekly Orders] ดึงข้อมูลจาก POS ไม่สำเร็จ",
                        f"เกิดข้อผิดพลาดของระบบ: {type(exc).__name__}: {exc}\nrun_id={run_id}\n\n{_retry_note(now)}",
                    )
                except Exception:
                    logger.exception("Weekly orders system error email failed run_id=%s", run_id)
                raise

            if result.get("missing_branches") is not None:
                runs.record_missing_branches(week_start, result["missing_branches"], now.replace(tzinfo=None))
            if not result["imported"]:
                from app.engines.pos_scraper import POSScraper

                failures = result["failures"]
                runs.record_attempt(week_start, "failed" if final else "pending",
                                    "; ".join(f.get("error_message") or "-" for f in failures))
                subject, body, html_body = POSScraper._weekly_order_error_email(
                    failures, base_url=result.get("base_url") or "", note=_retry_note(now),
                    respond_url=None if final else _respond_url(week_start),
                )
                await asyncio.to_thread(_send, "WEEKLY_ORDERS_ERROR_TO", subject, body, html_body)
                logger.warning("POS weekly orders job waiting for fixes run_id=%s errors=%d final=%s "
                               "missing_branches=%s respond_url=%s elapsed_seconds=%.3f",
                               run_id, len(failures), final, result.get("missing_branches"),
                               None if final else _respond_url(week_start), perf_counter() - started)
                return "errors"
            runs.record_attempt(week_start, "imported")

        await _send_report(mysql_client, week_start, run_id)
        runs.mark_completed(week_start)
    logger.info("POS weekly orders job completed run_id=%s delivery_week=%s elapsed_seconds=%.3f",
                run_id, week_start, perf_counter() - started)
    return "completed"


def _bangkok_time(value: str) -> datetime:
    return datetime.fromisoformat(value).replace(tzinfo=BANGKOK)


def cli(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Import weekly POS orders and email the delivery report PDF.")
    parser.add_argument("--force", action="store_true",
                        help="Run outside Wednesday-Saturday 08:00-20:00 and retry a failed week")
    parser.add_argument("--now", type=_bangkok_time, metavar="YYYY-MM-DDTHH:MM",
                        help="Pretend the current Asia/Bangkok time is this (for reruns)")
    parser.add_argument("--concurrency", type=int, choices=range(1, 51), metavar="N", default=5,
                        help="Document pages opened at once (1-50, default: 5)")
    args = parser.parse_args(argv)
    asyncio.run(main(now=args.now, force=args.force, max_concurrency=args.concurrency))

if __name__ == "__main__":
    cli()
