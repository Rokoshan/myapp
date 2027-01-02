"""Power Query endpoints for stock movement (X-API-Key, included from app/api.py).

GET /api/v1/stock-movement/waste?year=&month=[&branch_key=][&group_by=branch|material]
    branch: confirmed waste document count and amount per branch (drafts are reported separately).
    material: confirmed waste quantity per branch and material, also converted to the base unit.
GET /api/v1/stock-movement/sales-usage?year=&month=[&branch_key=][&group_by=material|product]
    material: theoretical material usage = sales x recipe (see app/services/sales_usage.py), in the base unit
              and in the Order From unit when it converts.
    product: sales per product with the recipe status (RECIPE / PARTIAL / NO_RECIPE / SET) for auditing.
GET /api/v1/stock-movement/stockonly-usage?year=&month=[&branch_key=][&group_by=material|product]
    the same calculation for POS stock-only items (table stock_only, imported from 2026-12); these are not
    in the sales bills, so add both. product rows report sold_quantity as the stock-only quantity.
GET /api/v1/stock-movement/reconcile?year=&month=[&branch_key=]
    branch stock reconciliation per material (app/services/stock_reconcile.py): opening carry-forward + receipts
    - transfers out - waste - sales and stock-only usage = expected closing, compared with the next month's
    carry-forward (else the branch's Ending Mockup snapshot, closing_source 'mockup'). Quantities in the base
    unit and display_* in the display unit (Settings, else Order From).
    The portal report is app/stock_report_api.py.

Usage is calculated on request from the published versions, so publishing a version changes the result for
bill dates on or after its effective_from (also past months when effective_from is in the past).

branch_key is the shopinfo key; the central kitchen is 'CK'. Quantities and amounts are decimal strings.
"""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Response

from app.food_cost_api import _ingredients, _json, _month_range
from app.repositories.recipe_repository import open_connection
from app.repositories.stock_movement_repository import CK_CODE, StockMovementRepository
from app.repositories.waste_repository import WasteRepository
from app.services import stock_insights
from app.services.recipe_costing import find_unit
from app.services.sales_usage import RecipeBook, compute
from app.services.stock_reconcile import (
    CARRY_FORWARD, QUANTITIES, RECEIPTS, STATUS_TEXT, TOLERANCE_PERCENT, TRANSFER_OUT, Reconciliation,
    display_factor,
)

router = APIRouter(prefix="/api/v1/stock-movement", tags=["stock-movement"])
CENTRAL_KITCHEN = "Central Kitchen"
NOT_IN_CATALOG = "ไม่อยู่ในแคตตาล็อก"
ORDER_FROM_UNRESOLVED = "unresolved"
ORDER_FROM_MISSING = "none"

Year = Annotated[int, Query(ge=2000, le=9999)]
Month = Annotated[int, Query(ge=1, le=12)]
BranchKey = Annotated[str | None, Query(max_length=32)]


def _round(value: Decimal | None) -> Decimal | None:
    return None if value is None else value.quantize(Decimal("0.000001"))


def _base(ingredient: dict | None, unit: str, quantity: Decimal) -> tuple[str | None, Decimal | None]:
    found = find_unit(ingredient, unit) if ingredient else None
    return (ingredient.get("baseUnit"), quantity * found[2]) if found else (None, None)


def _order(ingredient: dict | None, unit: str | None, base_unit: str, quantity: Decimal) -> Decimal | None:
    found = find_unit(ingredient, unit) if ingredient and unit else None
    if not found or not found[2] or (ingredient.get("baseUnit") or "").strip() != base_unit:
        return None
    return quantity / found[2]


