"""Food Cost page API (portal permission food_cost.view plus the matching data scope).

GET /api/v1/food-cost/central-kitchen: active central kitchen recipes with the version effective today,
    the latest stored costing (cost per batch and per output unit) and the cost converted to every unit the
    output material is recorded in on document_transactions.
GET /api/v1/food-cost/branch?year=&month=&shop=: menus of the month's product snapshot grouped by
    group_name -> department_name; menus whose product_code equals a branch recipe_code show the current
    costing, the eat-in price, food cost % and the cost of the quantity sold (all branches, or one selling
    branch via shop = shopinfo.branchkey). Groups, departments and the whole list carry a sales-weighted
    average food cost %. Branch recipes outside the catalog whose code starts with BH (central kitchen
    materials) are returned as material_recipes with costs per document_transactions unit. Menus sold that
    month without a recipe are listed separately; BH codes outside the catalog go to branch_materials.
    Set components (bill lines whose name ends with **) are not counted as menu sales; active set menus
    (see app/set_menu_api.py) appear as menus costed from the components on the month's bills (actual) or,
    if that is unavailable, from their definition (standard). A set's food cost % uses its average selling
    price (effective_price = eat-in price + what customers paid for ** components per set sold); sets and
    unconfigured set-like menus list components_sold (quantity of each ** component on the month's bills).
GET /api/v1/food-cost/branch-compare?year=&month=: every selling branch side by side (full name, short name,
    sold cost, sales and average food cost % overall and per group/department) plus the all-branch total.
GET /api/v1/food-cost/withdrawals?year=&month=&scope=&shop=: monthly receipts/transfers by orderfrom and
    MongoDB CostType, compared with net sales for Central Kitchen/all branches or the selected branch.
Decimals are exact JSON strings.
"""

from collections import defaultdict
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Path, Query, Request, Response
from pydantic import BaseModel, Field, StringConstraints

from app.portal_auth import SCOPE_BRANCH, SCOPE_CK, require_permission
from app.repositories.food_cost_repository import FoodCostRepository
from app.repositories.ingredient_repository import IngredientRepository
from app.repositories.order_template_repository import OrderTemplateRepository
from app.repositories.recipe_repository import open_connection
from app.services.recipe_costing import find_unit, quantize, to_decimal
from app.services.recipe_service import thai_today
from app.services.set_menu_cost import (
    actual_cost, component_prices, link_components, recipe_cost_map, standard_cost,
)

router = APIRouter(prefix="/api/v1/food-cost", tags=["food-cost"])
NOT_IN_CATALOG = "ไม่อยู่ในรายการสินค้า"
MATERIAL_PREFIX = "BH"
_mongo_client = None


def _authorize(request: Request, scope: str) -> None:
    user = require_permission(request, "food_cost.view")
    if scope not in user["permissions"]:
        raise HTTPException(403, "ไม่มีสิทธิ์เข้าถึงข้อมูลของ" + ("ครัวกลาง" if scope == SCOPE_CK else "สาขา"))


ProductCode = Annotated[str, Path(min_length=1, max_length=100)]
Text = Annotated[str, StringConstraints(strip_whitespace=True)]


class ExclusionIn(BaseModel):
    product_code: Annotated[Text, StringConstraints(min_length=1, max_length=100)]
    product_name: Annotated[Text, StringConstraints(max_length=255)] | None = None
    note: Annotated[Text, StringConstraints(max_length=500)] | None = None


class ExclusionsIn(BaseModel):
    items: list[ExclusionIn] = Field(min_length=1, max_length=200)


def _authorize_exclusions(request: Request) -> dict:
    return require_permission(request, admin=True)


def _product_code(value: str) -> str:
    code = value.strip()
    if not code:
        raise HTTPException(422, "ต้องระบุรหัสสินค้า")
    return code


