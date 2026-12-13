"""Promotion set menu definitions for the Food Cost page.

Read: food_cost.view + scope.branch. Write: recipes.edit + scope.branch.
GET /api/v1/set-menus: defined sets with component names, recipe unit costs and the standard set cost
    (options charged extra on the latest month's bills are excluded and listed as upcharge_options).
GET /api/v1/set-menus/detected?year=&month=: sets found on the month's bills (rows followed by components
    whose name ends with **) with the components customers actually received; helps define new sets.
PUT /api/v1/set-menus/{set_code}: create or replace a set (lines sharing choice_group = pick one of them).
DELETE /api/v1/set-menus/{set_code}
GET /api/v1/set-menus/not-sets: detected codes marked "not a set" (admin only to change):
PUT/DELETE /api/v1/set-menus/not-sets/{product_code}. Food Cost then reports them as ordinary menus.
"""

from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, Query, Request, Response
from pydantic import BaseModel, Field, StringConstraints

from app.food_cost_api import _authorize, _json, _month_range, food_cost_percent
from app.portal_auth import SCOPE_BRANCH, require_permission
from app.repositories.food_cost_repository import FoodCostRepository
from app.repositories.recipe_repository import open_connection
from app.services.recipe_costing import quantize, to_decimal
from app.services.recipe_service import thai_today
from app.services.set_menu_cost import component_prices, link_components, recipe_cost_map, standard_cost

router = APIRouter(prefix="/api/v1/set-menus", tags=["set-menus"])
SetCode = Annotated[str, Path(min_length=1, max_length=100)]
Text = Annotated[str, StringConstraints(strip_whitespace=True)]


class SetMenuLine(BaseModel):
    product_code: Annotated[Text, StringConstraints(min_length=1, max_length=100)]
    choice_group: Annotated[Text, StringConstraints(max_length=50)] | None = None
    quantity: Decimal = Field(default=Decimal(1), gt=0, max_digits=15, decimal_places=3)


class SetMenuIn(BaseModel):
    set_name: Annotated[Text, StringConstraints(max_length=255)] | None = None
    note: Annotated[Text, StringConstraints(max_length=500)] | None = None
    is_active: bool = True
    items: list[SetMenuLine] = Field(min_length=1, max_length=100)


class NotSetIn(BaseModel):
    product_name: Annotated[Text, StringConstraints(max_length=255)] | None = None


def _authorize_write(request: Request) -> dict:
    user = require_permission(request, "recipes.edit")
    if SCOPE_BRANCH not in user["permissions"]:
        raise HTTPException(403, "ไม่มีสิทธิ์เข้าถึงข้อมูลของสาขา")
    return user


def _names(repo: FoodCostRepository, recipes: list[dict]) -> dict[str, dict]:
    """product_code -> latest catalog entry (name, group, eat-in price), falling back to recipe names."""
    months = repo.snapshot_months()
    products = repo.snapshot_products(months[0]["year"], months[0]["month"]) if months else []
    names = {row["recipe_code"]: {"product_name": row["recipe_name"]} for row in recipes}
    names.update({str(p["product_code"]).strip(): p for p in products})
    return names


@router.get("")
def list_set_menus(request: Request, response: Response):
    """Standard costs treat options charged extra on the latest snapshot month's bills as upcharges."""
    _authorize(request, SCOPE_BRANCH)
    with open_connection() as connection:
        repo = FoodCostRepository(connection)
        sets = repo.list_sets()
        recipes = repo.recipe_costs("BRANCH", thai_today())
        names = _names(repo, recipes)
        months = repo.snapshot_months()
        linked = link_components(repo.set_component_rows(*_month_range(months[0]["year"], months[0]["month"]))) \
            if sets and months else {}
    costs = recipe_cost_map(recipes)
    for set_menu in sets:
        product = names.get(set_menu["set_code"], {})
        prices = component_prices(linked.get(set_menu["set_code"]))
        cost = standard_cost(set_menu["items"], costs, prices)
        price = to_decimal(product["price_eat_in"]) if product.get("price_eat_in") is not None else None
        standard_price = price + cost["standard_extra_price"] if price is not None else None
        set_menu.update({"product_name": product.get("product_name"), "group_name": product.get("group_name"),
                         "price_eat_in": price, **cost, "standard_price": standard_price,
                         "food_cost_percent": food_cost_percent(cost["standard_cost"], standard_price)})
        for line in set_menu["items"]:
            line["product_name"] = names.get(line["product_code"], {}).get("product_name")
            line["unit_cost"] = costs.get(line["product_code"])
            line["extra_price"] = prices.get(line["product_code"])
        for option in set_menu["upcharge_options"]:
            option["product_name"] = names.get(option["product_code"], {}).get("product_name")
    response.headers["Cache-Control"] = "no-store"
    return _json({"items": sets, "price_month": months[0] if months else None})