@router.get("/waste")
def waste(response: Response, year: Year, month: Month, branch_key: BranchKey = None,
          group_by: Literal["branch", "material"] = "branch"):
    """Confirmed waste of a month per branch (group_by=branch) or per branch and material (group_by=material)."""
    start, end = _month_range(year, month)
    with open_connection() as connection:
        repository = StockMovementRepository(connection)
        names = repository.branch_names()
        if group_by == "branch":
            rows = repository.waste_totals(start, end, branch_key)
        else:
            rows = repository.waste_materials(start, end, branch_key)
    response.headers["Cache-Control"] = "no-store"
    head = {"year": year, "month": month}
    if group_by == "material":
        ingredients = _ingredients().find_ingredients({row["material_code"] for row in rows}) if rows else {}
        result = []
        for row in rows:
            base_unit, base_quantity = _base(ingredients.get(row["material_code"]), row["material_unit"],
                                             row["quantity"])
            result.append({**head, "branch_key": row["branch_code"],
                           "branch_name": names.get(row["branch_code"], row["branch_code"]),
                           "material_code": row["material_code"], "material_name": row["material_name"],
                           "material_unit": row["material_unit"], "quantity": row["quantity"],
                           "base_unit": base_unit, "base_quantity": _round(base_quantity), "amount": row["amount"],
                           "document_count": row["document_count"]})
        return _json(result)
    branches = defaultdict(lambda: {"document_count": 0, "total_amount": Decimal(0),
                                    "draft_count": 0, "draft_amount": Decimal(0)})
    for row in rows:
        item = branches[row["branch_code"]]
        if row["status"] == "CONFIRMED":
            item["document_count"] += row["document_count"]
            item["total_amount"] += row["total_amount"]
        elif row["status"] == "DRAFT":
            item["draft_count"] += row["document_count"]
            item["draft_amount"] += row["total_amount"]
    order = sorted(branches, key=lambda code: (code != "CK", int(code) if code.isdigit() else 0, code))
    return _json([{**head, "branch_key": code, "branch_name": names.get(code, code), **branches[code]}
                  for code in order])


@router.get("/sales-usage")
def sales_usage(response: Response, year: Year, month: Month, branch_key: BranchKey = None,
                group_by: Literal["material", "product"] = "material"):
    """Theoretical material usage of a month from POS sales and the recipe version effective on each bill date."""
    return _usage(response, "daily_sales", year, month, branch_key, group_by)


@router.get("/stockonly-usage")
def stockonly_usage(response: Response, year: Year, month: Month, branch_key: BranchKey = None,
                    group_by: Literal["material", "product"] = "material"):
    """Theoretical material usage of POS stock-only items (served without a sale), calculated like sales-usage."""
    return _usage(response, "daily_stockonly", year, month, branch_key, group_by)


def _compute_usage(repository: StockMovementRepository, load: str, start, end, branch_key: str | None):
    """(materials, products, ingredients of sub-recipe outputs) of daily_sales or daily_stockonly rows."""
    sales = getattr(repository, load)(start, end, branch_key)
    book = RecipeBook(repository.branch_recipe_versions(end))
    set_codes = repository.set_codes()
    producers = {code for code, _ in book.producers}
    ingredients = _ingredients().find_ingredients(producers) if producers else {}
    materials, products = compute(sales, book, set_codes, ingredients)
    return materials, products, ingredients


def _usage(response: Response, load: str, year: int, month: int, branch_key: str | None, group_by: str):
    """load: the repository method returning one row per branch, day and product."""
    start, end = _month_range(year, month)
    with open_connection() as connection:
        repository = StockMovementRepository(connection)
        names = repository.branch_names()
        materials, products, ingredients = _compute_usage(repository, load, start, end, branch_key)
        codes = sorted({item["material_code"] for item in materials})
        order_units = ({row["material_code"]: row["material_unit"]
                        for row in WasteRepository(connection).order_materials(codes)} if codes else {})
    response.headers["Cache-Control"] = "no-store"
    head = {"year": year, "month": month}
    if group_by == "product":
        return _json([{**head, **item, "branch_name": names.get(item["branch_key"], item["branch_key"])}
                      for item in products])
    master = {**ingredients, **(_ingredients().find_ingredients(codes) if codes else {})}
    result = []
    for item in materials:
        unit = order_units.get(item["material_code"])
        result.append({**head, **item, "quantity": _round(item["quantity"]),
                       "branch_name": names.get(item["branch_key"], item["branch_key"]),
                       "order_unit": unit,
                       "order_quantity": _round(_order(master.get(item["material_code"]), unit, item["base_unit"],
                                                       item["quantity"]))})
    return _json(result)


