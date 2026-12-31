"""Daily import of P&L source data into MySQL (tables: db/mysql/migrate_pnl_sources.sql).

Sources (--source, default all):
  expenses        Dropbox "Financial Summary_Zeed <branch>_<year>" month sheets, adjusted with the
                  withholding tax summary (DropBoxClient.complete_expense_data); one period per month.
  branch_expense  OneDrive Branch/ค่าใช้จ่ายประจำเดือนของสาขา_<year>.xlsx; one period per year.
  rental          Dropbox สรุปค่าเช่าร้าน ประจำปี <Buddhist year>_คิทเช่น/คูซีน.xlsx; one period per year.
  salary          OneDrive Human Resource/ตารางข้อมูลเงินเดือนรวม.xlsx; one period per year.

Every run re-reads the selected periods (default: the previous and current Bangkok month, and the years
of those months) and replaces the rows of each period in one transaction, so later edits to a workbook are
picked up. A period with errors (a branch name missing from branch_aliases, a non-numeric amount, a row
without a date, an unreadable workbook) is not imported and keeps its previously imported rows; a period
without data yet (e.g. a month sheet not created) is left unchanged. Branch names of rental, salary and
branch_expense are mapped to shopinfo.branchkey with branch_aliases rows of the same source name.

Errors are emailed to PNL_REPORT_TO (comma-separated; empty sends to EMAIL) when they differ from the last
email (pnl_imports.notified_hash); --resend emails the current errors again.

Usage:
  python -m app.jobs.pnl_import_job
  python -m app.jobs.pnl_import_job --source rental --year 2026
  python -m app.jobs.pnl_import_job --source expenses --year 2026 --month 10
  python -m app.jobs.pnl_import_job --dry-run      # check and print issues; no database writes or email
--year without --month imports every month of that year for expenses (up to the current month).

crontab (daily 06:30 server time, TZ Asia/Bangkok; absolute paths, cron has a minimal PATH):
  30 6 * * * cd /path/to/backend && flock -n /tmp/pnl_import_job.lock /path/to/venv/bin/python -m app.jobs.pnl_import_job >> logs/pnl_import_cron.log 2>&1
Exit code 1 when a workbook could not be downloaded or read, or the database or email failed; data errors
in workbooks are emailed and do not fail the job.
"""

import argparse
import hashlib
import json
import logging
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from time import perf_counter
from zoneinfo import ZoneInfo

import pandas as pd

from app.jobs.pnl_report_refresh import refresh_pnl_report
logger = logging.getLogger("app.jobs.pnl_import_job")

THAI_TZ = ZoneInfo("Asia/Bangkok")
RECIPIENTS_ENV = "PNL_REPORT_TO"
BATCH_SIZE = 1000
SOURCES = ("expenses", "branch_expense", "rental", "salary")
ALIAS_SOURCES = ("branch_expense", "rental", "salary")
SOURCE_LABELS = {
    "expenses": "ค่าใช้จ่าย (Dropbox Financial)",
    "branch_expense": "ค่าใช้จ่ายประจำเดือนของสาขา",
    "rental": "ค่าเช่า",
    "salary": "เงินเดือน",
}