@router.get("/exclusions")
def list_exclusions(request: Request, response: Response):
    _authorize_exclusions(request)
    with open_connection() as connection:
        items = FoodCostRepository(connection).list_exclusions()
    response.headers["Cache-Control"] = "no-store"
    return _json({"items": items})


@router.get("/exclusions/lookup")
def lookup_product(request: Request, code: Annotated[str, Query(min_length=1, max_length=100)]):
    """Product name of a POS code: latest POS bill name, else the latest product snapshot."""
    _authorize_exclusions(request)
    code = _product_code(code)
    with open_connection() as connection:
        repo = FoodCostRepository(connection)
        name = repo.sold_product_name(code)
        if name is None:
            months = repo.snapshot_months()
            products = repo.snapshot_products(months[0]["year"], months[0]["month"]) if months else []
            product = next((p for p in products if str(p.get("product_code") or "").strip() == code), None)
            name = product.get("product_name") if product else None
    return {"product_code": code, "product_name": name}


@router.post("/exclusions")
def save_exclusions(request: Request, data: ExclusionsIn):
    """Add or update several exclusions in one transaction."""
    user = _authorize_exclusions(request)
    items = {}
    for item in data.items:
        if item.product_code in items:
            raise HTTPException(422, f"รหัสสินค้าซ้ำ: {item.product_code}")
        items[item.product_code] = {"product_code": item.product_code, "product_name": item.product_name or None,
                                    "note": item.note or None}
    with open_connection() as connection:
        FoodCostRepository(connection).save_exclusions(list(items.values()), user["username"])
    return {"saved": len(items)}


@router.delete("/exclusions/{product_code}", status_code=204)
def delete_exclusion(request: Request, product_code: ProductCode):
    _authorize_exclusions(request)
    with open_connection() as connection:
        if not FoodCostRepository(connection).delete_exclusion(_product_code(product_code)):
            raise HTTPException(404, "ไม่พบรายการยกเว้น")
    return Response(status_code=204)


def _ingredients() -> IngredientRepository:
    global _mongo_client
    if _mongo_client is None:
        from app.db import MongoClient

        _mongo_client = MongoClient(keep_open=True)
    return IngredientRepository(_mongo_client)


def _decimal(value) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return to_decimal(value)
    except (InvalidOperation, ValueError, TypeError):
        return None


def _json(value):
    if isinstance(value, Decimal):
        text = format(value.normalize(), "f")
        return "0" if text in ("-0", "") else text
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: _json(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json(item) for item in value]
    return value


def food_cost_percent(unit_cost: Decimal | None, price: Decimal | None) -> Decimal | None:
    if unit_cost is None or not price:
        return None
    return (unit_cost / price * 100).quantize(Decimal("0.01"), ROUND_HALF_UP)


def average_food_cost(items: list[dict]) -> dict:
    """Sales-weighted food cost % = sum(unit_cost x sold) / sum(price x sold) over menus with
    a cost, a price and sales in the month, where price is a set's average selling price (effective_price,
    including paid components) or the eat-in price; sold_cost / sold_amount total every menu with a cost and sales."""
    cost = price = sold_cost = sold_amount = Decimal(0)
    counted = 0
    for item in items:
        unit_cost = item.get("unit_cost")
        unit_price = item.get("effective_price") or item.get("price_eat_in")
        sold = _decimal(item.get("sold_quantity"))
        if unit_cost is None or not sold or sold <= 0:
            continue
        sold_cost += to_decimal(unit_cost) * sold
        sold_amount += _decimal(item.get("sold_amount")) or 0
        if not unit_price:
            continue
        cost += to_decimal(unit_cost) * sold
        price += unit_price * sold
        counted += 1
    return {"average_food_cost_percent": food_cost_percent(cost, price) if counted else None,
            "average_item_count": counted, "sold_cost": quantize(sold_cost), "sold_amount": sold_amount}


