from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, StringConstraints

from app.food_cost_api import _ingredients, _json
from app.portal_auth import WASTE_BRANCH, WASTE_CK, require_permission
from app.repositories.food_cost_repository import FoodCostRepository
from app.repositories.recipe_repository import open_connection
from app.repositories.waste_repository import WasteRepository
from app.services.recipe_costing import find_unit, thai_date, to_decimal

router = APIRouter(prefix="/api/v1/waste", tags=["waste"])
CK = "CK"
Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Quantity = Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=3)]
DocumentDate = Annotated[date, Field(ge=date(1000, 1, 1), le=date(9999, 12, 30))]


class WasteLineIn(BaseModel):
    material_code: Code
    quantity: Quantity
    unit: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)] | None = None


class WasteSave(BaseModel):
    document_date: DocumentDate
    lines: list[WasteLineIn] = Field(min_length=1, max_length=200)


class WasteRevision(BaseModel):
    revision: int = Field(ge=1)


class WasteEdit(WasteSave, WasteRevision):
    pass


def _branches(user, connection):
    permissions = user["permissions"]
    result = [{"code": CK, "name": "Central Kitchen"}] if WASTE_CK in permissions else []
    if WASTE_BRANCH in permissions:
        for shop in FoodCostRepository(connection).sales_shops():
            code = str(shop["branch_key"])
            if code != CK and (user["admin"] or code in user["waste_branches"]):
                result.append({"code": code, "name": shop["branch_thai"] or shop["branch"] or code})
    return result


def _waste_user(request: Request):
    user = require_permission(request)
    if not {WASTE_CK, WASTE_BRANCH}.intersection(user["permissions"]):
        raise HTTPException(403, "ไม่มีสิทธิ์ใช้งาน Waste")
    return user


User = Annotated[dict, Depends(_waste_user)]


def _authorize(user, repo, branch):
    if branch not in {row["code"] for row in _branches(user, repo.connection)}:
        raise HTTPException(403, "ไม่มีสิทธิ์บันทึก Waste สำหรับสาขานี้")


def _document(repo, branch, doc_id, *, lock=False):
    row = repo.document(branch, doc_id, lock=lock)
    if row is None:
        raise HTTPException(404, "ไม่พบเอกสาร Waste")
    return row


STATUS_TEXT = {"CONFIRMED": "ยืนยันแล้ว", "CANCELLED": "ถูกยกเลิกแล้ว"}


def _check_revision(row, revision):
    if row["revision"] != revision:
        raise HTTPException(409, "เอกสารถูกแก้ไขแล้ว กรุณาเปิดเอกสารใหม่")


def _draft(repo, branch, doc_id, revision):
    row = _document(repo, branch, doc_id, lock=True)
    if row["status"] != "DRAFT":
        raise HTTPException(409, f"เอกสาร{STATUS_TEXT.get(row['status'], row['status'])} ไม่สามารถแก้ไขได้")
    _check_revision(row, revision)
    return row


def _result(repo, branch, doc_id):
    return _json({**_document(repo, branch, doc_id), "lines": repo.lines(doc_id)})


def _quotes(repo, ingredients, branch, codes, day):
    catalog = {row["material_code"]: row for row in repo.order_materials(codes)}
    master = ingredients.find_ingredients(codes)
    histories = ingredients.get_price_history_by_codes(codes, day)
    quotes = {}
    for code in codes:
        ingredient = master.get(code)
        item = catalog.get(code)
        if item is None and (branch != CK or ingredient is None):
            raise HTTPException(422, f"{code}: ไม่พบวัตถุดิบในรายการที่อนุญาต")
        if ingredient is None:
            raise HTTPException(422, f"{code}: ไม่พบข้อมูลหน่วยใน Ingredients")
        history = histories.get(code)
        if not history:
            raise HTTPException(422, f"{code}: ไม่พบราคาที่มีผล ณ วันที่ {day}")
        price = history[-1]
        base_quantity = to_decimal(price["baseQuantity"])
        amount = to_decimal(price["price"]["amount"])
        if base_quantity <= 0 or amount < 0 or price.get("baseUnit") != ingredient["baseUnit"]:
            raise HTTPException(422, f"{code}: ราคา หรือหน่วยฐานไม่ถูกต้อง")
        units = []
        for unit_code, unit_name, factor in _units(ingredient):
            unit_price = (amount / base_quantity * factor).quantize(Decimal("0.0001"), ROUND_HALF_UP)
            if unit_price < Decimal("1000000000000"):
                units.append({"code": unit_code, "name": unit_name, "unit_price": unit_price})
        if not units:
            raise HTTPException(422, f"{code}: ไม่พบหน่วยที่ใช้คำนวณราคา")
        # Default to the Order From unit when it is a known unit, otherwise the base unit.
        order_unit = ((item or {}).get("material_unit") or "").strip()
        default = find_unit(ingredient, order_unit) if order_unit else None
        selected = next((u for u in units if default and u["code"] == default[0]), units[0])
        quotes[code] = {"material_code": code, "material_name": (item or {}).get("material_name")
                        or ingredient.get("name") or code, "material_unit": selected["name"],
                        "unit": selected["code"], "unit_price": selected["unit_price"], "units": units,
                        "price_date": thai_date(price["effectiveAt"])}
    return quotes


