"""Fill material_cost of document_transactions rows that have no cost from ingredient_prices.

Only rows with material_cost = 0 are updated. For each row the latest ingredient_prices document
whose effectiveAt (Thai date) is on or before document_date is used, and the price is converted
to the document's material_unit with the ingredient's units[].factorToBase:

    unit_price = price.amount / baseQuantity * factorToBase(material_unit)

Rows whose material code, unit or price cannot be resolved are left unchanged and emailed to
PRICE_ISSUE_REPORT_TO (comma-separated; empty sends to EMAIL).

reprice_material() recalculates every row of one material code (any cost, any document type)
in the range a new or replaced price takes effect: from its date until the day before the next
later price of that code. The ingredient admin API calls it after saving a price.

Manual run: python -m app.services.update_document_prices --month 11 --year 2026 [--dry-run]
Reprice one code: python -m app.services.update_document_prices --code BVAL01003 --from 2026-11-24 [--dry-run]

Documents locked by an admin edit (app/repositories/document_overrides.py) are never changed.
"""

import argparse
import calendar
import logging
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from time import perf_counter
from zoneinfo import ZoneInfo

from bson.decimal128 import Decimal128

from app.repositories.document_overrides import UNLOCKED_SQL, ensure_tables_for

logger = logging.getLogger("app.services.update_document_prices")

THAI_TZ = ZoneInfo("Asia/Bangkok")
RECIPIENTS_ENV = "PRICE_ISSUE_REPORT_TO"
CENT = Decimal("0.01")
BATCH_SIZE = 1000
SAMPLE_DOCUMENTS = 5

MISSING_INGREDIENT = "missing_ingredient"
MISSING_UNIT = "missing_unit"
MISSING_PRICE = "missing_price"
REASON_LABELS = {
    MISSING_INGREDIENT: "ไม่พบรหัสสินค้า",
    MISSING_UNIT: "ไม่พบหน่วย",
    MISSING_PRICE: "ไม่พบราคา",
}

SELECT_ROWS_SQL = (
    "SELECT document_no, line_no, document_date, document_type, material_code, material_name, "
    "material_unit, branch FROM document_transactions "
    "WHERE document_date BETWEEN %s AND %s AND material_cost = 0 AND " + UNLOCKED_SQL + " "
    "ORDER BY document_date, document_no, line_no"
)
UPDATE_SQL = (
    "UPDATE document_transactions SET material_cost = %s "
    "WHERE document_no = %s AND line_no = %s AND material_cost = 0 AND " + UNLOCKED_SQL
)
SELECT_MATERIAL_ROWS_SQL = (
    "SELECT document_no, line_no, document_date, document_type, material_code, material_name, "
    "material_unit, branch FROM document_transactions "
    "WHERE material_code = %s AND document_date >= %s{until} AND " + UNLOCKED_SQL + " "
    "ORDER BY document_date, document_no, line_no"
)
REPRICE_SQL = (
    "UPDATE document_transactions SET material_cost = %s WHERE document_no = %s AND line_no = %s AND "
    + UNLOCKED_SQL
)
SELECT_CODE_ROWS_SQL = (
    "SELECT document_no, line_no, document_date, document_type, material_code, material_name, "
    "material_unit, branch FROM document_transactions "
    "WHERE material_code = %s{conditions} AND " + UNLOCKED_SQL + " "
    "ORDER BY document_date, document_no, line_no"
)
RESET_UNIT_COSTS_SQL = (
    "UPDATE document_transactions SET material_cost = 0 "
    "WHERE material_code = %s AND material_cost <> 0 AND TRIM(material_unit) IN ({units}) AND " + UNLOCKED_SQL
)


def _clean_units(units) -> list:
    return list(dict.fromkeys(u.strip() for u in units if u and u.strip()))


@dataclass
class PriceIssue:
    reason: str
    material_code: str
    material_name: str
    material_unit: str
    document_no: str
    document_date: date
    document_type: str
    branch: str
    detail: str = ""


