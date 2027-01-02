"""Portal Stock Movement report (Reports) and its display-unit settings (Settings, admin).

GET  /api/v1/stock-report/branches                 branches the user may view (stock_movement.view)
GET  /api/v1/stock-report?year=&month=&branch_key=  reconciliation of a branch from 2026-12
                                                    (app.stock_movement_api.reconcile_branch)
GET  /api/v1/stock-report/continuity?year=&month=&branch_key=
                                                    sales continuity per menu (app/services/stock_insights.py)
GET  /api/v1/stock-report/balance?year=&month=&branch_key=
                                                    daily balance of materials used by sales, with the cause
                                                    when the branch sold more than its stock in the system
GET  /api/v1/stock-report/material?year=&month=&branch_key=&material_code=
                                                    movements of one material with the running balance
                                                    (app.stock_movement_api.material_ledger_branch)
GET  /api/v1/stock-report/display-units             materials (Order From and branch recipes) with their units and
                                                    chosen display unit (admin)
PUT  /api/v1/stock-report/display-units             set or reset (display_unit null) display units (admin)
GET  /api/v1/stock-report/continuity-exclusions     catalog products and whether each is hidden from the
                                                    sales continuity report (admin)
PUT  /api/v1/stock-report/continuity-exclusions     hide or show products in the sales continuity report (admin)

Everything is calculated in the ingredient base unit; the display unit only converts the result. The default
display unit is the Order From unit of the material.
"""

from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, StringConstraints

from app.food_cost_api import _ingredients, _json
from app.portal_auth import STOCK_MOVEMENT, require_permission
from app.repositories.recipe_repository import open_connection
from app.repositories.stock_movement_repository import StockMovementRepository
from app.repositories.waste_repository import WasteRepository
from app.services.recipe_costing import find_unit
from app.services.stock_reconcile import START_YEAR_MONTH
from app.stock_movement_api import (
    NOT_IN_CATALOG, BranchNotFound, material_ledger_branch, reconcile_branch, sales_continuity_branch,
    stock_balance_branch,
)

router = APIRouter(prefix="/api/v1/stock-report", tags=["stock-report"])
Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Year = Annotated[int, Query(ge=2000, le=9999)]
Month = Annotated[int, Query(ge=1, le=12)]
BranchKey = Annotated[str, Query(min_length=1, max_length=32)]


def _stock_user(request: Request) -> dict:
    return require_permission(request, STOCK_MOVEMENT)


def _admin(request: Request) -> dict:
    return require_permission(request, admin=True)


def _branches(user: dict, repository: StockMovementRepository) -> list[dict]:
    return [{"code": str(shop["branch_key"]), "name": shop["branch_thai"] or shop["branch"] or str(shop["branch_key"])}
            for shop in repository.sales_shops()
            if user["admin"] or str(shop["branch_key"]) in user.get("stock_branches", [])]


@router.get("/branches")
def branches(response: Response, user: Annotated[dict, Depends(_stock_user)]):
    response.headers["Cache-Control"] = "no-store"
    with open_connection() as connection:
        return _branches(user, StockMovementRepository(connection))


@router.get("")
def report(response: Response, user: Annotated[dict, Depends(_stock_user)], year: Year, month: Month,
           branch_key: BranchKey):
    return _branch_report(reconcile_branch, response, user, year, month, branch_key)


@router.get("/continuity")
def continuity(response: Response, user: Annotated[dict, Depends(_stock_user)], year: Year, month: Month,
               branch_key: BranchKey):
    return _branch_report(sales_continuity_branch, response, user, year, month, branch_key)


@router.get("/balance")
def balance(response: Response, user: Annotated[dict, Depends(_stock_user)], year: Year, month: Month,
            branch_key: BranchKey):
    return _branch_report(stock_balance_branch, response, user, year, month, branch_key)


@router.get("/material")
def material(response: Response, user: Annotated[dict, Depends(_stock_user)], year: Year, month: Month,
             branch_key: BranchKey, material_code: Annotated[str, Query(min_length=1, max_length=15)]):
    def build(connection, year, month, branch_key):
        return material_ledger_branch(connection, year, month, branch_key, material_code.strip())
    return _branch_report(build, response, user, year, month, branch_key)


def _branch_report(build, response: Response, user: dict, year: int, month: int, branch_key: str):
    if (year, month) < START_YEAR_MONTH:
        raise HTTPException(422, "Stock Movement เริ่มใช้งานตั้งแต่เดือนธันวาคม 2026")
    with open_connection() as connection:
        if branch_key not in {row["code"] for row in _branches(user, StockMovementRepository(connection))}:
            raise HTTPException(403, "ไม่มีสิทธิ์ดู Stock Movement ของสาขานี้")
        try:
            result = build(connection, year, month, branch_key)
        except BranchNotFound as exc:
            raise HTTPException(404, "ไม่พบสาขา") from exc
    response.headers["Cache-Control"] = "no-store"
    return _json(result)


def _units(ingredient: dict | None) -> list[dict]:
    if not ingredient:
        return []
    base = (ingredient.get("baseUnit") or "").strip()
    units = [{"unit": base, "factor": "1"}] if base else []
    for item in ingredient.get("units") or []:
        name = (item.get("name") or item.get("code") or "").strip()
        if name and name != base and find_unit(ingredient, name):
            units.append({"unit": name, "factor": find_unit(ingredient, name)[2]})
    return units