@router.get("/detected")
def detected_set_menus(
    request: Request,
    response: Response,
    year: Annotated[int | None, Query(ge=2000, le=2100)] = None,
    month: Annotated[int | None, Query(ge=1, le=12)] = None,
):
    """Sets sold in the month (default: latest product snapshot month) with their recorded components."""
    _authorize(request, SCOPE_BRANCH)
    if (year is None) != (month is None):
        raise HTTPException(422, "ต้องระบุ year และ month พร้อมกัน")
    today = thai_today()
    with open_connection() as connection:
        repo = FoodCostRepository(connection)
        months = repo.snapshot_months()
        if year is None:
            latest = months[0] if months else {"year": today.year, "month": today.month}
            year, month = latest["year"], latest["month"]
        linked = link_components(repo.set_component_rows(*_month_range(year, month)))
        defined = {s["set_code"] for s in repo.list_sets()}
        not_sets = {row["product_code"] for row in repo.list_not_sets()}
        costs = recipe_cost_map(repo.recipe_costs("BRANCH", today))
    items = []
    for code, entry in linked.items():
        quantity = entry["set_quantity"]
        components = sorted(entry["components"].values(), key=lambda c: (-c["quantity"], c["product_code"]))
        prices = component_prices(entry)
        for component in components:
            component["per_set"] = quantize(component["quantity"] / quantity) if quantity else None
            component["unit_cost"] = costs.get(component["product_code"])
            component["extra_price"] = prices.get(component["product_code"])
            del component["priced_quantity"]
        items.append({"set_code": code, "set_name": entry["set_name"], "defined": code in defined,
                      "not_set": code in not_sets and code not in defined,
                      "set_quantity": quantity, "component_amount": entry["amount"], "components": components})
    items.sort(key=lambda i: (i["not_set"], i["defined"], -i["set_quantity"], i["set_code"]))
    response.headers["Cache-Control"] = "no-store"
    return _json({"year": year, "month": month, "months": months, "items": items})


@router.get("/not-sets")
def list_not_sets(request: Request, response: Response):
    """Detected sets an admin marked as not a set (Food Cost treats them as ordinary menus)."""
    _authorize(request, SCOPE_BRANCH)
    with open_connection() as connection:
        items = FoodCostRepository(connection).list_not_sets()
    response.headers["Cache-Control"] = "no-store"
    return _json({"items": items})


@router.put("/not-sets/{product_code}")
def mark_not_set(request: Request, product_code: SetCode, data: NotSetIn):
    user = require_permission(request, admin=True)
    product_code = product_code.strip()
    with open_connection() as connection:
        if not FoodCostRepository(connection).mark_not_set(product_code, data.product_name or None,
                                                           user["username"]):
            raise HTTPException(409, "รหัสนี้ถูกกำหนดเป็น Set Menu แล้ว · ลบ Set ก่อนจึงจะระบุว่าไม่ใช่ Set ได้")
    return {"product_code": product_code}


@router.delete("/not-sets/{product_code}", status_code=204)
def unmark_not_set(request: Request, product_code: SetCode):
    require_permission(request, admin=True)
    with open_connection() as connection:
        if not FoodCostRepository(connection).unmark_not_set(product_code.strip()):
            raise HTTPException(404, "ไม่พบรายการ")
    return Response(status_code=204)


@router.put("/{set_code}")
def save_set_menu(request: Request, set_code: SetCode, data: SetMenuIn):
    user = _authorize_write(request)
    set_code = set_code.strip()
    if any(line.product_code == set_code for line in data.items):
        raise HTTPException(422, "ส่วนประกอบต้องไม่ใช่รหัส Set เดียวกัน")
    items = [{"product_code": line.product_code, "choice_group": line.choice_group or None,
              "quantity": line.quantity} for line in data.items]
    with open_connection() as connection:
        FoodCostRepository(connection).save_set(set_code, data.set_name or None, data.note or None, data.is_active,
                                                items, user["username"])
    return {"set_code": set_code}


@router.delete("/{set_code}", status_code=204)
def delete_set_menu(request: Request, set_code: SetCode):
    _authorize_write(request)
    with open_connection() as connection:
        if not FoodCostRepository(connection).delete_set(set_code.strip()):
            raise HTTPException(404, "ไม่พบ Set Menu")
    return Response(status_code=204)
