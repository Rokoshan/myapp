"""Branch P&L report for the web (permission pnl.view; admins have every permission), in the shape of the HaveAZeed dashboard data.

GET /api/v1/pnl-report?year=2026                     {year, year_be, branches: {key: {branchkey, name_en, name_th,
                                                     months: {Jan: {revenue, cogs, ..., exp_*, hq_*}}}},
                                                     warnings, excluded, unmapped}
GET /api/v1/pnl-report/lines?year=&month=&branch_key= source lines of one branch and month with their account
                                                     (or the reason they are left out); branch_key 1 = HQ lines;
                                                     includes stock_only items at recipe cost and confirmed Waste
GET /api/v1/pnl-report/mapping                       the mapping rules

Stock Only items are valued at today's branch recipe cost (quantity x unit cost); food_cost_recipe uses the
recipe food cost % of menus sold (prices without VAT) as the food cost report. See app/services/pnl_report.py
for the mapping and formulas.

A computed year is stored in pnl_report_cache (and kept in memory) for PNL_REPORT_CACHE_SECONDS (default 6 hours;
generated_at in the result); ?refresh=true recomputes it. Successful writes to the portal APIs (Records, recipes,
food cost, ...) clear the cache (app/api.py) and the import jobs recompute the years they import
(refresh_report_cache), so the first viewer after an import does not wait for the computation.
"""

import json
import logging
import os
import threading
import time
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.encoders import jsonable_encoder

from app.food_cost_api import _average_food_cost_ex_vat, _branch_menus, _month_range
from app.portal_auth import PNL_VIEW, require_permission
from app.repositories.food_cost_repository import FoodCostRepository
from app.repositories.pnl_report_repository import PnlReportRepository
from app.repositories.recipe_repository import open_connection
from app.services.pnl_report import (
    BONUS_MONTH, DEDUCTION_ACCOUNTS, MONTHS, build_report, classify, mapping_rules, pending_review, stock_category,
    stock_only_kind,
)
from app.services.recipe_costing import to_decimal
from app.services.recipe_service import thai_today
from app.services.set_menu_cost import link_components

router = APIRouter(prefix="/api/v1/pnl-report", tags=["pnl-report"])
logger = logging.getLogger(__name__)
Year = Annotated[int, Query(ge=2000, le=9999)]
Month = Annotated[int, Query(ge=1, le=12)]
UNCOSTED = "รายการ Stock Only ที่ยังไม่มีต้นทุนตามสูตร ไม่ได้หักออกจากต้นทุนขาย (ดูรายการได้จากการคลิกตัวเลข)"
NO_RECIPE = "ยังคำนวณ Food Cost ตามสูตรไม่ได้ (ไม่มีต้นทุนสูตรอาหารของเมนูที่ขาย)"
REPORT_CACHE_SECONDS = int(os.getenv("PNL_REPORT_CACHE_SECONDS", "21600"))
# year -> (generated_at of the stored report in pnl_report_cache, result)
_cache: dict[int, tuple[datetime, dict]] = {}
_cache_lock = threading.Lock()


def clear_report_cache() -> None:
    """Forget computed reports (memory and pnl_report_cache) after data the report uses changed."""
    with _cache_lock:
        _cache.clear()
    try:
        _clear_stored()
    except Exception:
        logger.exception("P&L report cache clear failed")


def refresh_report_cache(years) -> None:
    """Recompute and store the reports of the years (import jobs); failures are logged, not raised."""
    for year in sorted(set(years)):
        try:
            started = time.monotonic()
            refresh_report(year)
            logger.info("P&L report cache refreshed year=%s elapsed_seconds=%.2f", year, time.monotonic() - started)
        except Exception:
            logger.exception("P&L report cache refresh failed year=%s", year)


def refresh_report(year: int) -> dict:
    generated_at = datetime.now(timezone.utc)
    result = jsonable_encoder({**_compute_report(year),
                               "generated_at": generated_at.astimezone().isoformat(timespec="seconds")})
    try:
        _store(year, json.dumps(result, ensure_ascii=False), generated_at)
    except Exception:
        logger.exception("P&L report cache store failed year=%s", year)
    with _cache_lock:
        _cache[year] = (generated_at, result)
    return result


def _cached_report(year: int) -> dict | None:
    """The stored report of the year while younger than REPORT_CACHE_SECONDS (memory copy when current)."""
    with _cache_lock:
        cached = _cache.get(year)
    try:
        with open_connection() as connection:
            repository = PnlReportRepository(connection)
            stamp = repository.report_cache_stamp(year)
            if stamp is None or stamp["age_seconds"] is None or stamp["age_seconds"] >= REPORT_CACHE_SECONDS:
                return None
            if cached and cached[0] == stamp["generated_at"]:
                return cached[1]
            payload = repository.report_cache_payload(year)
        if payload is None:
            return None
        result = json.loads(payload)
    except Exception:
        logger.exception("P&L report cache read failed year=%s", year)
        return None
    with _cache_lock:
        _cache[year] = (stamp["generated_at"], result)
    return result