SELECT_ALIASES_SQL = "SELECT source, alias, branchkey FROM branch_aliases WHERE source IN ({})"
SELECT_NOTIFIED_SQL = "SELECT source, period_key, notified_hash FROM pnl_imports WHERE (source, period_key) IN ({})"
# source -> (delete sql, insert sql, index of the amount in an insert row)
SOURCE_SQL = {
    "expenses": (
        "DELETE FROM pnl_expense_lines WHERE period_month = %s",
        "INSERT INTO pnl_expense_lines "
        "(period_month, branchkey, expense_date, item, category, cost_group, vat_label, amount) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        7,
    ),
    "branch_expense": (
        "DELETE FROM pnl_branch_expense_lines WHERE period_month BETWEEN %s AND %s",
        "INSERT INTO pnl_branch_expense_lines (period_month, branchkey, expense_type, amount) VALUES (%s, %s, %s, %s)",
        3,
    ),
    "rental": (
        "DELETE FROM pnl_rental_lines WHERE period_month BETWEEN %s AND %s",
        "INSERT INTO pnl_rental_lines (period_month, branchkey, item, cost_group, amount) VALUES (%s, %s, %s, %s, %s)",
        4,
    ),
    "salary": (
        "DELETE FROM pnl_salary_lines WHERE period_year = %s",
        "INSERT INTO pnl_salary_lines (period_year, period_month, branchkey, salary_type, amount, service_amount) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        4,
    ),
}
UPSERT_IMPORT_SQL = (
    "INSERT INTO pnl_imports (source, period_key, status, row_count, total_amount, error_count, issue_hash, "
    "checked_at, imported_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON DUPLICATE KEY UPDATE "
    "status = VALUES(status), "
    "row_count = IF(VALUES(status) = 'imported', VALUES(row_count), row_count), "
    "total_amount = IF(VALUES(status) = 'imported', VALUES(total_amount), total_amount), "
    "error_count = VALUES(error_count), "
    "notified_hash = IF(VALUES(issue_hash) IS NULL, NULL, notified_hash), issue_hash = VALUES(issue_hash), "
    "checked_at = VALUES(checked_at), imported_at = COALESCE(VALUES(imported_at), imported_at)"
)
UPDATE_NOTIFIED_SQL = "UPDATE pnl_imports SET notified_hash = issue_hash WHERE source = %s AND period_key = %s"