class BranchNotFound(LookupError):
    pass


def _previous_month_start(start: date) -> date:
    return (start - timedelta(days=1)).replace(day=1)


def _branch_shop(repository: StockMovementRepository, branch_key: str) -> tuple[str, str]:
    """(document branch name, display name) of a sales branch; BranchNotFound for CK or unknown keys."""
    shop = repository.shop(branch_key) if branch_key != CK_CODE else None
    if shop is None or (shop["branch"] or "").strip() in ("", CENTRAL_KITCHEN):
        raise BranchNotFound(branch_key)
    branch = shop["branch"].strip()
    return branch, shop["branch_thai"] or branch


def _is_component(row: dict) -> bool:
    return (row["product_name"] or "").rstrip().endswith("**")


def sales_continuity_branch(connection, year: int, month: int, branch_key: str) -> dict:
    """Sales continuity of the branch's menus (sales and stock-only, set components excluded)."""
    start, end = _month_range(year, month)
    repository = StockMovementRepository(connection)
    _, name = _branch_shop(repository, branch_key)
    bill_days = repository.bill_dates(branch_key, start, end)
    last = max(bill_days) if bill_days else start - timedelta(days=1)
    calendar = [start + timedelta(days=i) for i in range((last - start).days + 1)]
    rows = [row for row in repository.daily_sales(start, end, branch_key) + repository.daily_stockonly(
        start, end, branch_key) if not _is_component(row)]
    excluded = repository.continuity_exclusions()
    hidden = {row["product_code"] for row in rows if row["product_code"] in excluded}
    rows = [row for row in rows if row["product_code"] not in excluded]
    catalog = repository.catalog(year, month)
    products = stock_insights.sales_continuity(rows, calendar, bill_days)
    for item in products:
        for key in ("total_quantity", "gap_ratio"):
            item[key] = _round(item[key])
        item["average_per_sold_day"] = item["average_per_sold_day"].quantize(Decimal("0.01"))
        product = catalog.get(item["product_code"]) or {}
        item["group_name"] = (product.get("group_name") or "").strip() or NOT_IN_CATALOG
        item["department_name"] = (product.get("department_name") or "").strip() or NOT_IN_CATALOG
    return {"year": year, "month": month, "branch_key": branch_key, "branch_name": name, "days": calendar,
            "bill_days": bill_days, "missing_days": [day for day in calendar if day not in set(bill_days)],
            "excluded_count": len(hidden),
            "flagged_count": sum(1 for item in products if item["flagged"]),
            "pattern_counts": {key: sum(1 for item in products if item["pattern"] == key)
                               for key in stock_insights.PATTERN_TEXT},
            "fdr_percent": int(stock_insights.FDR * 100), "min_tested_days": stock_insights.MIN_TESTED_DAYS,
            "products": products}