def _recipe_row(row: dict) -> dict:
    return {key: row[key] for key in (
        "recipe_id", "recipe_code", "recipe_name", "branch_key", "output_material_code", "version_id",
        "version_no", "effective_from", "draft_version_id", "updated_at", "cost_date", "total_cost",
        "unit_cost", "output_quantity", "output_unit_code")}


def _with_document_units(repo: FoodCostRepository, rows: list[dict]) -> list[dict]:
    """Recipe cost rows plus the cost converted to every unit the output material has on document_transactions."""
    units = repo.document_units(sorted({row["output_material_code"] for row in rows if row["output_material_code"]}))
    by_material = defaultdict(list)
    for unit in units:
        by_material[unit["material_code"]].append(unit)
    ingredients = _ingredients().find_ingredients(list(by_material)) if by_material else {}
    items = []
    for row in rows:
        item = _recipe_row(row)
        material = row["output_material_code"]
        ingredient = ingredients.get(material)
        output_unit = find_unit(ingredient, row["output_unit_code"]) if ingredient and row["unit_cost"] is not None \
            else None
        item["document_units"] = []
        for unit in by_material.get(material, []):
            doc_unit = find_unit(ingredient, unit["material_unit"]) if ingredient else None
            cost = None
            if output_unit and doc_unit and output_unit[2]:
                cost = quantize(to_decimal(row["unit_cost"]) / output_unit[2] * doc_unit[2])
            item["document_units"].append({
                "unit": unit["material_unit"], "unit_code": doc_unit[0] if doc_unit else None,
                "unit_cost": cost, "rows": unit["rows_count"], "last_date": unit["last_date"]})
        items.append(item)
    return items


@router.get("/central-kitchen")
def central_kitchen(request: Request, response: Response):
    _authorize(request, SCOPE_CK)
    today = thai_today()
    with open_connection() as connection:
        repo = FoodCostRepository(connection)
        items = _with_document_units(repo, repo.recipe_costs("CENTRAL_KITCHEN", today))
    response.headers["Cache-Control"] = "no-store"
    return _json({"cost_date": today, "items": items})


def _month_range(year: int, month: int) -> tuple[date, date]:
    start = date(year, month, 1)
    return start, date(year + (month == 12), month % 12 + 1, 1)


def _withdrawal_groups(rows: list[dict], total: Decimal) -> list[dict]:
    sources = {}
    for row in rows:
        source = row.get("orderfrom")
        source_group = sources.setdefault(source, {"orderfrom": source, "withdrawal_amount": Decimal(0),
                                                   "line_count": 0, "items": {}})
        cost_type = row.get("cost_type")
        type_group = source_group["items"].setdefault(
            cost_type, {"cost_type": cost_type, "withdrawal_amount": Decimal(0), "line_count": 0, "items": {}})
        amount = _decimal(row.get("withdrawal_amount")) or Decimal(0)
        line_count = int(row.get("line_count") or 0)
        quantity = _decimal(row.get("quantity")) or Decimal(0)
        key = (row["material_code"], row.get("material_unit"))
        item = type_group["items"].setdefault(key, {
            "material_code": row["material_code"], "material_name": row.get("material_name"),
            "material_unit": row.get("material_unit"), "quantity": Decimal(0),
            "withdrawal_amount": Decimal(0), "line_count": 0, "details": [],
        })
        item["quantity"] += quantity
        item["withdrawal_amount"] += amount
        item["line_count"] += line_count
        item["details"].append({"date": row.get("document_date"), "branch": row.get("branch"),
                                "destination": row.get("destination"), "quantity": quantity})
        source_group["withdrawal_amount"] += amount
        source_group["line_count"] += line_count
        type_group["withdrawal_amount"] += amount
        type_group["line_count"] += line_count

    def source_key(item):
        return (item is None, item or "")

    result = []
    for source, source_group in sorted(sources.items(), key=lambda pair: source_key(pair[0])):
        types = []
        source_amount = source_group["withdrawal_amount"]
        for cost_type, type_group in sorted(source_group["items"].items(),
                                             key=lambda pair: (pair[0] is None, pair[0] or "")):
            items = sorted(type_group["items"].values(),
                           key=lambda item: (item["material_code"], item["material_unit"] or ""))
            amount = type_group["withdrawal_amount"]
            types.append({**type_group, "items": items, "share_of_total": food_cost_percent(amount, total),
                          "share_of_source": food_cost_percent(amount, source_amount)})
        result.append({"orderfrom": source, "withdrawal_amount": source_amount,
                       "share_of_total": food_cost_percent(source_amount, total),
                       "line_count": source_group["line_count"], "cost_types": types})
    return result


