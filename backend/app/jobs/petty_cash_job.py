"""Daily petty cash import from OneDrive (PettyCash/Area{1,2}/{year}/{Month}/PettyCash_<branch>.xlsm).

Every run re-reads the workbooks of the selected months (default: current and previous Bangkok month)
and replaces petty_cash_lines of each branch and month in one transaction, so later edits to a workbook
are picked up. A workbook with errors (invalid or missing dates, non-numeric amounts, row totals that do
not match, a branch name missing from branch_aliases, two workbooks for one branch, unreadable files) is
not imported and the branch keeps its previously imported rows. Day/month swaps are fixed and only reported.

Errors and notices are emailed to PETTY_CASH_REPORT_TO (comma-separated; empty sends to EMAIL) when they
differ from the last email (petty_cash_imports.notified_hash); --resend emails the current issues again.
Branch names come from the file name (PettyCash_Silom.xlsm -> Silom) and are mapped to shopinfo.branchkey
with branch_aliases rows of source 'petty_cash'. Tables: db/mysql/migrate_petty_cash.sql.

Usage:
  python -m app.jobs.petty_cash_job
  python -m app.jobs.petty_cash_job --year 2026 --month 2 --branch Silom
  python -m app.jobs.petty_cash_job --dry-run      # check and print issues; no database writes or email

crontab (daily 06:00 server time, TZ Asia/Bangkok; absolute paths, cron has a minimal PATH):
  0 6 * * * cd /path/to/backend && flock -n /tmp/petty_cash_job.lock /path/to/venv/bin/python -m app.jobs.petty_cash_job >> logs/petty_cash_cron.log 2>&1
Exit code 1 when a folder or workbook could not be read from OneDrive, or the database or email failed;
data errors in workbooks are emailed and do not fail the job.
"""

import argparse
import hashlib
import json
import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from time import perf_counter
from zoneinfo import ZoneInfo

import pandas as pd

from app.jobs.pnl_report_refresh import refresh_pnl_report
logger = logging.getLogger("app.jobs.petty_cash_job")

THAI_TZ = ZoneInfo("Asia/Bangkok")
ALIAS_SOURCE = "petty_cash"
RECIPIENTS_ENV = "PETTY_CASH_REPORT_TO"
BATCH_SIZE = 1000

SELECT_ALIASES_SQL = "SELECT alias, branchkey FROM branch_aliases WHERE source = %s"
SELECT_NOTIFIED_SQL = "SELECT source_file, notified_hash FROM petty_cash_imports WHERE source_file IN ({})"
DELETE_LINES_SQL = "DELETE FROM petty_cash_lines WHERE branchkey = %s AND period_month = %s"
INSERT_LINES_SQL = (
    "INSERT INTO petty_cash_lines (branchkey, period_month, expense_date, item, expense_type, amount, "
    "source_file, source_sheet, source_row) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
)
UPSERT_IMPORT_SQL = (
    "INSERT INTO petty_cash_imports (source_file, period_month, branchkey, status, row_count, total_amount, "
    "error_count, notice_count, issue_hash, checked_at, imported_at) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON DUPLICATE KEY UPDATE "
    "period_month = VALUES(period_month), branchkey = VALUES(branchkey), status = VALUES(status), "
    "row_count = IF(VALUES(status) = 'imported', VALUES(row_count), row_count), "
    "total_amount = IF(VALUES(status) = 'imported', VALUES(total_amount), total_amount), "
    "error_count = VALUES(error_count), notice_count = VALUES(notice_count), "
    "notified_hash = IF(VALUES(issue_hash) IS NULL, NULL, notified_hash), issue_hash = VALUES(issue_hash), "
    "checked_at = VALUES(checked_at), imported_at = COALESCE(VALUES(imported_at), imported_at)"
)
UPDATE_NOTIFIED_SQL = "UPDATE petty_cash_imports SET notified_hash = issue_hash WHERE source_file = %s"