@dataclass
class SourceResult:
    source: str
    period: date                      # first day of the month (expenses) or of the year
    rows: list = field(default_factory=list)
    issues: list = field(default_factory=list)
    failed: bool = False              # download or read failure (technical, exits 1)

    @property
    def period_key(self) -> str:
        return f"{self.period:%Y-%m}" if self.source == "expenses" else str(self.period.year)

    @property
    def status(self) -> str:
        if self.failed:
            return "failed"
        if self.issues:
            return "rejected"
        return "imported" if self.rows else "empty"

    @property
    def total(self) -> Decimal:
        index = SOURCE_SQL[self.source][2]
        return sum((row[index] or Decimal("0") for row in self.rows), Decimal("0"))

    @property
    def issue_hash(self) -> str | None:
        if not self.issues:
            return None
        payload = json.dumps(sorted(self.issues, key=lambda i: json.dumps(i, sort_keys=True)),
                             sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def add_error(self, reason: str, value: str = "") -> None:
        issue = {"value": value, "reason": reason}
        if issue not in self.issues:
            self.issues.append(issue)


@dataclass
class JobResult:
    sources: list = field(default_factory=list)
    emailed: bool = False

    @property
    def failed(self) -> bool:
        return any(s.failed for s in self.sources)

    def with_status(self, status: str) -> list:
        return [s for s in self.sources if s.status == status]


def target_periods(year: int | None, month: int | None, today: date) -> tuple[list[date], list[int]]:
    """(expense months, years of the annual workbooks)."""
    if month is not None:
        months = [date(year or today.year, month, 1)]
    elif year is not None:
        last = today.month if year == today.year else 12
        months = [date(year, m, 1) for m in range(1, last + 1)] if year <= today.year else []
        return months, [year]
    else:
        current = today.replace(day=1)
        previous = date(current.year - 1, 12, 1) if current.month == 1 else current.replace(month=current.month - 1)
        months = [previous, current]
    return months, sorted({m.year for m in months})


def load_aliases(mysql_client) -> dict[str, dict[str, str]]:
    with mysql_client.get_cursor() as cursor:
        cursor.execute(SELECT_ALIASES_SQL.format(", ".join(["%s"] * len(ALIAS_SOURCES))), ALIAS_SOURCES)
        aliases = {source: {} for source in ALIAS_SOURCES}
        for row in cursor.fetchall():
            aliases[row["source"]][str(row["alias"]).strip().casefold()] = str(row["branchkey"])
        return aliases


def _text(value) -> str | None:
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return None
    return str(value).strip() or None


def _amount(value) -> Decimal | None:
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return None
    amount = Decimal(str(value).replace(",", "").strip())
    if not amount.is_finite():
        raise InvalidOperation(value)
    return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _branchkey(result: SourceResult, aliases: dict[str, str], branch) -> str | None:
    key = aliases.get(str(branch).strip().casefold())
    if key is None:
        result.add_error(f"ไม่พบชื่อสาขา '{_text(branch)}' ใน branch_aliases (source '{result.source}')",
                         _text(branch) or "")
    return key


def _required_amount(result: SourceResult, value, context: str) -> Decimal | None:
    try:
        amount = _amount(value)
    except InvalidOperation:
        amount = None
    if amount is None:
        result.add_error("ยอดเงินไม่ใช่ตัวเลข", f"{context}: {value!r}")
    return amount


def expense_rows(result: SourceResult, df: pd.DataFrame) -> None:
    for row in df.itertuples(index=False):
        context = f"{_text(row.Items)} ({row.branchkey})"
        if pd.isna(row.Date):
            result.add_error("ไม่มีวันที่", context)
            continue
        amount = _required_amount(result, row.Expenses, context)
        if amount is not None:
            result.rows.append((result.period, str(int(row.branchkey)), pd.Timestamp(row.Date).date(),
                                _text(row.Items), _text(row.Category), _text(row.cost_group), _text(row.Vat),
                                amount))


def branch_expense_rows(result: SourceResult, df: pd.DataFrame, aliases: dict[str, str]) -> None:
    for row in df.itertuples(index=False):
        branchkey = _branchkey(result, aliases, row.branch)
        amount = _required_amount(result, row.values, f"{row.branch} {row.month}/{row.year} {row.type}")
        if branchkey and amount is not None:
            result.rows.append((date(int(row.year), int(row.month), 1), branchkey, _text(row.type), amount))


def rental_rows(result: SourceResult, df: pd.DataFrame, aliases: dict[str, str]) -> None:
    for row in df.itertuples(index=False):
        branchkey = _branchkey(result, aliases, row.Branch)
        context = f"{row.Branch} {row.Items}"
        day = pd.Timestamp(row.Date)
        if day.year != result.period.year:
            result.add_error(f"วันที่ไม่อยู่ในปี {result.period.year}", f"{context}: {row.Date}")
            continue
        amount = _required_amount(result, row.Values, f"{context} {day:%m/%Y}")
        if branchkey and amount is not None:
            result.rows.append((date(day.year, day.month, 1), branchkey, _text(row.Items), _text(row.group), amount))


def salary_rows(result: SourceResult, df: pd.DataFrame, aliases: dict[str, str]) -> None:
    for row in df.itertuples(index=False):
        branchkey = _branchkey(result, aliases, row.branch)
        context = f"{row.branch} {row.type} {'' if pd.isna(row.month) else row.month}"
        try:
            amount, service = _amount(row.values), _amount(row.service)
        except InvalidOperation:
            result.add_error("ยอดเงินไม่ใช่ตัวเลข", context)
            continue
        month = None if pd.isna(row.month) else date(result.period.year, int(row.month), 1)
        if branchkey:
            result.rows.append((result.period.year, month, branchkey, row.type, amount, service))


def _collect(result: SourceResult, load, convert) -> SourceResult:
    try:
        df = load()
    except Exception as exc:
        logger.exception("P&L source read failed source=%s period=%s", result.source, result.period_key)
        result.failed = True
        result.add_error(f"อ่านข้อมูลไม่ได้: {exc}")
        return result
    if df is None:
        result.failed = True
        result.add_error("ดาวน์โหลดไฟล์จาก OneDrive ไม่สำเร็จ")
    elif not df.empty:
        convert(result, df)
    if result.issues:
        result.rows = []
    return result


def _expenses(client) -> pd.DataFrame:
    expenses = client.gathering_expenses_datas(export=False)
    if expenses.empty:
        return expenses
    return client.complete_expense_data(expenses, client.gathering_withholding_datas(month=client.month))


def collect_sources(sources, months, years, aliases, dropbox_factory, onedrive_factory) -> JobResult:
    """Read and check every selected source period; nothing is written."""
    result = JobResult()
    if "expenses" in sources:
        for month in months:
            result.sources.append(_collect(
                SourceResult("expenses", month), lambda m=month: _expenses(dropbox_factory(m.year, m.month)),
                expense_rows))
    for year in years:
        period = date(year, 1, 1)
        if "branch_expense" in sources:
            result.sources.append(_collect(
                SourceResult("branch_expense", period),
                lambda y=year: onedrive_factory(y).gathering_branch_expense_datas(),
                lambda r, df: branch_expense_rows(r, df, aliases["branch_expense"])))
        if "rental" in sources:
            result.sources.append(_collect(
                SourceResult("rental", period), lambda y=year: dropbox_factory(y, 12).gathering_rental_datas(),
                lambda r, df: rental_rows(r, df, aliases["rental"])))
        if "salary" in sources:
            result.sources.append(_collect(
                SourceResult("salary", period), lambda y=year: onedrive_factory(y).gathering_salary_datas(),
                lambda r, df: salary_rows(r, df, aliases["salary"])))
    return result


def _delete_params(source: SourceResult) -> tuple:
    if source.source == "expenses":
        return (source.period,)
    if source.source == "salary":
        return (source.period.year,)
    return (source.period, date(source.period.year, 12, 1))


def write_results(mysql_client, result: JobResult, checked_at: datetime) -> None:
    """Replace the rows of imported periods and record every period's status, one transaction per period."""
    for source in result.sources:
        delete_sql, insert_sql, _ = SOURCE_SQL[source.source]
        imported = source.status == "imported"
        with mysql_client.get_connection() as connection:
            cursor = None
            try:
                connection.start_transaction()
                cursor = connection.cursor()
                if imported:
                    cursor.execute(delete_sql, _delete_params(source))
                    for offset in range(0, len(source.rows), BATCH_SIZE):
                        cursor.executemany(insert_sql, source.rows[offset:offset + BATCH_SIZE])
                cursor.execute(UPSERT_IMPORT_SQL, (
                    source.source, source.period_key, source.status, len(source.rows), source.total,
                    len(source.issues), source.issue_hash, checked_at, checked_at if imported else None,
                ))
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            finally:
                if cursor is not None:
                    cursor.close()
        logger.info("P&L %s source=%s period=%s rows=%d total=%s errors=%d", source.status, source.source,
                    source.period_key, len(source.rows), source.total, len(source.issues))


def sources_to_notify(mysql_client, result: JobResult, resend: bool = False) -> list[SourceResult]:
    """Periods with issues; empty unless some issue differs from the last email (or resend)."""
    with_issues = [s for s in result.sources if s.issues]
    if not with_issues or resend:
        return with_issues
    keys = [(s.source, s.period_key) for s in with_issues]
    with mysql_client.get_cursor() as cursor:
        cursor.execute(SELECT_NOTIFIED_SQL.format(", ".join(["(%s, %s)"] * len(keys))),
                       [value for key in keys for value in key])
        notified = {(row["source"], row["period_key"]): row["notified_hash"] for row in cursor.fetchall()}
    if all(notified.get((s.source, s.period_key)) == s.issue_hash for s in with_issues):
        return []
    return with_issues


def build_report(sources: list[SourceResult]) -> tuple[str, str, list]:
    """(subject, summary, [(heading, headers, rows)]) for the issue email and its PDF."""
    subject = f"[P&L] ข้อมูลต้นทุนที่ยังนำเข้าไม่ได้ {len(sources)} รายการ"
    lines = ["รายการที่ยังไม่ได้นำเข้า (ใช้ข้อมูลเดิมในระบบ):"]
    lines += [f"- {SOURCE_LABELS[s.source]} {s.period_key}: {len(s.issues)} จุด" for s in sources]
    lines.append("แก้ไขไฟล์หรือ branch_aliases แล้วระบบจะนำเข้าใหม่ในรอบถัดไป")
    rows = [[SOURCE_LABELS[s.source], s.period_key, i["value"], i["reason"]] for s in sources for i in s.issues]
    return subject, "\n".join(lines), [("ข้อผิดพลาดที่ต้องแก้ไข", ["แหล่งข้อมูล", "งวด", "ค่าในไฟล์", "ปัญหา"], rows)]


def send_report(mysql_client, sources: list[SourceResult], today: date) -> None:
    from app.services.report_pdf import send_report_email

    subject, summary, sections = build_report(sources)
    send_report_email(RECIPIENTS_ENV, subject, summary, sections, f"pnl-import-issues-{today:%Y-%m-%d}.pdf")
    with mysql_client.get_connection() as connection:
        cursor = connection.cursor()
        try:
            cursor.executemany(UPDATE_NOTIFIED_SQL, [(s.source, s.period_key) for s in sources])
            connection.commit()
        finally:
            cursor.close()


def run(sources=SOURCES, year: int | None = None, month: int | None = None, *, dry_run: bool = False,
        send_email: bool = True, resend: bool = False, dropbox_factory=None, onedrive_factory=None,
        mysql_client=None) -> JobResult:
    if mysql_client is None:
        from app.db import mysql_client
    if dropbox_factory is None:
        from app.engines.onedrive_excel import DropBoxClient
        dropbox_factory = lambda y, m: DropBoxClient(year=y, month=m)
    if onedrive_factory is None:
        from app.engines.onedrive_excel import OneDriveClient
        onedrive_factory = lambda y: OneDriveClient(year=y)

    now = datetime.now(THAI_TZ)
    months, years = target_periods(year, month, now.date())
    result = collect_sources(sources, months, years, load_aliases(mysql_client), dropbox_factory, onedrive_factory)
    if dry_run:
        return result
    write_results(mysql_client, result, now.replace(tzinfo=None))
    if send_email:
        to_notify = sources_to_notify(mysql_client, result, resend)
        if to_notify:
            send_report(mysql_client, to_notify, now.date())
            result.emailed = True
    return result


def summarize(result: JobResult) -> str:
    lines = [f"periods={len(result.sources)} imported={len(result.with_status('imported'))} "
             f"rejected={len(result.with_status('rejected'))} empty={len(result.with_status('empty'))} "
             f"failed={len(result.with_status('failed'))} emailed={result.emailed}"]
    for source in result.sources:
        lines.append(f"{source.status} {source.source} {source.period_key} rows={len(source.rows)} total={source.total}")
        lines += [f"  error value={issue['value']!r} {issue['reason']}" for issue in source.issues]
    return "\n".join(lines)


def cli(argv: list[str] | None = None) -> None:
    from app.logging_config import configure_logging

    parser = argparse.ArgumentParser(description="Replace P&L source data (expenses, rental, salary) and email errors.")
    parser.add_argument("--source", choices=(*SOURCES, "all"), default="all", help="Source to import (default: all)")
    parser.add_argument("--year", type=int, choices=range(2000, 2100), metavar="YEAR",
                        help="Gregorian year (default: years of the previous and current month)")
    parser.add_argument("--month", type=int, choices=range(1, 13),
                        help="Expense month (default: previous and current month; every month with --year)")
    parser.add_argument("--dry-run", action="store_true", help="Check and print issues; no database writes or email")
    parser.add_argument("--no-email", action="store_true", help="Import without emailing issues")
    parser.add_argument("--resend", action="store_true", help="Email current issues even if already emailed")
    args = parser.parse_args(argv)
    sources = SOURCES if args.source == "all" else (args.source,)

    log_path = configure_logging(log_file="pnl_import_job.log")
    started = perf_counter()
    logger.info("P&L import job started sources=%s year=%s month=%s dry_run=%s log_file=%s",
                ",".join(sources), args.year, args.month, args.dry_run, log_path)
    try:
        result = run(sources, args.year, args.month, dry_run=args.dry_run,
                     send_email=not args.no_email, resend=args.resend)
    except Exception:
        logger.exception("P&L import job failed elapsed_seconds=%.3f", perf_counter() - started)
        raise SystemExit(1)
    print(summarize(result))
    if not args.dry_run:
        refresh_pnl_report({source.period.year for source in result.sources})
    logger.info("P&L import job completed imported=%d rejected=%d failed=%d emailed=%s elapsed_seconds=%.3f",
                len(result.with_status("imported")), len(result.with_status("rejected")),
                len(result.with_status("failed")), result.emailed, perf_counter() - started)
    if result.failed:
        raise SystemExit(1)


if __name__ == "__main__":
    cli()