@router.get("/display-units")
def display_units(response: Response, _: Annotated[dict, Depends(_admin)]):
    """Order From materials, materials of published branch recipes and materials with a saved setting,
    with the units they can be displayed in."""
    with open_connection() as connection:
        repository = StockMovementRepository(connection)
        saved = repository.display_units()
        materials = {row["material_code"]: row for row in WasteRepository(connection).order_materials()}
        recipe_materials = _recipe_materials(repository.branch_recipe_versions(date.today() + timedelta(days=1)))
    in_order_from = set(materials)
    for code in (saved.keys() | recipe_materials.keys()) - materials.keys():
        materials[code] = {"material_code": code, "material_name": recipe_materials.get(code), "material_unit": None}
    ingredients = _ingredients().find_ingredients(sorted(materials)) if materials else {}
    response.headers["Cache-Control"] = "no-store"
    result = []
    for code in sorted(materials):
        ingredient = ingredients.get(code)
        setting = saved.get(code) or {}
        result.append({"material_code": code,
                       "material_name": materials[code]["material_name"] or (ingredient or {}).get("name"),
                       "base_unit": (ingredient or {}).get("baseUnit"), "order_unit": materials[code]["material_unit"],
                       "in_order_from": code in in_order_from, "in_recipe": code in recipe_materials,
                       "display_unit": setting.get("display_unit"), "updated_by": setting.get("updated_by"),
                       "updated_at": setting.get("updated_at"), "units": _units(ingredient)})
    return _json(result)


def _recipe_materials(versions: list[dict]) -> dict[str, str | None]:
    """{material_code: name} of every ingredient line of the given recipe versions."""
    names: dict[str, str | None] = {}
    for version in versions:
        for line in (version["formula_json"] or {}).get("ingredients") or []:
            code = (line.get("materialCode") or "").strip()
            if code:
                names[code] = names.get(code) or line.get("materialName")
    return names


class DisplayUnitIn(BaseModel):
    material_code: Code
    display_unit: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)] | None


class DisplayUnitsIn(BaseModel):
    items: list[DisplayUnitIn] = Field(min_length=1, max_length=2000)


@router.put("/display-units")
def save_display_units(data: DisplayUnitsIn, user: Annotated[dict, Depends(_admin)]):
    """Save all items or none; a display unit must be a unit of the ingredient (null resets to Order From)."""
    items = {item.material_code: item.display_unit for item in data.items}
    units = [unit for unit in items.values() if unit]
    ingredients = _ingredients().find_ingredients(sorted(items)) if units else {}
    errors = {code: f"หน่วย {unit} ไม่มีในวัตถุดิบ" for code, unit in items.items()
              if unit and not (ingredients.get(code) and find_unit(ingredients[code], unit))}
    if errors:
        raise HTTPException(422, {"message": "บันทึกไม่สำเร็จ", "errors": errors})
    with open_connection() as connection:
        StockMovementRepository(connection).save_display_units(
            [{"material_code": code, "display_unit": unit} for code, unit in items.items()], user["username"])
    return {"saved": len(items)}


@router.get("/continuity-exclusions")
def continuity_exclusions(response: Response, _: Annotated[dict, Depends(_admin)]):
    """Products of the latest product snapshot (and hidden ones no longer in it), with whether each one is
    hidden from the sales continuity report."""
    today = date.today()
    with open_connection() as connection:
        repository = StockMovementRepository(connection)
        saved = repository.continuity_exclusions()
        catalog = repository.catalog(today.year, today.month)
    response.headers["Cache-Control"] = "no-store"
    result = []
    for code in sorted(catalog.keys() | saved.keys()):
        product, setting = catalog.get(code) or {}, saved.get(code) or {}
        result.append({"product_code": code,
                       "product_name": (product.get("product_name") or "").strip() or setting.get("product_name"),
                       "group_name": (product.get("group_name") or "").strip() or NOT_IN_CATALOG,
                       "department_name": (product.get("department_name") or "").strip() or NOT_IN_CATALOG,
                       "excluded": code in saved, "updated_by": setting.get("updated_by"),
                       "updated_at": setting.get("updated_at")})
    return _json(result)


class ContinuityExclusionIn(BaseModel):
    product_code: Code
    excluded: bool


class ContinuityExclusionsIn(BaseModel):
    items: list[ContinuityExclusionIn] = Field(min_length=1, max_length=5000)


@router.put("/continuity-exclusions")
def save_continuity_exclusions(data: ContinuityExclusionsIn, user: Annotated[dict, Depends(_admin)]):
    """Hide (excluded true) or show again (excluded false) products in the sales continuity report."""
    today = date.today()
    items = {item.product_code: item.excluded for item in data.items}
    with open_connection() as connection:
        repository = StockMovementRepository(connection)
        catalog = repository.catalog(today.year, today.month)
        repository.save_continuity_exclusions(
            [{"product_code": code, "excluded": excluded,
              "product_name": (str((catalog.get(code) or {}).get("product_name") or "").strip()
                               or repository.sold_product_name(code)) if excluded else None}
             for code, excluded in items.items()], user["username"])
    return {"saved": len(items)}