@dataclass
class WorkbookResult:
    source_file: str                 # path below PettyCash/, e.g. Area1/2026/February/PettyCash_Silom.xlsm
    period: date                     # first day of the month folder
    alias: str
    branchkey: str | None
    rows: pd.DataFrame | None = None
    issues: list = field(default_factory=list)
    failed: bool = False             # OneDrive download failed (technical, exits 1)

    @property
    def errors(self) -> list:
        return [issue for issue in self.issues if issue["severity"] == "error"]

    @property
    def notices(self) -> list:
        return [issue for issue in self.issues if issue["severity"] == "notice"]

    @property
    def issue_hash(self) -> str | None:
        if not self.issues:
            return None
        payload = json.dumps(sorted(self.issues, key=lambda i: json.dumps(i, sort_keys=True)),
                             sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def add_error(self, reason: str, value: str = "") -> None:
        self.issues.append({"severity": "error", "sheet": "", "row": 0, "value": value, "reason": reason})


@dataclass
class JobResult:
    workbooks: list = field(default_factory=list)
    folder_failures: list = field(default_factory=list)   # (period, error)
    emailed: bool = False

    @property
    def imported(self) -> list:
        return [w for w in self.workbooks if not w.errors]

    @property
    def rejected(self) -> list:
        return [w for w in self.workbooks if w.errors]

    @property
    def failed(self) -> bool:
        return bool(self.folder_failures) or any(w.failed for w in self.workbooks)


def target_periods(year: int | None, month: int | None, today: date) -> list[date]:
    if month is not None:
        return [date(year or today.year, month, 1)]
    current = today.replace(day=1)
    previous = date(current.year - 1, 12, 1) if current.month == 1 else current.replace(month=current.month - 1)
    return [previous, current]


def load_aliases(mysql_client) -> dict[str, str]:
    with mysql_client.get_cursor() as cursor:
        cursor.execute(SELECT_ALIASES_SQL, (ALIAS_SOURCE,))
        return {row["alias"].strip().casefold(): row["branchkey"] for row in cursor.fetchall()}


def collect_workbooks(client, periods: list[date], aliases: dict[str, str], branch: str | None = None) -> JobResult:
    """Download and check every workbook; nothing is written."""
    from app.engines.onedrive_excel import PETTY_CASH_ROOT, OneDriveClient

    result = JobResult()
    for period in periods:
        try:
            files = client.list_petty_cash_files(period.year, period.month)
        except Exception as exc:
            logger.exception("Petty cash folder listing failed period=%s", f"{period:%Y-%m}")
            result.folder_failures.append((period, str(exc)))
            continue
        for file in files:
            alias = OneDriveClient.petty_cash_branch(file["name"])
            if branch and alias.casefold() != branch.casefold():
                continue
            workbook = WorkbookResult(file["path"].removeprefix(PETTY_CASH_ROOT + "/"), period, alias,
                                      aliases.get(alias.strip().casefold()))
            result.workbooks.append(workbook)
            if workbook.branchkey is None:
                workbook.add_error(f"ไม่พบชื่อสาขา '{alias}' ใน branch_aliases (source '{ALIAS_SOURCE}')", alias)
                continue
            try:
                content = client._download_excel_from_root_path(file["path"])
            except Exception:
                logger.exception("Petty cash download failed file=%s", workbook.source_file)
                content = None
            if content is None:
                workbook.failed = True
                workbook.add_error("ดาวน์โหลดไฟล์จาก OneDrive ไม่สำเร็จ")
                continue
            try:
                workbook.rows = OneDriveClient._clean_petty_cash(
                    content, file["name"], (period.year, period.month), workbook.issues, include_source=True)
            except Exception as exc:
                logger.exception("Petty cash workbook unreadable file=%s", workbook.source_file)
                workbook.add_error(f"อ่านไฟล์ไม่ได้: {exc}")

    by_branch = defaultdict(list)
    for workbook in result.workbooks:
        if workbook.branchkey is not None:
            by_branch[(workbook.branchkey, workbook.period)].append(workbook)
    for group in by_branch.values():
        if len(group) > 1:
            for workbook in group:
                others = ", ".join(w.source_file for w in group if w is not workbook)
                workbook.add_error("สาขาเดียวกันมีหลายไฟล์ในเดือนเดียวกัน", others)
    return result


def _line_params(workbook: WorkbookResult) -> list[tuple]:
    return [
        (workbook.branchkey, workbook.period, row.date.date(), row.items, row.type,
         Decimal(str(row.values)), workbook.source_file, row.sheet, int(row.row))
        for row in workbook.rows.itertuples(index=False)
    ]


def write_results(mysql_client, result: JobResult, checked_at: datetime) -> None:
    """Replace the lines of clean workbooks and record every workbook's status, one transaction per workbook."""
    for workbook in result.workbooks:
        imported = not workbook.errors
        lines = _line_params(workbook) if imported else []
        total = sum((line[5] for line in lines), Decimal("0"))
        with mysql_client.get_connection() as connection:
            cursor = None
            try:
                connection.start_transaction()
                cursor = connection.cursor()
                if imported:
                    cursor.execute(DELETE_LINES_SQL, (workbook.branchkey, workbook.period))
                    for offset in range(0, len(lines), BATCH_SIZE):
                        cursor.executemany(INSERT_LINES_SQL, lines[offset:offset + BATCH_SIZE])
                cursor.execute(UPSERT_IMPORT_SQL, (
                    workbook.source_file, workbook.period, workbook.branchkey,
                    "imported" if imported else "rejected", len(lines), total,
                    len(workbook.errors), len(workbook.notices), workbook.issue_hash, checked_at,
                    checked_at if imported else None,
                ))
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            finally:
                if cursor is not None:
                    cursor.close()
        logger.info("Petty cash %s file=%s branchkey=%s rows=%d total=%s errors=%d notices=%d",
                    "imported" if imported else "rejected", workbook.source_file, workbook.branchkey,
                    len(lines), total, len(workbook.errors), len(workbook.notices))


def workbooks_to_notify(mysql_client, result: JobResult, resend: bool = False) -> list[WorkbookResult]:
    """Workbooks with issues; empty unless some issue differs from the last email (or resend)."""
    with_issues = [w for w in result.workbooks if w.issues]
    if not with_issues or resend:
        return with_issues
    files = [w.source_file for w in with_issues]
    with mysql_client.get_cursor() as cursor:
        cursor.execute(SELECT_NOTIFIED_SQL.format(", ".join(["%s"] * len(files))), files)
        notified = {row["source_file"]: row["notified_hash"] for row in cursor.fetchall()}
    if all(notified.get(w.source_file) == w.issue_hash for w in with_issues):
        return []
    return with_issues


def build_report(workbooks: list[WorkbookResult]) -> tuple[str, str, list]:
    """(subject, summary, [(heading, headers, rows)]) for the issue email and its PDF."""
    rejected = [w for w in workbooks if w.errors]
    noticed = [w for w in workbooks if w.notices and not w.errors]
    subject = f"[Petty Cash] ไฟล์เงินสดย่อยที่ต้องแก้ไข {len(rejected)} ไฟล์"
    lines = [f"ไฟล์ที่ยังไม่ได้นำเข้า (ใช้ข้อมูลเดิมในระบบ) {len(rejected)} ไฟล์:"]
    lines += [f"- {w.source_file}: {len(w.errors)} จุด" for w in rejected] or ["- ไม่มี"]
    if noticed:
        lines.append(f"ไฟล์ที่นำเข้าแล้วแต่ระบบสลับวัน/เดือนให้ {len(noticed)} ไฟล์ กรุณาตรวจสอบ:")
        lines += [f"- {w.source_file}: {len(w.notices)} แถว" for w in noticed]
    lines.append("แก้ไขไฟล์ใน OneDrive แล้วระบบจะนำเข้าใหม่ในรอบถัดไป")
    headers = ["ไฟล์", "เดือน", "แผ่น", "แถว", "ค่าในไฟล์", "ปัญหา"]

    def table(items: list[tuple[WorkbookResult, dict]]) -> list[list[str]]:
        return [[w.source_file, f"{w.period:%m/%Y}", i["sheet"], str(i["row"] or ""), i["value"], i["reason"]]
                for w, i in items]

    errors = table([(w, i) for w in rejected for i in w.errors])
    notices = table([(w, i) for w in workbooks for i in w.notices])
    return subject, "\n".join(lines), [("ข้อผิดพลาดที่ต้องแก้ไข", headers, errors),
                                      ("วันที่ที่ระบบสลับวัน/เดือนให้", headers, notices)]


def send_report(mysql_client, workbooks: list[WorkbookResult], today: date) -> None:
    from app.services.report_pdf import send_report_email

    subject, summary, sections = build_report(workbooks)
    send_report_email(RECIPIENTS_ENV, subject, summary, sections, f"petty-cash-issues-{today:%Y-%m-%d}.pdf")
    with mysql_client.get_connection() as connection:
        cursor = connection.cursor()
        try:
            cursor.executemany(UPDATE_NOTIFIED_SQL, [(w.source_file,) for w in workbooks])
            connection.commit()
        finally:
            cursor.close()


def run(year: int | None = None, month: int | None = None, branch: str | None = None, *, dry_run: bool = False,
        send_email: bool = True, resend: bool = False, client=None, mysql_client=None) -> JobResult:
    if mysql_client is None:
        from app.db import mysql_client
    if client is None:
        from app.engines.onedrive_excel import OneDriveClient
        client = OneDriveClient()

    now = datetime.now(THAI_TZ)
    periods = target_periods(year, month, now.date())
    result = collect_workbooks(client, periods, load_aliases(mysql_client), branch)
    if dry_run:
        return result
    write_results(mysql_client, result, now.replace(tzinfo=None))
    if send_email:
        workbooks = workbooks_to_notify(mysql_client, result, resend)
        if workbooks:
            send_report(mysql_client, workbooks, now.date())
            result.emailed = True
    return result


def summarize(result: JobResult) -> str:
    lines = [f"workbooks={len(result.workbooks)} imported={len(result.imported)} rejected={len(result.rejected)} "
             f"folder_failures={len(result.folder_failures)} emailed={result.emailed}"]
    for workbook in result.workbooks:
        for issue in workbook.issues:
            lines.append(f"{issue['severity']} {workbook.source_file} sheet={issue['sheet']} row={issue['row']} "
                         f"value={issue['value']!r} {issue['reason']}")
    for period, error in result.folder_failures:
        lines.append(f"error folder {period:%Y-%m}: {error}")
    return "\n".join(lines)


def cli(argv: list[str] | None = None) -> None:
    from app.logging_config import configure_logging

    parser = argparse.ArgumentParser(description="Replace petty cash rows from OneDrive and email workbook errors.")
    parser.add_argument("--month", type=int, choices=range(1, 13),
                        help="Month folder to import (default: current and previous month)")
    parser.add_argument("--year", type=int, choices=range(2000, 2100), metavar="YEAR",
                        help="Gregorian year of --month (default: current year)")
    parser.add_argument("--branch", help="Only this branch name from the file name, e.g. Silom")
    parser.add_argument("--dry-run", action="store_true", help="Check and print issues; no database writes or email")
    parser.add_argument("--no-email", action="store_true", help="Import without emailing issues")
    parser.add_argument("--resend", action="store_true", help="Email current issues even if already emailed")
    args = parser.parse_args(argv)
    if args.year is not None and args.month is None:
        parser.error("--year requires --month")

    log_path = configure_logging(log_file="petty_cash_job.log")
    started = perf_counter()
    logger.info("Petty cash job started year=%s month=%s branch=%s dry_run=%s log_file=%s",
                args.year, args.month, args.branch, args.dry_run, log_path)
    try:
        result = run(args.year, args.month, args.branch, dry_run=args.dry_run,
                     send_email=not args.no_email, resend=args.resend)
    except Exception:
        logger.exception("Petty cash job failed elapsed_seconds=%.3f", perf_counter() - started)
        raise SystemExit(1)
    print(summarize(result))
    if not args.dry_run:
        refresh_pnl_report({workbook.period.year for workbook in result.workbooks})
    logger.info("Petty cash job completed imported=%d rejected=%d emailed=%s elapsed_seconds=%.3f",
                len(result.imported), len(result.rejected), result.emailed, perf_counter() - started)
    if result.failed:
        raise SystemExit(1)


if __name__ == "__main__":
    cli()
