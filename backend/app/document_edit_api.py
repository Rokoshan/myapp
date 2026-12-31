"""Admin edits of POS documents (document_transactions), kept when the POS document import runs again.

GET    /api/v1/document-edits?year=&month=[&document_type=&branch=&q=&locked_only=]  documents of the month
GET    /api/v1/document-edits/materials?q=                                          materials for new lines
GET    /api/v1/document-edits/units?codes=&document_date=                           units (factorToBase) and
                                                                                    price-list unit prices
GET    /api/v1/document-edits/{document_no}                                         lines, lock and history
PUT    /api/v1/document-edits/{document_no}   {document_date, branch, reason, lines}   save and lock
DELETE /api/v1/document-edits/{document_no}                                         undo: restore POS lines, unlock

Saving replaces the document's lines in document_transactions (line_no renumbered from 1). Existing lines
(line_no given) keep their other columns and take the new qty, material_cost and (optional) material_unit, which
must be a unit of the ingredient (ingredients.units) when it changes; new lines (no line_no) need
material_code, material_name and material_unit and take the header columns of the document.
See app/repositories/document_overrides.py for the tables and how imports skip locked documents.
"""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from pydantic import BaseModel, Field, StringConstraints

from app.food_cost_api import _json, _month_range
from app.portal_auth import require_permission
from app.repositories.document_overrides import DocumentOverrideRepository
from app.repositories.recipe_repository import open_connection
from app.services.update_document_prices import _decimal, _price_on, _thai_date, find_unit

router = APIRouter(prefix="/api/v1/document-edits", tags=["document-edits"])


def _text(limit: int, min_length: int = 1):
    return Annotated[str, StringConstraints(strip_whitespace=True, min_length=min_length, max_length=limit)]


def _admin(request: Request) -> dict:
    return require_permission(request, admin=True)


Admin = Annotated[dict, Depends(_admin)]
DocumentNo = Annotated[str, Path(min_length=1, max_length=25)]
HEADER_KEYS = ('document_no', 'invoice_ref', 'document_ref', 'document_type', 'remark', 'from_branch')


class LineIn(BaseModel):
    line_no: Annotated[int, Field(ge=1)] | None = None
    material_code: _text(15) | None = None
    material_name: _text(255) | None = None
    material_unit: _text(25) | None = None
    qty: Annotated[Decimal, Field(max_digits=15, decimal_places=3)]
    material_cost: Annotated[Decimal, Field(ge=0, max_digits=15, decimal_places=2)]


class DocumentEdit(BaseModel):
    document_date: Annotated[date, Field(ge=date(2000, 1, 1), le=date(2100, 12, 31))]
    branch: _text(25)
    reason: _text(500, 0) | None = None
    lines: list[LineIn] = Field(min_length=1, max_length=3000)


def _edited_lines(current: list[dict], data: DocumentEdit) -> list[dict]:
    by_line = {row["line_no"]: row for row in current}
    header = {key: current[0][key] for key in HEADER_KEYS}
    used, rows = set(), []
    for position, line in enumerate(data.lines, 1):
        if line.line_no is None:
            if not (line.material_code and line.material_name and line.material_unit):
                raise HTTPException(422, f"บรรทัดใหม่ที่ {position}: ต้องระบุรหัส ชื่อ และหน่วยของวัตถุดิบ")
            row = {**header, "material_code": line.material_code, "material_name": line.material_name,
                   "material_unit": line.material_unit, "discount": None, "vat": None}
        else:
            if line.line_no not in by_line or line.line_no in used:
                raise HTTPException(422, f"ไม่พบบรรทัด {line.line_no} ในเอกสาร หรือส่งบรรทัดซ้ำ")
            used.add(line.line_no)
            row = dict(by_line[line.line_no])
            if line.material_unit:
                row["material_unit"] = line.material_unit
        row.update(line_no=position, qty=line.qty, material_cost=line.material_cost,
                   document_date=data.document_date, branch=data.branch)
        rows.append(row)
    return rows


def _ingredients(codes: list[str]) -> dict:
    from app.repositories.ingredient_repository import IngredientRepository
    return IngredientRepository().get_units_by_codes(codes)


def _price_history(codes: list[str], until: date) -> dict:
    from app.repositories.ingredient_repository import IngredientRepository
    return IngredientRepository().get_price_history_by_codes(codes, until)


def _unit_list(ingredient: dict) -> list[tuple[str, str, Decimal]]:
    """(unit name, unit code, factorToBase) of the ingredient; the base unit is included once."""
    units, seen = [], set()
    for item in ingredient.get("units") or []:
        name = (item.get("name") or item.get("code") or "").strip()
        if name and name not in seen and item.get("factorToBase") is not None:
            seen.add(name)
            units.append((name, (item.get("code") or name).strip(), _decimal(item["factorToBase"])))
    base = (ingredient.get("baseUnit") or "").strip()
    if base and base not in seen:
        units.insert(0, (base, base, Decimal(1)))
    return units