def _units(ingredient):
    """(code, name, factorToBase) of every usable unit, base unit first."""
    base = (ingredient.get("baseUnit") or "").strip()
    result = [(base, base, Decimal(1))] if base else []
    for item in ingredient.get("units") or []:
        unit_code = (item.get("code") or "").strip()
        factor = to_decimal(item.get("factorToBase") or 0)
        if not unit_code or factor <= 0:
            continue
        name = (item.get("name") or "").strip() or unit_code
        if unit_code == base:
            result[0] = (base, name, factor)
        else:
            result.append((unit_code, name, factor))
    return result


def _line_unit(quote, unit):
    if not unit:
        return next(u for u in quote["units"] if u["code"] == quote["unit"])
    for item in quote["units"]:
        if unit in (item["code"], item["name"]):
            return item
    raise HTTPException(422, f"{quote['material_code']}: ไม่พบหน่วย {unit}")


def _priced_lines(repo, branch, data):
    codes = list(dict.fromkeys(line.material_code for line in data.lines))
    quotes = _quotes(repo, _ingredients(), branch, codes, data.document_date)
    lines = []
    total = Decimal(0)
    for line in data.lines:
        quote = quotes[line.material_code]
        unit = _line_unit(quote, line.unit)
        amount = (line.quantity * unit["unit_price"]).quantize(Decimal("0.01"), ROUND_HALF_UP)
        total += amount
        lines.append((line.material_code, quote["material_name"], unit["name"][:50], line.quantity,
                      unit["unit_price"], quote["price_date"], amount))
    if total >= Decimal("10000000000000000000000"):
        raise HTTPException(422, "ยอดรวมสูงเกินขอบเขต")
    return lines, total


@router.get("/branches")
def branches(user: User):
    with open_connection() as connection:
        return _branches(user, connection)


@router.get("/{branch}/materials")
def materials(branch: str, user: User):
    with open_connection() as connection:
        repo = WasteRepository(connection)
        _authorize(user, repo, branch)
        items = {row["material_code"]: row for row in repo.order_materials()}
        if branch == CK:
            for row in _ingredients().list_material_options():
                items.setdefault(row["code"], {"material_code": row["code"], "material_name": row.get("name"),
                                               "material_unit": None})
        return sorted(items.values(), key=lambda row: row["material_code"])


@router.get("/{branch}/price")
def price(branch: str, code: Code, day: DocumentDate, user: User):
    with open_connection() as connection:
        repo = WasteRepository(connection)
        _authorize(user, repo, branch)
        return _json(_quotes(repo, _ingredients(), branch, [code], day)[code])


@router.get("/{branch}/documents")
def documents(branch: str, start: DocumentDate, end: DocumentDate, user: User):
    if start > end:
        raise HTTPException(422, "ช่วงวันที่ไม่ถูกต้อง")
    with open_connection() as connection:
        repo = WasteRepository(connection)
        _authorize(user, repo, branch)
        return _json(repo.list_documents(branch, start, end))


@router.get("/{branch}/documents/{doc_id}")
def detail(branch: str, doc_id: int, user: User):
    with open_connection() as connection:
        repo = WasteRepository(connection)
        _authorize(user, repo, branch)
        return _result(repo, branch, doc_id)


@router.post("/{branch}/documents", status_code=201)
def create(branch: str, data: WasteSave, user: User):
    with open_connection() as connection:
        repo = WasteRepository(connection)
        _authorize(user, repo, branch)
        lines, total = _priced_lines(repo, branch, data)
        with repo.transaction():
            doc_id = repo.create_document(branch, data.document_date, total, user["username"])
            repo.replace_lines(doc_id, lines)
            return _result(repo, branch, doc_id)


@router.put("/{branch}/documents/{doc_id}")
def update(branch: str, doc_id: int, data: WasteEdit, user: User):
    with open_connection() as connection:
        repo = WasteRepository(connection)
        _authorize(user, repo, branch)
        # DDL commits implicitly, so prepare Order From tables before locking the draft.
        repo.ensure_tables()
        with repo.transaction():
            row = _draft(repo, branch, doc_id, data.revision)
            if row["document_date"] != data.document_date:
                raise HTTPException(422, "วันที่เอกสารเปลี่ยนไม่ได้หลังจากบันทึก")
            lines, total = _priced_lines(repo, branch, data)
            repo.update_document(doc_id, total, user["username"])
            repo.replace_lines(doc_id, lines)
            return _result(repo, branch, doc_id)


@router.post("/{branch}/documents/{doc_id}/confirm")
def confirm(branch: str, doc_id: int, data: WasteRevision, user: User):
    with open_connection() as connection:
        repo = WasteRepository(connection)
        _authorize(user, repo, branch)
        with repo.transaction():
            _draft(repo, branch, doc_id, data.revision)
            repo.confirm(doc_id, user["username"])
            result = _result(repo, branch, doc_id)
    return result


@router.post("/{branch}/documents/{doc_id}/cancel")
def cancel(branch: str, doc_id: int, data: WasteRevision, user: User):
    """Cancel a draft or confirmed document; it stays in the list with status CANCELLED."""
    with open_connection() as connection:
        repo = WasteRepository(connection)
        _authorize(user, repo, branch)
        with repo.transaction():
            row = _document(repo, branch, doc_id, lock=True)
            if row["status"] == "CANCELLED":
                raise HTTPException(409, "เอกสารถูกยกเลิกแล้ว")
            _check_revision(row, data.revision)
            repo.cancel(doc_id, user["username"])
            result = _result(repo, branch, doc_id)
    return result