def _withdrawal_summary(rows: list[dict], sales_net: Decimal, *, breakdown: bool = True) -> dict:
    amount = sum((_decimal(row.get("withdrawal_amount")) or Decimal(0) for row in rows), Decimal(0))
    line_count = sum(int(row.get("line_count") or 0) for row in rows)
    percent = (amount / sales_net * 100).quantize(Decimal("0.01"), ROUND_HALF_UP) if sales_net else None
    summary = {"withdrawal_amount": amount, "sales_net": sales_net, "withdrawal_percent": percent,
               "line_count": line_count, "item_count": len({(row["material_code"], row.get("material_unit"))
                                                           for row in rows})}
    if breakdown:
        groups = _withdrawal_groups(rows, amount)
        by_type = defaultdict(Decimal)
        for group in groups:
            for entry in group["cost_types"]:
                by_type[entry["cost_type"]] += entry["withdrawal_amount"]
        summary.update(groups=groups, cost_type_totals=[
            {"cost_type": cost_type, "withdrawal_amount": value, "share_of_total": food_cost_percent(value, amount)}
            for cost_type, value in sorted(by_type.items(), key=lambda pair: (pair[0] is None, pair[0] or ""))])
    return summary


def _branch_identity(branch: str | None, shops: list[dict]) -> dict:
    key = (branch or "").strip().casefold()
    for shop in shops:
        aliases = (shop.get("branch_key"), shop.get("short_name"), shop.get("branch"), shop.get("branch_thai"))
        if any(isinstance(alias, str) and alias.strip().casefold() == key for alias in aliases):
            return {"branch_key": shop["branch_key"], "branch_name": shop.get("branch_thai") or shop.get("branch"),
                    "short_name": shop.get("short_name")}
    label = (branch or "").strip() or "ไม่ระบุสาขา"
    return {"branch_key": f"unmapped:{label}", "branch_name": label, "short_name": label}