@dataclass
class PriceUpdateResult:
    start_date: date
    end_date: date | None  # None: open-ended reprice range
    checked: int = 0
    updated: int = 0
    updates: list = field(default_factory=list)  # (material_cost, document_no, line_no)
    issues: list = field(default_factory=list)


def _decimal(value) -> Decimal:
    if isinstance(value, Decimal128):
        return value.to_decimal()
    return Decimal(str(value))


def _thai_date(value: datetime) -> date:
    # pymongo returns naive UTC datetimes unless the client is tz_aware
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(THAI_TZ).date()


def find_unit(ingredient: dict, unit: str):
    """(code, name, factorToBase) of the ingredient unit matching `unit` by code or name, else None."""
    unit = (unit or "").strip()
    for item in ingredient.get("units") or []:
        if unit in ((item.get("code") or "").strip(), (item.get("name") or "").strip()):
            return item["code"], item.get("name") or item["code"], _decimal(item["factorToBase"])
    base_unit = (ingredient.get("baseUnit") or "").strip()
    if unit and unit == base_unit:
        return base_unit, base_unit, Decimal(1)
    return None


def _unit_factor(ingredient: dict, unit: str):
    found = find_unit(ingredient, unit)
    return found[2] if found else None


def _price_on(history: list, effective_dates: list, document_date: date):
    index = bisect_right(effective_dates, document_date)
    return history[index - 1] if index else None


def resolve_prices(rows: list, ingredients: dict, price_history: dict, result: PriceUpdateResult) -> None:
    """Fill result.updates and result.issues for document rows (dicts from SELECT_ROWS_SQL)."""
    effective_dates = {
        code: [_thai_date(doc["effectiveAt"]) for doc in docs] for code, docs in price_history.items()
    }
    for row in rows:
        result.checked += 1
        code = (row["material_code"] or "").strip()
        unit = (row["material_unit"] or "").strip()

        def issue(reason, detail=""):
            result.issues.append(PriceIssue(
                reason, code, row["material_name"], unit, row["document_no"],
                row["document_date"], row["document_type"], row["branch"], detail,
            ))

        ingredient = ingredients.get(code)
        if ingredient is None:
            issue(MISSING_INGREDIENT, "ไม่มีรหัสนี้ใน ingredients")
            continue
        factor = _unit_factor(ingredient, unit)
        if factor is None:
            known = ", ".join(u.get("code", "") for u in ingredient.get("units") or []) or "-"
            issue(MISSING_UNIT, f"หน่วยที่มีในระบบ: {known}")
            continue
        price_doc = _price_on(price_history.get(code, []), effective_dates.get(code, []), row["document_date"])
        if price_doc is None:
            issue(MISSING_PRICE, "ไม่มีราคาที่มีผลในหรือก่อนวันที่เอกสาร")
            continue
        base_quantity = _decimal(price_doc["baseQuantity"])
        if base_quantity <= 0:
            issue(MISSING_PRICE, f"baseQuantity ไม่ถูกต้อง ({base_quantity}) ใน ingredient_prices")
            continue
        unit_price = (_decimal(price_doc["price"]["amount"]) / base_quantity * factor).quantize(CENT, ROUND_HALF_UP)
        result.updates.append((unit_price, row["document_no"], row["line_no"]))


def _format_date(value: date) -> str:
    return f"{value:%d/%m/%Y}"


def _grouped_issues(issues: list) -> list:
    groups = defaultdict(list)
    for item in issues:
        groups[(item.reason, item.material_code, item.material_unit)].append(item)
    return sorted(groups.values(), key=lambda g: (g[0].reason, g[0].material_code, g[0].material_unit))