def _store(year: int, payload: str, generated_at: datetime) -> None:
    with open_connection() as connection:
        PnlReportRepository(connection).save_report_cache(year, payload, generated_at)


def _clear_stored() -> None:
    with open_connection() as connection:
        PnlReportRepository(connection).clear_report_cache()


def _viewer(request: Request) -> dict:
    return require_permission(request, PNL_VIEW)


class _RecipeCosting:
    """Today's branch recipe costs (as the food cost report) applied to a month's product snapshot."""

    def __init__(self, repo: FoodCostRepository):
        self.repo = repo
        self.recipes = repo.recipe_costs("BRANCH", thai_today())
        self.set_menus = repo.list_sets(active_only=True)
        self.excluded = {item["product_code"] for item in repo.list_exclusions()}
        self.not_sets = {item["product_code"] for item in repo.list_not_sets()}
        self.snapshots = repo.snapshot_months()
        self._products: dict = {}

    def products(self, year: int, month: int) -> list[dict]:
        snapshot = next((m for m in self.snapshots if (m["year"], m["month"]) <= (year, month)), None)
        if snapshot is None:
            return []
        key = (snapshot["year"], snapshot["month"])
        if key not in self._products:
            self._products[key] = self.repo.snapshot_products(*key)
        return self._products[key]

    def menus(self, year: int, month: int, sales: dict, component_rows: list[dict], shop: str,
              excluded: bool = True) -> dict:
        return _branch_menus(self.products(year, month), self.recipes, sales, self.set_menus,
                             link_components(component_rows), shop, self.excluded if excluded else None,
                             self.not_sets)


def _recipe_food_cost(costing: _RecipeCosting, year: int, months: list[int]) -> list[dict]:
    """Recipe food cost % (menu prices without VAT) of each branch for the given months."""
    rows = []
    for month in months:
        start, end = _month_range(year, month)
        sales, components = defaultdict(dict), defaultdict(list)
        for row in costing.repo.monthly_sales_by_branch(start, end):
            sales[str(row["branch_key"])][row["product_code"]] = row
        for row in costing.repo.set_component_rows(start, end):
            components[str(row["branch_key"])].append(row)
        for shop, shop_sales in sales.items():
            summary = _average_food_cost_ex_vat(
                costing.menus(year, month, shop_sales, components.get(shop, []), shop)["with_recipe"])
            rows.append({"branchkey": shop, "month": month, "percent": summary["average_food_cost_percent"]})
    return rows


def _stock_only_items(costing: _RecipeCosting, year: int, stock_only: list[dict]) -> list[dict]:
    """stock_only rows with kind (tae/waste), category and cost = quantity x recipe unit cost (None when the
    product has no recipe cost)."""
    by_shop = defaultdict(dict)
    for row in stock_only:
        code = (row["product_code"] or "").strip()
        if code:
            item = by_shop[(str(row["branchkey"]), row["month"])].setdefault(
                code, {"product_code": code, "product_name": row["product_name"], "quantity": Decimal(0),
                       "amount": Decimal(0)})
            item["quantity"] += to_decimal(row["quantity"] or 0)
    unit_costs = {}
    for (shop, month), sales in by_shop.items():
        for item in costing.menus(year, month, sales, [], shop, excluded=False)["with_recipe"]:
            if item.get("unit_cost") is not None:
                unit_costs[(shop, month, item["product_code"])] = to_decimal(item["unit_cost"])
    items = []
    for row in stock_only:
        code, shop = (row["product_code"] or "").strip(), str(row["branchkey"])
        unit_cost = unit_costs.get((shop, row["month"], code))
        quantity = to_decimal(row["quantity"] or 0)
        items.append({**row, "branchkey": shop, "product_code": code, "quantity": quantity,
                      "kind": stock_only_kind(row["payment_type"]), "category": stock_category(code),
                      "cost": None if unit_cost is None else unit_cost * quantity})
    return items


def _stock_only_deductions(items: list[dict]) -> tuple[list[dict], list[str]]:
    """Costed stock_only items summed per branch, month, kind and category, and the number of uncosted items
    per month and branch (details: /lines)."""
    amounts = defaultdict(Decimal)
    uncosted = defaultdict(int)
    for item in items:
        if item["cost"] is not None:
            amounts[(item["branchkey"], item["month"], item["kind"], item["category"])] += item["cost"]
        elif item["quantity"]:
            uncosted[(item["month"], item["branchkey"])] += 1
    deductions = [{"branchkey": shop, "month": month, "kind": kind, "category": category, "amount": amount,
                   "source": "stock_only"} for (shop, month, kind, category), amount in amounts.items()]
    return deductions, [f"{MONTHS[month - 1]} สาขา {shop} {count} รายการ"
                        for (month, shop), count in sorted(uncosted.items())]