@router.get("/withdrawals")
def monthly_withdrawals(
    request: Request,
    response: Response,
    scope: Literal["CENTRAL_KITCHEN", "BRANCH"],
    year: Annotated[int | None, Query(ge=2000, le=2100)] = None,
    month: Annotated[int | None, Query(ge=1, le=12)] = None,
    shop: Annotated[str | None, Query(description="shopinfo.branchkey; branch data only")] = None,
):
    """Monthly document withdrawal value by order source and MongoDB CostType, compared with net sales."""
    permission_scope = SCOPE_CK if scope == "CENTRAL_KITCHEN" else SCOPE_BRANCH
    _authorize(request, permission_scope)
    if (year is None) != (month is None):
        raise HTTPException(422, "ต้องระบุ year และ month พร้อมกัน")
    if year is None:
        today = thai_today()
        year, month = today.year, today.month
    start, end = _month_range(year, month)
    shop = (shop or "").strip() or None
    if scope == "CENTRAL_KITCHEN" and shop:
        raise HTTPException(422, "shop ใช้ได้เฉพาะ scope Branch")

    with open_connection() as connection:
        OrderTemplateRepository(connection).ensure_tables()
        repo = FoodCostRepository(connection)
        shops = repo.sales_shops()
        if shop and shop not in {str(item["branch_key"]) for item in shops}:
            raise HTTPException(404, f"ไม่พบสาขา {shop}")
        rows = repo.monthly_withdrawals(start, end, scope)
        sales_rows = repo.monthly_net_sales_by_branch(start, end, [str(item["branch_key"]) for item in shops])

    cost_types = _ingredients().find_cost_types(sorted({row["material_code"] for row in rows}))
    for row in rows:
        row["cost_type"] = cost_types.get(row["material_code"])

    sales_by_branch = {str(row["branch_key"]): _decimal(row.get("net_sales")) or Decimal(0) for row in sales_rows}
    if scope == "CENTRAL_KITCHEN":
        scope_rows = [row for row in rows if row["scope"] == "CENTRAL_KITCHEN"]
        total_sales = sum(sales_by_branch.values(), Decimal(0))
        body = {"scope": scope, "year": year, "month": month,
                **_withdrawal_summary(scope_rows, total_sales)}
    else:
        branch_rows = [row for row in rows if row["scope"] == "BRANCH"]
        grouped = {}
        shop_by_key = {str(item["branch_key"]): item for item in shops}
        for row in branch_rows:
            identity = _branch_identity(row.get("branch"), shops)
            key = identity["branch_key"]
            grouped.setdefault(key, {"identity": identity, "rows": []})["rows"].append(row)
        for key, item in shop_by_key.items():
            grouped.setdefault(key, {"identity": {"branch_key": key, "branch_name": item.get("branch_thai")
                                                   or item.get("branch"), "short_name": item.get("short_name")},
                                     "rows": []})
        branches = []
        for key, value in grouped.items():
            summary = _withdrawal_summary(value["rows"], sales_by_branch.get(key, Decimal(0)), breakdown=False)
            branches.append({**value["identity"], **summary})
        branches.sort(key=lambda item: (item["branch_key"].startswith("unmapped:"),
                                        item.get("short_name") or item["branch_key"]))
        branch_total = _withdrawal_summary(branch_rows, sum(sales_by_branch.values(), Decimal(0)), breakdown=False)
        selected = next((item for item in branches if item["branch_key"] == shop), None) if shop else None
        if shop and selected is None:
            raise HTTPException(404, f"ไม่พบสาขา {shop}")
        display_rows = grouped[shop]["rows"] if shop else branch_rows
        display_sales = sales_by_branch.get(shop, Decimal(0)) if shop else sum(sales_by_branch.values(), Decimal(0))
        body = {"scope": scope, "year": year, "month": month, "shop": shop, "shops": shops,
                "branches": branches, "branch_total": branch_total,
                **_withdrawal_summary(display_rows, display_sales)}

    response.headers["Cache-Control"] = "no-store"
    return _json(body)


def _group_items(items: list[dict]) -> list[dict]:
    groups: dict = {}
    for item in items:
        group = groups.setdefault(item["group_name"], {"group_name": item["group_name"], "departments": {}})
        department = group["departments"].setdefault(
            item["department_name"], {"department_name": item["department_name"], "items": []})
        department["items"].append(item)
    result = []
    for group in groups.values():
        departments = sorted(group["departments"].values(), key=lambda d: d["department_name"])
        for department in departments:
            department["items"].sort(key=lambda i: i["product_code"])
            department.update(average_food_cost(department["items"]))
        result.append({"group_name": group["group_name"], "item_count": sum(len(d["items"]) for d in departments),
                       **average_food_cost([i for d in departments for i in d["items"]]),
                       "departments": departments})
    # Products missing from the snapshot go last.
    return sorted(result, key=lambda g: (g["group_name"] == NOT_IN_CATALOG, g["group_name"]))


def _material(item: dict) -> bool:
    # Codes outside the product catalog starting with BH are central kitchen materials sold to branches.
    return item["group_name"] == NOT_IN_CATALOG and item["product_code"].upper().startswith(MATERIAL_PREFIX)


