"""Monthly ingredient price history, not purchase or consumption totals."""

import logging
from datetime import date, datetime
from decimal import InvalidOperation
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, StringConstraints, model_validator

from app.portal_auth import allowed_recipe_types, require_permission
from app.repositories.ingredient_repository import IngredientRepository, THAI_TZ
from app.repositories.recipe_repository import RecipeRepository, open_connection
from app.services.material_where_used import WhereUsed
from app.services.recipe_costing import plain, quantize, thai_date, to_decimal

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/material-cost", tags=["material-cost"])
_mongo_client = None
MAX_RANGE_MONTHS = 60


def get_repository(request: Request):
    require_permission(request, "material_cost.view")
    global _mongo_client
    if _mongo_client is None:
        from app.db import MongoClient

        _mongo_client = MongoClient(keep_open=True)
    return IngredientRepository(_mongo_client)


Repository = Annotated[IngredientRepository, Depends(get_repository)]


def get_recipe_repository(request: Request):
    require_permission(request, "recipes.view")
    with open_connection() as connection:
        yield RecipeRepository(connection)


Recipes = Annotated[RecipeRepository, Depends(get_recipe_repository)]


class ReportIn(BaseModel):
    """year/month is the start month; end_year/end_month (both or neither) make it an inclusive range."""
    year: int = Field(ge=1, le=9998)
    month: int = Field(ge=1, le=12)
    end_year: int | None = Field(default=None, ge=1, le=9998)
    end_month: int | None = Field(default=None, ge=1, le=12)
    codes: list[Annotated[str, StringConstraints(min_length=1, max_length=50)]] | None = Field(
        default=None, max_length=10000)
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=50, ge=1, le=200)

    @model_validator(mode="after")
    def check_range(self):
        if (self.end_year is None) != (self.end_month is None):
            raise ValueError("end_year and end_month must be given together")
        if self.end_year is None:
            self.end_year, self.end_month = self.year, self.month
        months = (self.end_year - self.year) * 12 + self.end_month - self.month
        if months < 0:
            raise ValueError("End month must not be before start month")
        if months >= MAX_RANGE_MONTHS:
            raise ValueError(f"Range must not exceed {MAX_RANGE_MONTHS} months")
        return self


def price_row(document: dict) -> dict:
    price = document.get("history")
    row = {"id": str(price["_id"]) if price else document["code"],
           "code": document["code"], "name": document["name"],
           "base_unit": document.get("baseUnit"), "effective_date": None,
           "amount": None, "quantity": None, "unit": None, "unit_price": None,
           "base_unit_price": None, "source": None, "issue": None}
    if not price:
        return {**row, "issue": "ไม่มีประวัติราคาในช่วงที่เลือก"}
    row.update(effective_date=thai_date(price["effectiveAt"]).isoformat(),
               source=(price.get("source") or {}).get("type"))
    try:
        row["unit"] = price["price"]["unitCode"]
        amount = to_decimal(price["price"]["amount"])
        quantity = to_decimal(price["price"]["quantity"])
        base_quantity = to_decimal(price["baseQuantity"])
        if not all(v.is_finite() for v in (amount, quantity, base_quantity)) or amount < 0 or min(quantity, base_quantity) <= 0:
            raise ValueError("Invalid price amounts")
        row.update(amount=plain(amount), quantity=plain(quantity),
                   unit_price=plain(quantize(amount / quantity)))
        if price.get("baseUnit") != row["base_unit"]:
            row["issue"] = "หน่วยฐานของราคาไม่ตรงกับวัตถุดิบ"
        else:
            row["base_unit_price"] = plain(quantize(amount / base_quantity))
    except (KeyError, ValueError, InvalidOperation, TypeError):
        logger.warning("Invalid material price code=%s effective=%s", row["code"], row["effective_date"])
        row["issue"] = "ข้อมูลราคาไม่ถูกต้อง"
    return row


@router.get("/ingredients")
def ingredients(repository: Repository, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return repository.list_material_options()


@router.post("/report")
def report(data: ReportIn, repository: Repository, response: Response):
    """codes=null: all ingredients; codes=[]: explicitly no ingredients. Rows: code, then oldest price first."""
    start = datetime(data.year, data.month, 1, tzinfo=THAI_TZ)
    end = datetime(data.end_year + (data.end_month == 12), data.end_month % 12 + 1, 1, tzinfo=THAI_TZ)
    result = repository.monthly_price_history(start, end, data.codes, data.page, data.page_size)
    response.headers["Cache-Control"] = "no-store"
    return {"items": [price_row(row) for row in result["items"]], "total": result["total"],
            "year": data.year, "month": data.month, "end_year": data.end_year, "end_month": data.end_month}

class UsedCodesIn(BaseModel):
    codes: list[Annotated[str, StringConstraints(min_length=1, max_length=50)]] = Field(max_length=200)
    on: date | None = None


@router.post("/where-used")
def used_codes(data: UsedCodesIn, recipes: Recipes, request: Request, response: Response):
    """Which of `codes` an active recipe uses on `on` (default today); semi recipes use them directly too."""
    require_permission(request, "material_cost.view")
    response.headers["Cache-Control"] = "no-store"
    used = recipes.materials_in_use(sorted(set(data.codes)), data.on or datetime.now(THAI_TZ).date())
    return {"used": sorted(used)}


@router.get("/where-used/{code}")
def where_used(code: Annotated[str, StringConstraints(min_length=1, max_length=50)], repository: Repository,
               recipes: Recipes, request: Request, response: Response, on: date | None = None):
    """Recipes using `code` in versions effective on `on` (default today, Thai), including through semi recipes.
    Only recipe types within the user's scopes are listed."""
    result = WhereUsed(recipes, repository, on or datetime.now(THAI_TZ).date()).run(code)
    if result is None:
        raise HTTPException(404, "ไม่พบวัตถุดิบ")
    allowed = allowed_recipe_types(getattr(request.state, "portal_user", None))
    result["items"] = [item for item in result["items"] if item["recipe_type"] in allowed]
    response.headers["Cache-Control"] = "no-store"
    return result