@router.get("")
def report(response: Response, _: Annotated[dict, Depends(_viewer)], year: Year, refresh: bool = False):
    response.headers["Cache-Control"] = "no-store"
    if not refresh:
        cached = _cached_report(year)
        if cached is not None:
            return cached
    return refresh_report(year)


def _compute_report(year: int) -> dict:
    with open_connection() as connection:
        repository = PnlReportRepository(connection)
        stock, stock_dates = repository.stock(year)
        sales = repository.sales(year)
        stock_only = repository.stock_only(year)
        sales_months = sorted({row["month"] for row in sales if row["category"] != "service" and row["amount"]})
        deductions, notes, recipe = [], {}, []
        if sales_months or stock_only:
            costing = _RecipeCosting(FoodCostRepository(connection))
            # Without any recipe cost every menu is uncosted; skip the per-month set component queries.
            recipe = _recipe_food_cost(costing, year, sales_months) if costing.recipes else []
            missing = [MONTHS[m - 1] for m in sales_months
                       if not any(r["month"] == m and r["percent"] is not None for r in recipe)]
            if missing:
                notes[NO_RECIPE] = missing
            deductions, uncosted = _stock_only_deductions(_stock_only_items(costing, year, stock_only))
            if uncosted:
                notes[UNCOSTED] = uncosted
        deductions += [{**row, "kind": "waste", "source": "waste"} for row in repository.waste(year)]
        return build_report(year, repository.branches(), repository.lines(year), sales, stock, stock_dates,
                            repository.sales_last_day(year), deductions, recipe,
                            {row["month"] for row in stock_only}, notes)


@router.get("/lines")
def lines(response: Response, _: Annotated[dict, Depends(_viewer)], year: Year, month: Month,
          branch_key: Annotated[str, Query(min_length=1, max_length=2)]):
    response.headers["Cache-Control"] = "no-store"
    with open_connection() as connection:
        repository = PnlReportRepository(connection)
        rows = repository.lines(year)
        stock_only = [row for row in repository.stock_only(year) if row["month"] == month]
        has_stock_only = bool(stock_only)
        stock_only = [row for row in stock_only if str(row["branchkey"]) == branch_key]
        items = _stock_only_items(_RecipeCosting(FoodCostRepository(connection)), year, stock_only) \
            if stock_only else []
        waste = repository.waste_lines(year, month, branch_key)
    result = [{"source": "stock_only", "line_type": item["kind"], "cost_group": item["payment_type"],
               "item": f"{item['product_code']} {item['product_name']} x{item['quantity']:g}",
               "amount": float(round(item["cost"] or 0, 2)),
               "account": DEDUCTION_ACCOUNTS[item["kind"]],
               "excluded_reason": None if item["cost"] is not None else "ยังไม่มีต้นทุนตามสูตร (ยังไม่ได้หัก)",
               "mapped": True, "pending_review": None} for item in items]
    result += [{"source": "waste", "line_type": "waste", "cost_group": row["document_no"],
                "item": f"{row['material_code']} {row['material_name']} x{row['quantity']:g} {row['material_unit'] or ''}",
                "amount": float(Decimal(row["amount"] or 0)), "account": "exp_waste", "excluded_reason": None,
                "mapped": True, "pending_review": None} for row in waste]
    has_petty_cash = any(row["source"] == "petty_cash" and row["month"] == month and row["branchkey"] == branch_key
                         for row in rows)
    for row in rows:
        row_month = row["month"] if row["month"] is not None or row["line_type"] != "bonus" else BONUS_MONTH
        if row_month != month or row["branchkey"] != branch_key:
            continue
        account, reason, mapped = classify(row["source"], row["branchkey"], row["line_type"], row["cost_group"],
                                           row["item"], has_stock_only, has_petty_cash)
        result.append({"source": row["source"], "line_type": row["line_type"], "cost_group": row["cost_group"],
                       "item": row["item"], "amount": float(Decimal(row["amount"] or 0)), "account": account,
                       "excluded_reason": reason, "mapped": mapped,
                       "pending_review": pending_review(row["source"], row["cost_group"], row["item"])})
    return sorted(result, key=lambda r: (r["account"] or "~", r["source"], r["cost_group"] or "", -r["amount"]))


@router.get("/mapping")
def mapping(_: Annotated[dict, Depends(_viewer)]):
    return mapping_rules()
