"""Refresh a closing-stock mockup daily until each branch has a carry-forward.

Run from backend, passing the Gregorian closing month (not the carry-forward month):
  python -m app.jobs.pos_ending_mockup_job --month 12 --year 2026

Example crontab (06:15 daily on a server set to Asia/Bangkok):
  15 6 * * * cd /path/to/backend && flock -n /tmp/pos-ending-mockup.lock /path/to/venv/bin/python -m app.jobs.pos_ending_mockup_job --month 12 --year 2026 >> logs/pos-ending-mockup-cron.log 2>&1

The example checks POS history from 31 Dec 2026 to 31 Jan 2027 and stops scraping
each branch when its 1 Jan 2027 carry-forward is imported. Keep passing this
period until all branches are final; use a separate invocation for another
period if needed. See logs/pos-ending-mockup.log for row counts and failures.
The job creates the Ending Mockup tables if absent. The closing month/year is
stored as its last calendar date (ending_date).
Settings > Ending Mockup Import accepts one Excel file for multiple branches.
The job checks for actual carry-forwards but does not scrape or replace snapshots
saved from Excel. To correct or reprice an Excel snapshot, upload it again.
P&L uses the priced lines of a snapshot and warns when some prices are missing.
Fetch failures and missing history retain the previous snapshot and are retried
on the next run.
Errors and unresolved prices are summarized in one email with a PDF attachment
to ENDING_MOCKUP_ERROR_TO (comma-separated; defaults to EMAIL).
Missing history alone is not an error.
"""

import argparse
import asyncio
import calendar
import logging
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from app.engines.pos_scraper import POSScraper
from app.jobs.pnl_report_refresh import refresh_pnl_report
from app.logging_config import configure_logging
from app.repositories.ending_mockup_repository import EndingMockupRepository, MockupLine
from app.repositories.ingredient_repository import IngredientRepository
from app.repositories.recipe_repository import open_connection
from app.services.report_pdf import render_report_pdf
from app.services.sending_email import EmailSender, recipients_from_env
from app.services.update_document_prices import REASON_LABELS, PriceIssue, PriceUpdateResult, resolve_prices

logger = logging.getLogger(__name__)


def parse_rows(rows: list[list[str | int]]) -> list[MockupLine]:
    parsed: list[MockupLine] = []
    for line_no, row in enumerate(rows, 1):
        if len(row) != 4:
            raise ValueError(f"Expected 4 cells on line {line_no}, got {len(row)}")
        code, name, count, unit = (str(value).strip() for value in row)
        try:
            quantity = Decimal(count.replace(",", ""))
        except InvalidOperation as exc:
            raise ValueError(f"Invalid count on line {line_no}: {count!r}") from exc
        if not quantity.is_finite():
            raise ValueError(f"Invalid count on line {line_no}: {count!r}")
        if not quantity:
            continue
        if not code or not name or not unit or unit == "0":
            raise ValueError(f"Missing material code, name or unit on line {line_no}")
        parsed.append((code, name, quantity, unit, None))
    return parsed


def price_rows(ending_date: date, by_branch: dict[str, list[MockupLine]]) -> list[PriceIssue]:
    rows = [
        {"material_code": code, "material_name": name, "material_unit": unit, "document_no": branch,
         "line_no": i, "branch": branch, "document_date": ending_date, "document_type": "Ending Mockup"}
        for branch, lines in by_branch.items() for i, (code, name, _, unit, _) in enumerate(lines)
    ]
    if not rows:
        return []
    codes = sorted({row["material_code"] for row in rows})
    ingredients = IngredientRepository()
    result = PriceUpdateResult(ending_date, ending_date)
    resolve_prices(rows, ingredients.get_units_by_codes(codes),
                   ingredients.get_price_history_by_codes(codes, ending_date), result)
    prices = {(branch, index): price for price, branch, index in result.updates}
    for issue in result.issues:
        logger.warning("Ending mockup cost unresolved ending_date=%s branch=%s material=%s unit=%s reason=%s",
                       ending_date, issue.branch, issue.material_code, issue.material_unit, issue.reason)
    for branch, lines in by_branch.items():
        by_branch[branch] = [
            (code, name, qty, unit, prices.get((branch, index)))
            for index, (code, name, qty, unit, _) in enumerate(lines)
        ]
    return result.issues