def _sold_cost(unit_cost: Decimal | None, sold_quantity) -> Decimal | None:
    return quantize(unit_cost * to_decimal(sold_quantity)) if unit_cost is not None and sold_quantity else None


def _summary(with_recipe: list[dict]) -> dict:
    """Averages of a branch's menus: overall, per group and per department (no item rows)."""
    groups = [{**{key: value for key, value in group.items() if key != "departments"},
               "departments": [{key: value for key, value in department.items() if key != "items"}
                               for department in group["departments"]]}
              for group in _group_items(with_recipe)]
    return {**average_food_cost(with_recipe), "groups": groups}


def _sold_components(linked: dict | None) -> list[dict]:
    """What a set sold, e.g. ???????? 1 -> ?????????? 120: quantity of each ** component on the month's bills."""
    if not linked:
        return []
    return sorted(({"product_code": c["product_code"], "product_name": c["product_name"], "quantity": c["quantity"]}
                   for c in linked["components"].values()), key=lambda c: (-c["quantity"], c["product_code"]))


def _branch_menus(products: list[dict], recipes: list[dict], sales: dict, set_menus: list[dict],
                  linked_sets: dict, shop: str | None, excluded_codes: set[str] | None = None,
                  not_set_codes: set[str] | None = None) -> dict:
    """Menus with recipes (incl. set menus), BH material recipe rows and products sold without a recipe.

    not_set_codes: detected sets an admin marked as not a set; they are reported as ordinary menus."""
    if not_set_codes:
        linked_sets = {code: entry for code, entry in linked_sets.items() if code not in not_set_codes}
    catalog = {str(p["product_code"]).strip(): p for p in products}

    def placement(code: str, fallback_name: str | None) -> dict:
        product = catalog.get(code)
        if product is None:
            return {"product_code": code, "product_name": fallback_name, "group_name": NOT_IN_CATALOG,
                    "department_name": NOT_IN_CATALOG, "price_eat_in": None, "price_take_away": None}
        return {"product_code": code, "product_name": product.get("product_name") or fallback_name,
                "group_name": product.get("group_name") or "-", "department_name": product.get("department_name") or "-",
                "price_eat_in": _decimal(product.get("price_eat_in")),
                "price_take_away": _decimal(product.get("price_take_away"))}

    def sold(code: str) -> dict:
        row = sales.get(code)
        return {"sold_quantity": row["quantity"] if row else None, "sold_amount": row["amount"] if row else None}

    set_codes = {s["set_code"] for s in set_menus}
    with_recipe, material_rows = [], []
    recipe_codes = set(set_codes)
    for row in recipes:
        code = row["recipe_code"]
        if code in set_codes:
            continue
        recipe_codes.add(code)
        item = placement(code, row["recipe_name"])
        if _material(item):
            material_rows.append(row)
            continue
        unit_cost = None if row["unit_cost"] is None else to_decimal(row["unit_cost"])
        sold_row = sold(code)
        with_recipe.append({**item, **_recipe_row(row), **sold_row,
                            "sold_cost": _sold_cost(unit_cost, sold_row["sold_quantity"]),
                            "food_cost_percent": food_cost_percent(unit_cost, item["price_eat_in"])})
    costs = recipe_cost_map(recipes, shop)
    for set_menu in set_menus:
        code = set_menu["set_code"]
        sold_row = sold(code)
        linked = linked_sets.get(code)
        cost = {**standard_cost(set_menu["items"], costs, component_prices(linked)), **actual_cost(linked, costs)}
        is_actual = cost["actual_cost"] is not None
        unit_cost = cost["actual_cost"] if is_actual else cost["standard_cost"]
        if sold_row["sold_amount"] is not None and cost["component_amount"]:
            # Priced components (e.g. drinks of a combo) are part of the set's revenue.
            sold_row["sold_amount"] += cost["component_amount"]
        item = placement(code, set_menu["set_name"])
        # Average selling price per set: the set price plus what customers paid for components.
        sets_sold = _decimal(sold_row["sold_quantity"]) or cost["actual_set_quantity"]
        extra_price = (quantize(cost["component_amount"] / sets_sold) if is_actual and sets_sold
                       else Decimal(0) if is_actual else cost["standard_extra_price"])
        effective_price = item["price_eat_in"] + extra_price if item["price_eat_in"] is not None else None
        with_recipe.append({
            **item, **sold_row, **cost, "is_set": True,
            "set_name": set_menu["set_name"], "unit_cost": unit_cost, "output_unit_code": "SET",
            "cost_source": None if unit_cost is None else "actual" if is_actual else "standard",
            "extra_price": extra_price, "effective_price": effective_price,
            "components_sold": _sold_components(linked),
            "sold_cost": _sold_cost(unit_cost, sold_row["sold_quantity"]),
            "food_cost_percent": food_cost_percent(unit_cost, effective_price)})
    without_recipe, branch_materials = [], []
    for code, row in sales.items():
        if not code or code in recipe_codes:
            continue
        item = {**placement(code, row["product_name"]), **sold(code), "has_components": code in linked_sets,
                "components_sold": _sold_components(linked_sets.get(code))}
        (branch_materials if _material(item) else without_recipe).append(item)
    branch_materials.sort(key=lambda i: i["product_code"])
    # Filter report rows only: excluded products may still be components of a sold set.
    excluded_codes = {code.strip().casefold() for code in excluded_codes or set()}
    with_recipe = [item for item in with_recipe if item["product_code"].strip().casefold() not in excluded_codes]
    without_recipe = [item for item in without_recipe if item["product_code"].strip().casefold() not in excluded_codes]
    material_rows = [item for item in material_rows if item["recipe_code"].strip().casefold() not in excluded_codes]
    branch_materials = [item for item in branch_materials if item["product_code"].strip().casefold() not in excluded_codes]
    return {"with_recipe": with_recipe, "material_rows": material_rows, "without_recipe": without_recipe,
            "branch_materials": branch_materials}