def stock_balance_branch(connection, year: int, month: int, branch_key: str) -> dict:
    """Daily balance of the materials used by the branch's sales and stock-only items in the month."""
    start, end = _month_range(year, month)
    repository = StockMovementRepository(connection)
    branch, name = _branch_shop(repository, branch_key)
    bill_days = repository.bill_dates(branch_key, start, end)
    last = max(bill_days) if bill_days else start - timedelta(days=1)
    calendar = [start + timedelta(days=i) for i in range((last - start).days + 1)]
    period_end = last + timedelta(days=1)

    sales = repository.daily_sales(start, period_end, branch_key) + repository.daily_stockonly(
        start, period_end, branch_key)
    book = RecipeBook(repository.branch_recipe_versions(end))
    set_codes = repository.set_codes()
    producers = {code for code, _ in book.producers}
    sub_ingredients = _ingredients().find_ingredients(producers) if producers else {}
    by_day = defaultdict(list)
    for row in sales:
        by_day[row["bill_date"]].append(row)
    usage_base: dict[str, dict[date, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    recipe_units: dict[str, set] = defaultdict(set)
    names: dict[str, str | None] = {}
    recipe_issues: dict[str, set] = defaultdict(set)
    for day, rows in by_day.items():
        materials, _ = compute(rows, book, set_codes, sub_ingredients)
        for item in materials:
            code = item["material_code"]
            usage_base[code][day] += item["quantity"]
            recipe_units[code].add(item["base_unit"])
            names[code] = names.get(code) or item["material_name"]
            if item["issues"]:
                recipe_issues[code].add(item["issues"])

    opening_rows = repository.branch_opening(branch, start)
    movements = repository.branch_daily_movements(branch, start, period_end)
    waste = repository.daily_waste_materials(branch_key, start, period_end)
    codes = sorted(usage_base)
    ingredients = _ingredients().find_ingredients(codes) if codes else {}
    sources = WasteRepository(connection).order_sources(codes)
    order_units = {code: row["material_unit"] for code, row in sources.items()}
    overrides = repository.display_units()
    known_opening, _ = repository.template_materials(_previous_month_start(start), start)

    issues: dict[str, list[str]] = defaultdict(list)

    def note(code: str, text: str) -> None:
        if text not in issues[code]:
            issues[code].append(text)

    def to_base(code: str, unit: str | None, quantity) -> Decimal | None:
        ingredient = ingredients.get(code)
        found = find_unit(ingredient, unit or "") if ingredient else None
        if found is None:
            note(code, f"แปลงหน่วย {unit or '-'} เป็นหน่วยฐานไม่ได้" if ingredient else "ไม่พบวัตถุดิบใน Ingredient")
            return None
        return Decimal(quantity) * found[2]

    for code in codes:
        for text in sorted(recipe_issues.get(code, ())):
            note(code, f"สูตร: {text}")
        master = ((ingredients.get(code) or {}).get("baseUnit") or "").strip()
        if code not in ingredients:
            note(code, "ไม่พบวัตถุดิบใน Ingredient")
        elif recipe_units[code] != {master}:
            note(code, f"หน่วยฐานในสูตร {', '.join(sorted(u or '-' for u in recipe_units[code]))} ไม่ตรงกับ {master}")
    opening: dict[str, Decimal] = defaultdict(Decimal)
    for row in opening_rows:
        if row["material_code"] in usage_base:
            quantity = to_base(row["material_code"], row["material_unit"], row["quantity"])
            if quantity is not None:
                opening[row["material_code"]] += quantity
    receipts: dict = defaultdict(lambda: defaultdict(Decimal))
    outflows: dict = defaultdict(lambda: defaultdict(Decimal))
    for row in movements:
        if row["material_code"] in usage_base:
            quantity = to_base(row["material_code"], row["material_unit"], row["quantity"])
            if quantity is not None:
                (receipts if row["kind"] == "in" else outflows)[row["material_code"]][row["day"]] += quantity
    for row in waste:
        if row["material_code"] in usage_base:
            quantity = to_base(row["material_code"], row["material_unit"], row["quantity"])
            if quantity is not None:
                outflows[row["material_code"]][row["day"]] += quantity

    tolerance, display = {}, {}
    for code in codes:
        override = overrides.get(code)
        unit = override["display_unit"] if override else order_units.get(code)
        factor = display_factor(ingredients.get(code), unit)
        display[code] = (unit if factor else None, factor)
        order_factor = display_factor(ingredients.get(code), order_units.get(code))
        used = sum(usage_base[code].values(), Decimal(0))
        tolerance[code] = order_factor if order_factor else used * Decimal("0.05")

    rows = stock_insights.daily_balance(calendar, opening, set(known_opening), receipts, outflows, usage_base,
                                        repository.received_codes(branch, start), tolerance, issues)
    for row in rows:
        code = row["material_code"]
        unit, factor = display[code]
        row.update(material_name=names.get(code) or (ingredients.get(code) or {}).get("name"),
                   base_unit=((ingredients.get(code) or {}).get("baseUnit") or "").strip() or None,
                   display_unit=unit, display_factor=factor,
                   order_from=(sources[code]["orderfrom"] or ORDER_FROM_UNRESOLVED) if code in sources
                   else ORDER_FROM_MISSING)
        for key in ("opening", "received", "out", "used", "closing", "minimum"):
            row[key] = _round(row[key])
        for day in row["daily"]:
            for key in ("received", "out", "used", "balance"):
                day[key] = _round(day[key])
    counts = {key: sum(1 for row in rows if row["cause"] == key) for key in stock_insights.CAUSE_TEXT}
    return {"year": year, "month": month, "branch_key": branch_key, "branch_name": name, "opening_date": start,
            "last_day": calendar[-1] if calendar else None, "cause_counts": counts, "rows": rows}


def _daily_usage(repository: StockMovementRepository, rows: list[dict], end: date, code: str) -> list[dict]:
    """Recipe usage of one material per bill date: day, base_unit, quantity, issues."""
    by_day = defaultdict(list)
    for row in rows:
        by_day[row["bill_date"]].append(row)
    if not by_day:
        return []
    book = RecipeBook(repository.branch_recipe_versions(end))
    set_codes = repository.set_codes()
    producers = {producer for producer, _ in book.producers}
    ingredients = _ingredients().find_ingredients(producers) if producers else {}
    result = []
    for day in sorted(by_day):
        materials, _ = compute(by_day[day], book, set_codes, ingredients)
        result += [{**item, "day": day} for item in materials if item["material_code"] == code and item["quantity"]]
    return result


LEDGER_KINDS = {"ใบรับสินค้าตรง": 0, "ใบรับสินค้าจากโอนถ่าย": 0, "ใบรับสินค้าจากสั่งซื้อ": 0, TRANSFER_OUT: 1,
                "Waste": 2, "ใช้จากการขาย": 3, "ใช้ stockonly": 4}


def material_ledger_branch(connection, year: int, month: int, branch_key: str, material_code: str) -> dict:
    """Movements of one material of a branch in the month, in the order they happened, with the running balance
    in the base unit: opening carry-forward, receipts (+), transfers sent and confirmed waste per document (−),
    and sales / stock-only recipe usage per day (−). The final balance is reconcile_branch's expected_closing."""
    start, end = _month_range(year, month)
    repository = StockMovementRepository(connection)
    branch, name = _branch_shop(repository, branch_key)
    ingredient = _ingredients().find_ingredients([material_code]).get(material_code)
    base_unit = ((ingredient or {}).get("baseUnit") or "").strip() or None
    documents = repository.material_documents(branch, material_code, start, end)
    waste = repository.material_waste(branch_key, material_code, start, end)
    sales = _daily_usage(repository, repository.daily_sales(start, end, branch_key), end, material_code)
    stockonly = _daily_usage(repository, repository.daily_stockonly(start, end, branch_key), end, material_code)
    material_name = next((row["material_name"] for row in (*documents, *waste, *sales, *stockonly)
                          if row["material_name"]), None) or (ingredient or {}).get("name")

    def to_base(unit: str | None, quantity) -> Decimal | None:
        found = find_unit(ingredient, unit or "") if ingredient else None
        return Decimal(quantity) * found[2] if found else None

    opening, closing, closing_ok, has_closing, lines = Decimal(0), Decimal(0), True, False, []
    for row in documents:
        quantity = to_base(row["material_unit"], row["quantity"])
        if row["document_type"] == CARRY_FORWARD:
            if row["document_date"] == end:
                has_closing = True
                closing_ok = closing_ok and quantity is not None
                closing += quantity or Decimal(0)
            else:
                opening += quantity or Decimal(0)
                lines.append({"kind": "opening", "day": row["document_date"], "document_no": row["document_no"],
                              "document_ref": None, "document_type": CARRY_FORWARD, "from_branch": None,
                              "branch": branch, "to_branch": None, "unit": row["material_unit"],
                              "unit_quantity": row["quantity"], "quantity": quantity})
            continue
        out = row["document_type"] == TRANSFER_OUT
        lines.append({"kind": "out" if out else "in", "day": row["document_date"], "document_no": row["document_no"],
                      "document_ref": row["document_ref"], "document_type": row["document_type"],
                      "from_branch": None if out else row["from_branch"], "branch": branch,
                      "to_branch": row["branch"] if out else None, "unit": row["material_unit"],
                      "unit_quantity": row["quantity"] if not out else -row["quantity"],
                      "quantity": None if quantity is None else (-quantity if out else quantity)})
    for row in waste:
        quantity = to_base(row["material_unit"], row["quantity"])
        lines.append({"kind": "out", "day": row["document_date"], "document_no": row["document_no"],
                      "document_ref": None, "document_type": "Waste", "from_branch": None, "branch": branch,
                      "to_branch": None, "unit": row["material_unit"], "unit_quantity": -row["quantity"],
                      "quantity": None if quantity is None else -quantity})
    for label, items in (("ใช้จากการขาย", sales), ("ใช้ stockonly", stockonly)):
        for item in items:
            matches = (item["base_unit"] or "").strip() == base_unit
            mismatch = None if matches else f"หน่วยฐานในสูตร {item['base_unit'] or '-'} ไม่ตรงกับ {base_unit or '-'}"
            lines.append({"kind": "out", "day": item["day"], "document_no": None, "document_ref": None,
                          "document_type": label, "from_branch": None, "branch": branch, "to_branch": None,
                          "unit": item["base_unit"], "unit_quantity": -item["quantity"],
                          "quantity": -item["quantity"] if matches else None,
                          "issue": ", ".join(text for text in (item["issues"], mismatch) if text) or None})
    closing_source = "actual" if has_closing else None
    if not has_closing:
        mockup = repository.mockup_closing(branch_key, end - timedelta(days=1))
        if mockup is not None:
            has_closing, closing_source = True, "mockup"
            for row in mockup:
                if row["material_code"] == material_code:
                    quantity = to_base(row["material_unit"], row["quantity"])
                    closing_ok = closing_ok and quantity is not None
                    closing += quantity or Decimal(0)
    lines.sort(key=lambda line: (line["kind"] != "opening", line["day"], LEDGER_KINDS.get(line["document_type"], 9),
                                 line["document_no"] or ""))
    balance, unconverted = Decimal(0), 0
    for line in lines:
        if line["quantity"] is None:
            unconverted += 1
            if not line.get("issue"):
                line["issue"] = (f"แปลงหน่วย {line['unit'] or '-'} เป็นหน่วยฐานไม่ได้" if ingredient
                                 else "ไม่พบวัตถุดิบใน Ingredient")
        else:
            balance += line["quantity"]
        line.setdefault("issue", None)
        line["balance"] = _round(balance)
        line["quantity"] = _round(line["quantity"])
    sources = WasteRepository(connection).order_sources([material_code])
    override = repository.display_units().get(material_code)
    unit = override["display_unit"] if override else (sources.get(material_code) or {}).get("material_unit")
    factor = display_factor(ingredient, unit)
    return {"year": year, "month": month, "branch_key": branch_key, "branch_name": name, "branch": branch,
            "material_code": material_code, "material_name": material_name, "base_unit": base_unit,
            "display_unit": unit if factor else None, "display_factor": factor,
            "opening_date": start, "closing_date": end, "opening": _round(opening),
            "expected_closing": _round(balance), "has_closing": has_closing, "closing_source": closing_source,
            "actual_closing": _round(closing) if has_closing and closing_ok else None,
            "unconverted_count": unconverted, "lines": lines}


def reconcile_branch(connection, year: int, month: int, branch_key: str) -> dict:
    """Monthly reconciliation of one branch (see app/services/stock_reconcile.py), base and display units."""
    start, end = _month_range(year, month)
    repository = StockMovementRepository(connection)
    shop = repository.shop(branch_key) if branch_key != CK_CODE else None
    if shop is None or (shop["branch"] or "").strip() in ("", CENTRAL_KITCHEN):
        raise BranchNotFound(branch_key)
    branch = shop["branch"].strip()
    scope, template_dates = repository.template_materials(_previous_month_start(start), end)
    documents = repository.branch_documents(branch, start, end)
    transfers = repository.branch_transfers_out(branch, start, end)
    waste = repository.waste_materials(start, end, branch_key)
    sales, sales_products, _ = _compute_usage(repository, "daily_sales", start, end, branch_key)
    stockonly, stockonly_products, _ = _compute_usage(repository, "daily_stockonly", start, end, branch_key)
    codes = sorted(set(scope) | {row["material_code"] for rows in (documents, transfers, waste, sales, stockonly)
                                 for row in rows})
    ingredients = _ingredients().find_ingredients(codes) if codes else {}
    overrides = repository.display_units()
    sources = WasteRepository(connection).order_sources(codes)
    order_units = {code: row["material_unit"] for code, row in sources.items()}

    work = Reconciliation(ingredients)
    has_closing = False
    for row in documents:
        if row["document_type"] == CARRY_FORWARD:
            component = "actual_closing" if row["is_closing"] else "opening"
            has_closing = has_closing or bool(row["is_closing"])
        else:
            component = RECEIPTS[row["document_type"]]
        work.add(component, row["material_code"], row["material_name"], row["material_unit"], row["quantity"])
    closing_source = "actual" if has_closing else None
    if not has_closing:
        mockup = repository.mockup_closing(branch_key, end - timedelta(days=1))
        if mockup is not None:
            has_closing, closing_source = True, "mockup"
            for row in mockup:
                work.add("actual_closing", row["material_code"], row["material_name"], row["material_unit"],
                         row["quantity"])
    for row in transfers:
        work.add("transfer_out", row["material_code"], row["material_name"], row["material_unit"], row["quantity"])
    for row in waste:
        work.add("waste", row["material_code"], row["material_name"], row["material_unit"], row["quantity"])
    for component, items in (("sales_usage", sales), ("stockonly_usage", stockonly)):
        for item in items:
            work.add_base(component, item["material_code"], item["material_name"], item["base_unit"],
                          item["quantity"], item["issues"])
    rows, outside = work.rows(scope, has_closing)
    for row in rows:
        code = row["material_code"]
        override = overrides.get(code)
        unit = override["display_unit"] if override else order_units.get(code)
        factor = display_factor(ingredients.get(code), unit)
        row.update(display_unit=unit if factor else None, display_source="SETTING" if override else "ORDER_FROM",
                   display_factor=factor,
                   display={key: _round(row[key] / factor) for key in QUANTITIES} if factor else None,
                   order_from=(sources[code]["orderfrom"] or ORDER_FROM_UNRESOLVED) if code in sources
                   else ORDER_FROM_MISSING)
        for key in QUANTITIES:
            row[key] = _round(row[key])
        row["difference_percent"] = _round(row["difference_percent"])
    missing = lambda products: [p for p in products if p["status"] in ("NO_RECIPE", "PARTIAL")]  # noqa: E731
    counts = {status: sum(1 for row in rows if row["status"] == status) for status in STATUS_TEXT}
    return {"year": year, "month": month, "branch_key": branch_key, "branch_name": shop["branch_thai"] or branch,
            "opening_date": start, "closing_date": end, "has_closing": has_closing, "closing_source": closing_source,
            "template_dates": template_dates, "tolerance_percent": TOLERANCE_PERCENT,
            "status_counts": counts, "rows": rows, "outside_template": outside,
            "products_without_recipe": {"sales": missing(sales_products), "stockonly": missing(stockonly_products)}}


@router.get("/reconcile")
def reconcile(response: Response, year: Year, month: Month, branch_key: BranchKey = None):
    """Flat reconciliation rows per branch and material (all branches when branch_key is omitted)."""
    with open_connection() as connection:
        repository = StockMovementRepository(connection)
        keys = [branch_key] if branch_key else [str(shop["branch_key"]) for shop in repository.sales_shops()]
        try:
            reports = [reconcile_branch(connection, year, month, key) for key in keys]
        except BranchNotFound as exc:
            raise HTTPException(404, f"ไม่พบสาขา {exc}") from exc
    response.headers["Cache-Control"] = "no-store"
    result = []
    for report in reports:
        head = {"year": year, "month": month, "branch_key": report["branch_key"],
                "branch_name": report["branch_name"], "has_closing": report["has_closing"],
                "closing_source": report["closing_source"]}
        for row in report["rows"]:
            display = row.pop("display") or {}
            result.append({**head, **row, "issues": ", ".join(row["issues"]) or None,
                           **{f"display_{key}": display.get(key) for key in QUANTITIES}})
    return _json(result)