def _check_units(current: list[dict], data: "DocumentEdit") -> None:
    """Changed units of existing lines must be units of the ingredient (new lines keep their POS units)."""
    by_line = {row["line_no"]: row for row in current}
    changed = {(by_line[line.line_no]["material_code"], line.material_unit) for line in data.lines
               if line.line_no in by_line and line.material_unit
               and line.material_unit != by_line[line.line_no]["material_unit"]}
    if not changed:
        return
    ingredients = _ingredients(sorted({code for code, _ in changed}))
    for code, unit in sorted(changed):
        if find_unit(ingredients.get(code) or {}, unit) is None:
            raise HTTPException(422, f"หน่วย {unit} ไม่มีในวัตถุดิบ {code}")


@router.get("")
def list_documents(response: Response, _: Admin, year: Annotated[int, Query(ge=2000, le=2100)],
                   month: Annotated[int, Query(ge=1, le=12)], document_type: str | None = None,
                   branch: str | None = None, q: Annotated[str | None, Query(max_length=50)] = None,
                   locked_only: bool = False):
    response.headers["Cache-Control"] = "no-store"
    with open_connection() as connection:
        repo = DocumentOverrideRepository(connection)
        repo.ensure_tables()
        documents = repo.list_documents(*_month_range(year, month),
                                        document_type=document_type or None, branch=branch or None,
                                        q=(q or "").strip() or None, locked_only=locked_only)
        return _json({"document_types": repo.document_types(), "branches": repo.branches(),
                      "documents": documents})


@router.get("/materials")
def materials(_: Admin, q: Annotated[str, Query(min_length=1, max_length=50)]):
    with open_connection() as connection:
        return _json({"items": DocumentOverrideRepository(connection).materials(q.strip())})


@router.get("/units")
def units(_: Admin, codes: Annotated[str, Query(min_length=1, max_length=4000)],
          document_date: Annotated[date, Query(ge=date(2000, 1, 1), le=date(2100, 12, 31))]):
    """Units of the materials with factorToBase and the unit price of the price list on document_date
    (null without a price), as update_document_prices prices document lines."""
    wanted = sorted({code.strip() for code in codes.split(",") if code.strip()})[:500]
    ingredients = _ingredients(wanted)
    history = _price_history(wanted, document_date)
    items = {}
    for code in wanted:
        ingredient = ingredients.get(code)
        if ingredient is None:
            continue
        docs = history.get(code, [])
        price = _price_on(docs, [_thai_date(doc["effectiveAt"]) for doc in docs], document_date)
        base_price = None
        if price is not None and _decimal(price["baseQuantity"]) > 0:
            base_price = _decimal(price["price"]["amount"]) / _decimal(price["baseQuantity"])
        items[code] = [{"unit": name, "code": unit_code, "factor": factor,
                        "unit_price": None if base_price is None
                        else (base_price * factor).quantize(Decimal("0.01"), ROUND_HALF_UP)}
                       for name, unit_code, factor in _unit_list(ingredient)]
    return _json({"items": items})


@router.get("/{document_no:path}")
def get_document(response: Response, _: Admin, document_no: DocumentNo):
    response.headers["Cache-Control"] = "no-store"
    with open_connection() as connection:
        repo = DocumentOverrideRepository(connection)
        repo.ensure_tables()
        lines = repo.lines(document_no)
        if not lines:
            raise HTTPException(404, "ไม่พบเอกสาร")
        return _json({"lines": lines, "override": repo.override(document_no), "history": repo.history(document_no)})


@router.put("/{document_no:path}")
def save_document(user: Admin, document_no: DocumentNo, data: DocumentEdit):
    with open_connection() as connection:
        repo = DocumentOverrideRepository(connection)
        repo.ensure_tables()
        if data.branch not in repo.branches():
            raise HTTPException(422, f"ไม่พบสาขา {data.branch}")
        if any(line.material_unit and line.line_no is not None for line in data.lines):
            _check_units(repo.lines(document_no), data)
        with repo.transaction():
            current = repo.lines(document_no, for_update=True)
            if not current:
                raise HTTPException(404, "ไม่พบเอกสาร")
            rows = _edited_lines(current, data)
            locked = repo.override(document_no, for_update=True)
            repo.save_override(document_no, None if locked else current, data.reason or None, user["username"])
            repo.replace_lines(document_no, rows)
            repo.add_history(document_no, "edit", data.reason or None, current, rows, user["username"])
    return {"document_no": document_no, "lines": len(rows)}


@router.delete("/{document_no:path}")
def undo_document(user: Admin, document_no: DocumentNo):
    with open_connection() as connection:
        repo = DocumentOverrideRepository(connection)
        repo.ensure_tables()
        with repo.transaction():
            locked = repo.override(document_no, for_update=True)
            if locked is None:
                raise HTTPException(404, "เอกสารนี้ไม่ได้ถูกแก้ไข")
            current = repo.lines(document_no, for_update=True)
            repo.replace_lines(document_no, locked["original"])
            repo.delete_override(document_no)
            repo.add_history(document_no, "undo", None, current, locked["original"], user["username"])
    return {"document_no": document_no, "lines": len(locked["original"])}