def build_issue_report(result: PriceUpdateResult) -> tuple[str, str, list]:
    """(subject, summary, [(heading, headers, rows)]) for the issue email and its PDF."""
    period = f"{_format_date(result.start_date)} - {_format_date(result.end_date)}"
    groups = _grouped_issues(result.issues)
    subject = f"[Document Prices] พบรายการที่อัปเดตราคาไม่ได้ {len(groups)} รายการ ({period})"
    summary = (
        f"ช่วงวันที่เอกสาร {period}\n"
        f"ตรวจสอบ {result.checked} แถว อัปเดตราคาแล้ว {result.updated} แถว "
        f"อัปเดตไม่ได้ {len(result.issues)} แถว ({len(groups)} รายการ)\n"
        "กรุณาเพิ่ม/แก้ไขข้อมูลใน ingredients หรือ ingredient_prices แล้วรันอีกครั้ง:\n"
        f"python -m app.services.update_document_prices --month {result.start_date.month} "
        f"--year {result.start_date.year}"
    )
    headers = ["ปัญหา", "รหัสสินค้า", "ชื่อสินค้า", "หน่วยในเอกสาร", "จำนวนแถว", "วันที่เอกสาร", "ตัวอย่างเอกสาร", "รายละเอียด"]
    rows = []
    for group in groups:
        first = group[0]
        dates = sorted({i.document_date for i in group})
        date_range = _format_date(dates[0]) if len(dates) == 1 else f"{_format_date(dates[0])} - {_format_date(dates[-1])}"
        samples = ", ".join(list(dict.fromkeys(i.document_no for i in group))[:SAMPLE_DOCUMENTS])
        rows.append([REASON_LABELS[first.reason], first.material_code, first.material_name, first.material_unit,
                     str(len(group)), date_range, samples, first.detail])
    return subject, summary, [("รายการที่อัปเดตราคาไม่ได้", headers, rows)]


def _write_updates(mysql_client, updates: list, sql: str = UPDATE_SQL) -> int:
    updated = 0
    with mysql_client.get_connection() as connection:
        cursor = None
        try:
            connection.start_transaction()
            cursor = connection.cursor()
            for offset in range(0, len(updates), BATCH_SIZE):
                cursor.executemany(sql, updates[offset:offset + BATCH_SIZE])
                updated += cursor.rowcount
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            if cursor is not None:
                cursor.close()
    return updated


def _send_issue_email(result: PriceUpdateResult) -> None:
    from app.services.report_pdf import send_report_email

    subject, summary, sections = build_issue_report(result)
    send_report_email(RECIPIENTS_ENV, subject, summary, sections,
                      f"document-price-issues-{result.start_date:%Y-%m}.pdf")


def update_document_prices(start_date: date, end_date: date, *, dry_run: bool = False,
                        mysql_client=None, ingredient_repository=None) -> PriceUpdateResult:
    """Update zero-cost rows dated start_date..end_date and email unresolved rows (not in dry_run)."""
    if start_date > end_date:
        raise ValueError(f"start_date {start_date} is after end_date {end_date}")
    if mysql_client is None:
        from app.db import mysql_client
    if ingredient_repository is None:
        from app.repositories.ingredient_repository import IngredientRepository
        ingredient_repository = IngredientRepository()

    started = perf_counter()
    result = PriceUpdateResult(start_date, end_date)
    ensure_tables_for(mysql_client)
    with mysql_client.get_cursor() as cursor:
        cursor.execute(SELECT_ROWS_SQL, (start_date, end_date))
        rows = cursor.fetchall()

    codes = sorted({(row["material_code"] or "").strip() for row in rows})
    if codes:
        ingredients = ingredient_repository.get_units_by_codes(codes)
        price_history = ingredient_repository.get_price_history_by_codes(codes, end_date)
        resolve_prices(rows, ingredients, price_history, result)

    if not dry_run:
        if result.updates:
            result.updated = _write_updates(mysql_client, result.updates)
        if result.issues:
            _send_issue_email(result)
    logger.info(
        "Document prices %s start=%s end=%s checked=%d priced=%d updated=%d issues=%d elapsed_seconds=%.3f",
        "dry run" if dry_run else "updated", start_date, end_date, result.checked, len(result.updates),
        result.updated, len(result.issues), perf_counter() - started,
    )
    return result


