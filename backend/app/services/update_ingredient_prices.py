"""Record Central Kitchen direct-receipt (ใบรับสินค้าตรง) prices into ingredient_prices.

For each receipt line of the period:
1. material_code must exist in ingredients and already have prices in ingredient_prices.
2. material_unit must be one of the ingredient's units.
3. The net unit price (qty × material_cost − discount) ÷ qty, excluding VAT, is stored in the
   ingredient_prices model with effectiveAt = document_date (Thai midnight). When a code has
   several lines on the same day, the latest line (document_no, line_no) wins.

Documents are keyed by (source.type, ingredientCode, effectiveAt), so reruns are idempotent and a
re-imported month replaces this source's prices in that month. A summary with errors and changed
prices is emailed to PRICE_ISSUE_REPORT_TO after every run (except --dry-run).

Recipes using codes whose price was inserted, changed or removed are then recosted on every
affected date (app.services.recipe_service.recost_after_price_change), so each receipt price is
used from its document date until the next price; central kitchen outputs of those recipes get
new prices and their documents are repriced.

Manual run: python -m app.services.update_ingredient_prices --month 11 --year 2026 [--dry-run]
"""

import argparse
import calendar
import logging
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from time import perf_counter

from bson.decimal128 import Decimal128

from app.services.update_document_prices import RECIPIENTS_ENV, THAI_TZ, _decimal, find_unit

logger = logging.getLogger("app.services.update_ingredient_prices")

SOURCE_TYPE = "pos_direct_receipt"
DOCUMENT_TYPE = "ใบรับสินค้าตรง"
BRANCH = "Central Kitchen"
PRICE_SCALE = Decimal("0.0001")

MISSING_INGREDIENT = "missing_ingredient"
MISSING_PRICE_HISTORY = "missing_price_history"
MISSING_UNIT = "missing_unit"
INVALID_AMOUNT = "invalid_amount"
ERROR_LABELS = {
    MISSING_INGREDIENT: "ไม่พบรหัสสินค้าใน ingredients",
    MISSING_PRICE_HISTORY: "ไม่พบรหัสสินค้าใน ingredient_prices",
    MISSING_UNIT: "ไม่พบหน่วย",
    INVALID_AMOUNT: "จำนวน/ราคาไม่ถูกต้อง",
}
OUTCOME_LABELS = {"inserted": "เพิ่มใหม่", "updated": "แก้ไข", "unchanged": "ไม่เปลี่ยน"}

SELECT_ROWS_SQL = (
    "SELECT document_no, line_no, document_date, material_code, material_name, material_unit, "
    "qty, material_cost, discount FROM document_transactions "
    "WHERE document_type = %s AND branch = %s AND document_date BETWEEN %s AND %s "
    "ORDER BY document_date, document_no, line_no"
)


@dataclass
class ReceiptError:
    reason: str
    material_code: str
    material_name: str
    material_unit: str
    document_no: str
    line_no: int
    document_date: date
    detail: str = ""


@dataclass
class ReceiptPrice:
    material_name: str
    document_date: date
    document_no: str
    line_no: int
    unit: str
    amount: Decimal
    document: dict
    outcome: str = ""


@dataclass
class ReceiptSyncResult:
    start_date: date
    end_date: date
    checked: int = 0
    prices: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    deleted: int = 0
    recipes: dict | None = None  # recipe recost summary (app.services.recipe_service)
    def count(self, outcome: str) -> int:
        return sum(1 for p in self.prices if p.outcome == outcome)


def net_unit_price(qty, material_cost, discount) -> Decimal:
    qty = Decimal(qty)
    return ((qty * Decimal(material_cost) - Decimal(discount or 0)) / qty).quantize(PRICE_SCALE, ROUND_HALF_UP)