def _resolve_month(repo: FoodCostRepository, year: int | None, month: int | None) -> tuple[int, int, list, dict | None]:
    """(year, month) defaulting to the latest snapshot month, all snapshot months, and the snapshot to use."""
    if (year is None) != (month is None):
        raise HTTPException(422, "???????? year ??? month ????????")
    months = repo.snapshot_months()
    if year is None:
        today = thai_today()
        latest = months[0] if months else {"year": today.year, "month": today.month}
        year, month = latest["year"], latest["month"]
    snapshot = next((m for m in months if (m["year"], m["month"]) <= (year, month)), None)
    return year, month, months, snapshot


@router.get("/branch")
def branch(
    request: Request,
    response: Response,
    year: Annotated[int | None, Query(ge=2000, le=2100)] = None,
    month: Annotated[int | None, Query(ge=1, le=12)] = None,
    shop: Annotated[str | None, Query(description="shopinfo.branchkey; sales of that branch only")] = None,
):
    """Menus of the month (default latest snapshot month); an older snapshot is used if the month has none."""
    _authorize(request, SCOPE_BRANCH)
    shop = (shop or "").strip() or None
    today = thai_today()
    with open_connection() as connection:
        repo = FoodCostRepository(connection)
        shops = repo.sales_shops()
        if shop and shop not in {s["branch_key"] for s in shops}:
            raise HTTPException(404, f"????????? {shop}")
        year, month, months, snapshot = _resolve_month(repo, year, month)
        products = repo.snapshot_products(snapshot["year"], snapshot["month"]) if snapshot else []
        recipes = repo.recipe_costs("BRANCH", today)
        sales = {row["product_code"]: row for row in repo.monthly_sales(*_month_range(year, month), shop)}
        set_menus = repo.list_sets(active_only=True)
        linked_sets = link_components(repo.set_component_rows(*_month_range(year, month), shop))
        excluded_codes = {item["product_code"] for item in repo.list_exclusions()}
        not_set_codes = {item["product_code"] for item in repo.list_not_sets()}

    menus = _branch_menus(products, recipes, sales, set_menus, linked_sets, shop, excluded_codes, not_set_codes)
    with_recipe = menus["with_recipe"]
    material_recipes = []
    if menus["material_rows"]:
        with open_connection() as connection:
            material_recipes = _with_document_units(FoodCostRepository(connection), menus["material_rows"])

    response.headers["Cache-Control"] = "no-store"
    return _json({
        "year": year, "month": month, "cost_date": today,
        "snapshot": snapshot, "months": months, "shops": shops, "shop": shop,
        "groups": _group_items(with_recipe), "recipe_count": len(with_recipe),
        **average_food_cost(with_recipe),
        "material_recipes": material_recipes,
        "without_recipe": _group_items(menus["without_recipe"]), "without_recipe_count": len(menus["without_recipe"]),
        "branch_materials": menus["branch_materials"],
    })