def run(ending_date: date, max_concurrency: int = 5) -> tuple[dict[str, str], list[PriceIssue]]:
    """Return branch failures and unresolved price issues after saving successful branches."""
    changed = False
    finished = 0
    try:
        with open_connection() as connection:
            repo = EndingMockupRepository(connection)
            repo.ensure_tables()
            pending, finished = repo.pending_branches(ending_date, set(POSScraper.ENDING_MOCKUP_BRANCHES))
        changed = bool(finished)
        logger.info("Ending mockup ending_date=%s pending=%s newly_final=%d", ending_date, sorted(pending), finished)
        if not pending:
            return {}, []

        imported, failures = asyncio.run(POSScraper(headless=True).import_ending_mockup(
            max_concurrency, ending_date=ending_date, branch_keys=pending,
        ))
        with open_connection() as connection:
            repo = EndingMockupRepository(connection)
            pending, finished = repo.pending_branches(ending_date, pending)
            changed |= bool(finished)
            failures = {branch: detail for branch, detail in failures.items() if branch in pending}
            parsed = {}
            for branch in sorted(pending - failures.keys()):
                rows = imported.get(branch)
                if rows is None:
                    failures[branch] = "Missing branch result from scraper"
                    continue
                if not rows:
                    repo.record_attempt(ending_date, branch, "No count history rows")
                    logger.info("Ending mockup retry pending ending_date=%s branch=%s no data", ending_date, branch)
                    continue
                try:
                    parsed[branch] = parse_rows(rows)
                except ValueError as exc:
                    failures[branch] = str(exc)
            for branch, detail in failures.items():
                repo.record_attempt(ending_date, branch, detail)
                logger.error("Ending mockup fetch failed ending_date=%s branch=%s: %s", ending_date, branch, detail)

            price_issues = price_rows(ending_date, parsed)
            unpriced = Counter(issue.branch for issue in price_issues)
            for branch, lines in parsed.items():
                replaced, previous_count = repo.replace(ending_date, branch, lines, unpriced.get(branch, 0))
                if replaced:
                    changed = True
                    logger.info(
                        "Ending mockup replaced ending_date=%s branch=%s previous_rows=%s rows=%d "
                        "row_count_changed=%s zero_rows_removed=%d unpriced=%d",
                        ending_date, branch, previous_count, len(lines),
                        previous_count is not None and previous_count != len(lines),
                        len(imported[branch]) - len(lines), unpriced.get(branch, 0),
                    )
        logger.info("Ending mockup checked ending_date=%s retry_branches=%d newly_final=%d failed=%d",
                    ending_date, len(pending), finished, len(failures))
        return failures, price_issues
    finally:
        if changed:
            refresh_pnl_report({ending_date.year, (ending_date + timedelta(days=1)).year})


def notify_errors(ending_date: date, details: list[str], price_issues: list[PriceIssue]) -> bool:
    subject = f"[Ending Mockup] พบข้อผิดพลาด งวด {ending_date:%m/%Y}"
    body = "\n".join([
        f"สรุปการรัน Ending Mockup งวด {ending_date:%m/%Y}",
        "",
        *details,
        "",
        "ดูรายละเอียดเพิ่มเติมใน logs/pos-ending-mockup.log",
    ])
    sections = []
    if price_issues:
        rows = [
            (issue.branch, issue.material_code, issue.material_name, issue.material_unit,
             REASON_LABELS.get(issue.reason, issue.reason))
            for issue in sorted(price_issues, key=lambda issue: (issue.branch, issue.material_code, issue.material_unit))
        ]
        sections.append(("รายการที่ยังไม่มีราคาต้นทุน", ["สาขา", "รหัสสินค้า", "ชื่อสินค้า", "หน่วย", "สาเหตุ"], rows))

    filename = f"ending-mockup-errors-{ending_date:%Y-%m}.pdf"
    attachments = None
    try:
        attachments = [(filename, render_report_pdf(subject, body, sections))]
    except Exception:
        logger.exception("Ending mockup error PDF rendering failed ending_date=%s", ending_date)
        body += "\n\nสร้างไฟล์ PDF ไม่สำเร็จ กรุณาตรวจสอบ Log"
    EmailSender(recipients_from_env("ENDING_MOCKUP_ERROR_TO")).send_email(subject, body, attachments=attachments)
    return attachments is not None


def cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--month", type=int, choices=range(1, 13), required=True, help="Ending month (1-12)")
    parser.add_argument("--year", type=int, required=True, help="Gregorian year of the ending month")
    parser.add_argument("--concurrency", type=int, choices=range(1, 21), default=5)
    args = parser.parse_args(argv)
    if not 1000 <= args.year <= 9998:
        parser.error("--year must be between 1000 and 9998")
    ending_date = date(args.year, args.month, calendar.monthrange(args.year, args.month)[1])
    if ending_date >= datetime.now(ZoneInfo("Asia/Bangkok")).date():
        parser.error("the ending month must have ended in Asia/Bangkok")
    configure_logging(log_file="pos-ending-mockup.log")
    price_issues: list[PriceIssue] = []
    try:
        failures, price_issues = run(ending_date, args.concurrency)
        unpriced = Counter(issue.branch for issue in price_issues)
        details = [f"สาขา {branch}: ดึงข้อมูลหรือตรวจสอบรายการไม่สำเร็จ" for branch in sorted(failures)]
        details.extend(f"สาขา {branch}: ตีราคาไม่สำเร็จ {count} รายการ"
                       for branch, count in sorted(unpriced.items()))
        exit_code = int(bool(failures))
    except Exception as exc:
        logger.exception("Ending mockup job failed ending_date=%s", ending_date)
        details = [f"งานหยุดก่อนเสร็จ: {type(exc).__name__}"]
        exit_code = 1
    if details:
        try:
            if not notify_errors(ending_date, details, price_issues):
                return 1
        except Exception:
            logger.exception("Ending mockup error email failed ending_date=%s", ending_date)
            return 1
    return exit_code


if __name__ == "__main__":
    raise SystemExit(cli())