def build_prices(rows: list, ingredients: dict, codes_with_prices: set, result: ReceiptSyncResult) -> None:
    """Validate receipt rows and fill result.prices (one per code per day, latest line) and result.errors."""
    latest = {}
    for row in rows:
        result.checked += 1
        code = (row["material_code"] or "").strip()
        unit = (row["material_unit"] or "").strip()

        def error(reason, detail=""):
            result.errors.append(ReceiptError(
                reason, code, row["material_name"], unit, row["document_no"], row["line_no"],
                row["document_date"], detail,
            ))

        ingredient = ingredients.get(code)
        if ingredient is None:
            error(MISSING_INGREDIENT)
            continue
        if code not in codes_with_prices:
            error(MISSING_PRICE_HISTORY)
            continue
        found = find_unit(ingredient, unit)
        if found is None:
            known = ", ".join(u.get("code", "") for u in ingredient.get("units") or []) or "-"
            error(MISSING_UNIT, f"หน่วยที่มีในระบบ: {known}")
            continue
        unit_code, unit_name, factor = found
        if Decimal(row["qty"]) <= 0:
            error(INVALID_AMOUNT, f"qty = {row['qty']}")
            continue
        amount = net_unit_price(row["qty"], row["material_cost"], row["discount"])
        if amount < 0:
            error(INVALID_AMOUNT, f"ราคาสุทธิติดลบ ({amount})")
            continue
        document_date = row["document_date"]
        effective_at = datetime(document_date.year, document_date.month, document_date.day, tzinfo=THAI_TZ)
        document = {
            "ingredientCode": code,
            "price": {
                "amount": Decimal128(amount),
                "quantity": Decimal128("1"),
                "unitCode": unit_code,
                "unitName": unit_name,
                "currency": "THB",
            },
            "baseQuantity": Decimal128(factor),
            "baseUnit": ingredient["baseUnit"],
            "effectiveAt": effective_at,
            "source": {
                "type": SOURCE_TYPE,
                "branch": BRANCH,
                "documentType": DOCUMENT_TYPE,
                "documentNo": row["document_no"],
                "lineNo": row["line_no"],
            },
        }
        latest[(code, document_date)] = ReceiptPrice(
            row["material_name"], document_date, row["document_no"], row["line_no"], unit_code, amount, document,
        )
    result.prices = list(latest.values())


def _format_date(value: date) -> str:
    return f"{value:%d/%m/%Y}"


def build_summary_report(result: ReceiptSyncResult) -> tuple[str, str, list]:
    """(subject, summary, [(heading, headers, rows)]) for the summary email and its PDF."""
    period = f"{_format_date(result.start_date)} - {_format_date(result.end_date)}"
    status = f"พบ Error {len(result.errors)} แถว" if result.errors else "เรียบร้อย"
    subject = f"[Ingredient Prices] อัปเดตราคาจากใบรับสินค้าตรง Central Kitchen {status} ({period})"
    summary = (
        f"ช่วงวันที่เอกสาร {period}\n"
        f"ตรวจสอบ {result.checked} แถว ราคา {len(result.prices)} รายการ (รหัส/วัน): "
        f"เพิ่มใหม่ {result.count('inserted')} แก้ไข {result.count('updated')} "
        f"ไม่เปลี่ยน {result.count('unchanged')} ลบราคาที่ไม่มีในเอกสารแล้ว {result.deleted}\n"
        f"Error {len(result.errors)} แถว"
    )
    if result.errors:
        summary += (
            "\nกรุณาแก้ไขข้อมูลใน ingredients / ingredient_prices หรือในเอกสาร POS แล้วรันอีกครั้ง:\n"
            f"python -m app.services.update_ingredient_prices --month {result.start_date.month} "
            f"--year {result.start_date.year}"
        )
    error_headers = ["ปัญหา", "รหัสสินค้า", "ชื่อสินค้า", "หน่วย", "เอกสาร", "บรรทัด", "วันที่", "รายละเอียด"]
    error_rows = [
        [ERROR_LABELS[e.reason], e.material_code, e.material_name, e.material_unit, e.document_no,
         str(e.line_no), _format_date(e.document_date), e.detail]
        for e in sorted(result.errors, key=lambda e: (e.reason, e.material_code, e.document_date, e.document_no))
    ]
    changed = [p for p in result.prices if p.outcome in ("inserted", "updated")]
    price_headers = ["สถานะ", "รหัสสินค้า", "ชื่อสินค้า", "วันที่มีผล", "ราคา/หน่วย", "หน่วย", "เอกสาร"]
    price_rows = [
        [OUTCOME_LABELS[p.outcome], p.document["ingredientCode"], p.material_name, _format_date(p.document_date),
         f"{p.amount:,.4f}", p.unit, f"{p.document_no} #{p.line_no}"]
        for p in sorted(changed, key=lambda p: (p.document["ingredientCode"], p.document_date))
    ]
    return subject, summary, [("Error", error_headers, error_rows), ("ราคาที่เพิ่ม/แก้ไข", price_headers, price_rows)]