def reprice_material(code: str, start_date: date, *, dry_run: bool = False,
                     mysql_client=None, ingredient_repository=None) -> PriceUpdateResult:
    """Recalculate material_cost of all `code` rows where a price effective on start_date applies.

    Existing costs (including ones from POS) are overwritten. Unresolved rows are left unchanged
    and returned in result.issues; no email is sent because the caller reports them.
    """
    if mysql_client is None:
        from app.db import mysql_client
    if ingredient_repository is None:
        from app.repositories.ingredient_repository import IngredientRepository
        ingredient_repository = IngredientRepository()

    started = perf_counter()
    next_date = ingredient_repository.get_next_price_date(code, start_date)
    end_date = None if next_date is None else next_date - timedelta(days=1)
    result = PriceUpdateResult(start_date, end_date)
    sql = SELECT_MATERIAL_ROWS_SQL.format(until="" if next_date is None else " AND document_date < %s")
    params = (code, start_date) if next_date is None else (code, start_date, next_date)
    ensure_tables_for(mysql_client)
    with mysql_client.get_cursor() as cursor:
        cursor.execute(sql, params)
        rows = cursor.fetchall()

    if rows:
        # No price of this code is effective after start_date inside the range.
        resolve_prices(rows, ingredient_repository.get_units_by_codes([code]),
                       ingredient_repository.get_price_history_by_codes([code], start_date), result)
        if not dry_run and result.updates:
            result.updated = _write_updates(mysql_client, result.updates, REPRICE_SQL)
    logger.info(
        "Material repriced%s code=%s start=%s end=%s checked=%d priced=%d updated=%d issues=%d elapsed_seconds=%.3f",
        " (dry run)" if dry_run else "", code, start_date, end_date or "-", result.checked,
        len(result.updates), result.updated, len(result.issues), perf_counter() - started,
    )
    return result


def price_code_rows(code: str, units: list | None = None, *, zero_cost_only: bool, dry_run: bool = False,
                    mysql_client=None, ingredient_repository=None) -> PriceUpdateResult:
    """Price every document row of `code` (optionally only material_unit in `units`) with the
    price effective on each row's date. zero_cost_only=False overwrites existing costs.
    Unresolved rows are left unchanged. Dates span the matched rows (None if none).
    """
    if mysql_client is None:
        from app.db import mysql_client
    if ingredient_repository is None:
        from app.repositories.ingredient_repository import IngredientRepository
        ingredient_repository = IngredientRepository()

    started = perf_counter()
    conditions, params = "", [code]
    if zero_cost_only:
        conditions += " AND material_cost = 0"
    if units is not None:
        units = _clean_units(units)
        if not units:
            return PriceUpdateResult(None, None)
        conditions += f" AND TRIM(material_unit) IN ({', '.join(['%s'] * len(units))})"
        params += units
    ensure_tables_for(mysql_client)
    with mysql_client.get_cursor() as cursor:
        cursor.execute(SELECT_CODE_ROWS_SQL.format(conditions=conditions), tuple(params))
        rows = cursor.fetchall()

    dates = [row["document_date"] for row in rows]
    result = PriceUpdateResult(min(dates) if dates else None, max(dates) if dates else None)
    if rows:
        resolve_prices(rows, ingredient_repository.get_units_by_codes([code]),
                       ingredient_repository.get_price_history_by_codes([code], result.end_date), result)
        if not dry_run and result.updates:
            result.updated = _write_updates(mysql_client, result.updates,
                                            UPDATE_SQL if zero_cost_only else REPRICE_SQL)
    logger.info(
        "Code rows priced%s code=%s units=%s zero_cost_only=%s checked=%d priced=%d updated=%d issues=%d "
        "elapsed_seconds=%.3f", " (dry run)" if dry_run else "", code, ",".join(units or ["*"]), zero_cost_only,
        result.checked, len(result.updates), result.updated, len(result.issues), perf_counter() - started,
    )
    return result