@router.get("/branch-compare")
def branch_compare(
    request: Request,
    response: Response,
    year: Annotated[int | None, Query(ge=2000, le=2100)] = None,
    month: Annotated[int | None, Query(ge=1, le=12)] = None,
):
    """Food cost of every selling branch side by side: overall and per group/department average food cost %,
    cost of the quantity sold and sales of menus with a cost ("total" = all branches together)."""
    _authorize(request, SCOPE_BRANCH)
    today = thai_today()
    with open_connection() as connection:
        repo = FoodCostRepository(connection)
        shops = repo.sales_shops()
        year, month, _, snapshot = _resolve_month(repo, year, month)
        products = repo.snapshot_products(snapshot["year"], snapshot["month"]) if snapshot else []
        recipes = repo.recipe_costs("BRANCH", today)
        start, end = _month_range(year, month)
        sales_rows = repo.monthly_sales_by_branch(start, end)
        set_menus = repo.list_sets(active_only=True)
        component_rows = repo.set_component_rows(start, end)
        excluded_codes = {item["product_code"] for item in repo.list_exclusions()}
        not_set_codes = {item["product_code"] for item in repo.list_not_sets()}

    sales_by_shop: dict = defaultdict(dict)
    total_sales: dict = {}
    for row in sales_rows:
        sales_by_shop[row["branch_key"]][row["product_code"]] = row
        total = total_sales.setdefault(row["product_code"], {
            "product_code": row["product_code"], "product_name": row["product_name"],
            "quantity": Decimal(0), "amount": Decimal(0)})
        total["quantity"] += to_decimal(row["quantity"] or 0)
        total["amount"] += to_decimal(row["amount"] or 0)
    components_by_shop: dict = defaultdict(list)
    for row in component_rows:
        components_by_shop[row["branch_key"]].append(row)

    def summarize(sales: dict, rows: list[dict], shop: str | None) -> dict:
        menus = _branch_menus(products, recipes, sales, set_menus, link_components(rows), shop, excluded_codes,
                              not_set_codes)
        return _summary(menus["with_recipe"])

    branches = [{"branch_key": s["branch_key"], "short_name": s["short_name"],
                 "branch_name": s["branch_thai"] or s["branch"] or s["short_name"],
                 **summarize(sales_by_shop.get(s["branch_key"], {}), components_by_shop.get(s["branch_key"], []),
                             s["branch_key"])}
                for s in shops]
    response.headers["Cache-Control"] = "no-store"
    return _json({"year": year, "month": month, "cost_date": today, "snapshot": snapshot,
                  "total": summarize(total_sales, component_rows, None), "branches": branches})