def _send_summary_email(result: ReceiptSyncResult) -> None:
    from app.services.report_pdf import send_report_email

    subject, summary, sections = build_summary_report(result)
    send_report_email(RECIPIENTS_ENV, subject, summary, sections,
                      f"ingredient-prices-{result.start_date:%Y-%m}.pdf")


def _recost_recipes(result: ReceiptSyncResult, deleted_keys: list, ingredient_repository) -> dict | None:
    """Recost recipes using codes whose receipt price was inserted, changed or removed."""
    from app.services.recipe_costing import thai_date
    from app.services.recipe_service import recost_after_price_change

    keys = [(p.document["ingredientCode"], p.document["effectiveAt"]) for p in result.prices
            if p.outcome in ("inserted", "updated")] + list(deleted_keys)
    changes = {}
    for code, effective in keys:
        changes.setdefault(code, set()).add(thai_date(effective))
    return recost_after_price_change(changes, ingredient_repository, actor="pos-direct-receipt")


def update_ingredient_prices(start_date: date, end_date: date, *, dry_run: bool = False,
                             mysql_client=None, ingredient_repository=None) -> ReceiptSyncResult:
    if start_date > end_date:
        raise ValueError(f"start_date {start_date} is after end_date {end_date}")
    if mysql_client is None:
        from app.db import mysql_client
    if ingredient_repository is None:
        from app.repositories.ingredient_repository import IngredientRepository
        ingredient_repository = IngredientRepository()

    started = perf_counter()
    result = ReceiptSyncResult(start_date, end_date)
    with mysql_client.get_cursor() as cursor:
        cursor.execute(SELECT_ROWS_SQL, (DOCUMENT_TYPE, BRANCH, start_date, end_date))
        rows = cursor.fetchall()

    codes = sorted({(row["material_code"] or "").strip() for row in rows})
    if codes:
        build_prices(rows, ingredient_repository.get_units_by_codes(codes),
                     ingredient_repository.get_codes_with_prices(codes), result)

    if not dry_run:
        synced = ingredient_repository.sync_source_prices(
            SOURCE_TYPE, [p.document for p in result.prices], start_date, end_date,
        )
        for price in result.prices:
            price.outcome = synced["outcomes"][(price.document["ingredientCode"], price.document["effectiveAt"])]
        result.deleted = synced["deleted"]
        result.recipes = _recost_recipes(result, synced.get("deleted_keys", []), ingredient_repository)
        _send_summary_email(result)
    logger.info(
        "Ingredient prices from direct receipts %s start=%s end=%s checked=%d prices=%d inserted=%d "
        "updated=%d unchanged=%d deleted=%d errors=%d elapsed_seconds=%.3f",
        "dry run" if dry_run else "synced", start_date, end_date, result.checked, len(result.prices),
        result.count("inserted"), result.count("updated"), result.count("unchanged"), result.deleted,
        len(result.errors), perf_counter() - started,
    )
    return result


def update_month(month: int | None = None, year: int | None = None, **kwargs) -> ReceiptSyncResult:
    today = datetime.now(THAI_TZ).date()
    month = today.month if month is None else month
    year = today.year if year is None else year
    return update_ingredient_prices(
        date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1]), **kwargs,
    )


def cli(argv: list[str] | None = None) -> None:
    from app.logging_config import configure_logging

    parser = argparse.ArgumentParser(
        description="Record Central Kitchen direct-receipt prices into ingredient_prices.")
    parser.add_argument("--month", type=int, choices=range(1, 13), help="Month (default: current month)")
    parser.add_argument("--year", type=int, choices=range(1, 10000), metavar="YEAR",
                        help="Gregorian year (default: current year)")
    parser.add_argument("--dry-run", action="store_true", help="Only validate; do not write or send email")
    args = parser.parse_args(argv)
    configure_logging(log_file="update-ingredient-prices.log")
    result = update_month(args.month, args.year, dry_run=args.dry_run)
    print(f"checked={result.checked} prices={len(result.prices)} inserted={result.count('inserted')} "
        f"updated={result.count('updated')} unchanged={result.count('unchanged')} "
        f"deleted={result.deleted} errors={len(result.errors)}")


if __name__ == "__main__":
    cli()