def fill_unit_prices(code: str, units: list, **kwargs) -> PriceUpdateResult:
    """Price zero-cost rows of `code` whose material_unit is one of `units` (a newly added unit)."""
    return price_code_rows(code, units, zero_cost_only=True, **kwargs)


def reset_unit_costs(code: str, units: list, *, mysql_client=None) -> int:
    """Set material_cost = 0 for rows of `code` in a removed unit; returns the changed row count."""
    if mysql_client is None:
        from app.db import mysql_client
    units = _clean_units(units)
    if not units:
        return 0
    ensure_tables_for(mysql_client)
    with mysql_client.get_connection() as connection:
        cursor = None
        try:
            connection.start_transaction()
            cursor = connection.cursor()
            cursor.execute(RESET_UNIT_COSTS_SQL.format(units=", ".join(["%s"] * len(units))), (code, *units))
            count = cursor.rowcount
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            if cursor is not None:
                cursor.close()
    logger.info("Unit costs reset code=%s units=%s rows=%d", code, ",".join(units), count)
    return count


def summarize_reprice(result: PriceUpdateResult) -> dict:
    """JSON-friendly summary of a reprice_material / fill_unit_prices result."""
    return {
        "start_date": result.start_date.isoformat() if result.start_date else None,
        "end_date": result.end_date.isoformat() if result.end_date else None,
        "checked": result.checked,
        "priced": len(result.updates),
        "updated": result.updated,
        "issues": [
            {"reason": REASON_LABELS[g[0].reason], "material_unit": g[0].material_unit, "rows": len(g),
             "documents": list(dict.fromkeys(i.document_no for i in g))[:SAMPLE_DOCUMENTS], "detail": g[0].detail}
            for g in _grouped_issues(result.issues)
        ],
    }


def update_month(month: int | None = None, year: int | None = None, **kwargs) -> PriceUpdateResult:
    today = datetime.now(THAI_TZ).date()
    month = today.month if month is None else month
    year = today.year if year is None else year
    start = date(year, month, 1)
    return update_document_prices(start, date(year, month, calendar.monthrange(year, month)[1]), **kwargs)


def cli(argv: list[str] | None = None) -> None:
    from app.logging_config import configure_logging

    parser = argparse.ArgumentParser(description="Fill zero material_cost in document_transactions from ingredient_prices.")
    parser.add_argument("--month", type=int, choices=range(1, 13), help="Month (default: current month)")
    parser.add_argument("--year", type=int, choices=range(1, 10000), metavar="YEAR",
                        help="Gregorian year (default: current year)")
    parser.add_argument("--dry-run", action="store_true", help="Only report; do not update or send email")
    parser.add_argument("--code", help="Reprice all rows of this material code (overwrites existing costs)")
    parser.add_argument("--from", dest="from_date", type=date.fromisoformat, metavar="YYYY-MM-DD",
                        help="Effective date of the new price; required with --code")
    args = parser.parse_args(argv)
    if (args.code is None) != (args.from_date is None):
        parser.error("--code and --from must be used together")
    if args.code and (args.month or args.year):
        parser.error("--month/--year cannot be combined with --code")
    configure_logging(log_file="update-document-prices.log")
    if args.code:
        result = reprice_material(args.code.strip(), args.from_date, dry_run=args.dry_run)
        print(summarize_reprice(result))
        return
    result = update_month(args.month, args.year, dry_run=args.dry_run)
    print(f"checked={result.checked} priced={len(result.updates)} updated={result.updated} "
          f"issues={len(result.issues)} issue_items={len(_grouped_issues(result.issues))}")


if __name__ == "__main__":
    cli()
