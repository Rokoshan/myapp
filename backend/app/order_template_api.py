"""Portal admin pages for order templates (where each material is ordered from).

GET    /api/v1/order-templates                      templates, sync status, items and per-material orderfrom
GET    /api/v1/order-templates/changes?limit=        change history (POS sync and supplier edits)
GET    /api/v1/order-templates/lookup?code=          name/unit of a material code (templates, then ingredient master)
POST   /api/v1/order-templates/supplier              {items: [{material_code, material_name, material_unit, note}]}
DELETE /api/v1/order-templates/supplier/{code}
PUT    /api/v1/order-templates/sources/{code}        {orderfrom}: choose the source of a material in several templates
DELETE /api/v1/order-templates/sources/{code}
GET    /api/v1/order-templates/unresolved          document materials with no resolved source
POST   /api/v1/order-templates/unresolved/assign   {items: [{material_code, orderfrom}]}: save many choices at once
GET    /api/v1/order-templates/unresolved/template.xlsx  Excel template of unresolved materials
POST   /api/v1/order-templates/unresolved/import   upload the filled template; validates only (nothing saved)
PUT    /api/v1/order-templates/manual-sources/{code} {orderfrom}: assign a material with no template
DELETE /api/v1/order-templates/manual-sources/{code}
POS templates are synced by python -m app.jobs.pos_order_template_job. Excel Power Query reads
/api/v1/material-order-from (X-API-Key) or the MySQL view material_order_from.
"""

import logging
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Path, Query, Request, Response, UploadFile
from pydantic import BaseModel, Field, StringConstraints
from pymongo.errors import PyMongoError

from app.food_cost_api import _ingredients, _json
from app.portal_auth import require_permission
from app.repositories.order_template_repository import OrderTemplateRepository, SourceAssignmentError
from app.repositories.recipe_repository import open_connection
from app.services import order_template_excel
from app.services.order_template_excel import MAX_ROWS
from app.services.order_templates import ORDERFROMS, POS_ORDERFROMS
from app.services.recipe_excel import ExcelRecipeError

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/order-templates", tags=["order-templates"])
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Text = Annotated[str, StringConstraints(strip_whitespace=True)]
OrderFrom = Literal["ck", "store", "market", "weekly", "supplier"]


class SupplierItemIn(BaseModel):
    material_code: Code
    material_name: Annotated[Text, Field(max_length=255)] = ""
    material_unit: Annotated[Text, Field(max_length=50)] = ""
    note: Annotated[Text, Field(max_length=500)] = ""


class SupplierItemsIn(BaseModel):
    items: list[SupplierItemIn] = Field(min_length=1, max_length=200)


class SourceIn(BaseModel):
    orderfrom: OrderFrom


@router.get("/unresolved")
def unresolved_materials(request: Request, response: Response):
    require_permission(request, admin=True)
    with open_connection() as connection:
        items = OrderTemplateRepository(connection).unresolved_document_materials()
    response.headers["Cache-Control"] = "no-store"
    return _json({"items": items})


class AssignmentIn(BaseModel):
    material_code: Code
    orderfrom: OrderFrom


class AssignmentsIn(BaseModel):
    items: list[AssignmentIn] = Field(min_length=1, max_length=MAX_ROWS)


@router.post("/unresolved/assign")
def assign_unresolved(request: Request, data: AssignmentsIn):
    """Save many source choices at once (one monthly snapshot refresh); all or nothing."""
    user = require_permission(request, admin=True)
    codes = [item.material_code for item in data.items]
    duplicates = sorted({code for code in codes if codes.count(code) > 1})
    if duplicates:
        raise HTTPException(422, "รหัสวัตถุดิบซ้ำ: " + ", ".join(duplicates))
    with open_connection() as connection:
        try:
            saved = OrderTemplateRepository(connection).assign_sources(
                [(item.material_code, item.orderfrom) for item in data.items], user["username"])
        except SourceAssignmentError as exc:
            raise HTTPException(422, [f"{code}: {message}" for code, message in exc.errors.items()]) from exc
    logger.info("Order sources assigned count=%s by=%s", saved, user["username"])
    return {"saved": saved}


@router.get("/unresolved/template.xlsx")
def unresolved_template(request: Request):
    require_permission(request, admin=True)
    with open_connection() as connection:
        items = OrderTemplateRepository(connection).unresolved_document_materials()
    return Response(order_template_excel.template_bytes(items), media_type=XLSX,
                    headers={"Content-Disposition": 'attachment; filename="order-from-unresolved.xlsx"',
                             "Cache-Control": "no-store"})


@router.post("/unresolved/import")
async def import_unresolved(request: Request, file: UploadFile):
    """Validate a filled template; returns rows to apply on the page (nothing is saved here)."""
    require_permission(request, admin=True)
    content = await file.read(order_template_excel.MAX_FILE_BYTES + 1)
    try:
        rows = order_template_excel.parse(content)
    except ExcelRecipeError as exc:
        raise HTTPException(422, str(exc)) from exc
    with open_connection() as connection:
        unresolved = {row["material_code"]: row
                      for row in OrderTemplateRepository(connection).unresolved_document_materials()}
    for row in rows:
        material = unresolved.get(row["material_code"]) if row["material_code"] else None
        if row["material_code"] and material is None:
            row["errors"].append("ไม่อยู่ในรายการยังไม่ระบุแหล่งสั่ง (อาจระบุแล้ว)")
        elif material and material["orderfrom_count"] and not row["errors"]:
            options = (material["orderfrom_options"] or "").split(",")
            if row["orderfrom"] not in options:
                row["errors"].append(f"orderfrom: ต้องเป็นหนึ่งใน {', '.join(options)}")
        row["material_name"] = material["material_name"] if material else None
        row["material_unit"] = material["material_unit"] if material else None
    valid = sum(1 for row in rows if not row["errors"])
    return {"items": rows, "valid": valid, "invalid": len(rows) - valid}


@router.put("/manual-sources/{material_code}")
def set_manual_source(request: Request, data: SourceIn,
                      material_code: Annotated[str, Path(min_length=1, max_length=100)]):
    user = require_permission(request, admin=True)
    code = material_code.strip()
    if not code:
        raise HTTPException(422, "ต้องระบุรหัสวัตถุดิบ")
    with open_connection() as connection:
        if not OrderTemplateRepository(connection).set_manual_source(code, data.orderfrom, user["username"]):
            raise HTTPException(422, "ไม่พบวัตถุดิบในเอกสาร หรือวัตถุดิบมี Template แล้ว")
    return {"material_code": code, "orderfrom": data.orderfrom}


@router.delete("/manual-sources/{material_code}", status_code=204)
def delete_manual_source(request: Request, material_code: Annotated[str, Path(min_length=1, max_length=100)]):
    require_permission(request, admin=True)
    with open_connection() as connection:
        if not OrderTemplateRepository(connection).delete_manual_source(material_code.strip()):
            raise HTTPException(404, "ไม่พบรายการ")
    return Response(status_code=204)


@router.get("")
def overview(request: Request, response: Response):
    require_permission(request, admin=True)
    with open_connection() as connection:
        repo = OrderTemplateRepository(connection)
        data = {"orderfroms": list(ORDERFROMS), "pos_orderfroms": list(POS_ORDERFROMS),
                "sync": repo.sync_status(), "items": repo.list_items(), "materials": repo.materials()}
    response.headers["Cache-Control"] = "no-store"
    return _json(data)


@router.get("/changes")
def changes(request: Request, response: Response, limit: Annotated[int, Query(ge=1, le=1000)] = 300):
    require_permission(request, admin=True)
    with open_connection() as connection:
        items = OrderTemplateRepository(connection).list_changes(limit)
    response.headers["Cache-Control"] = "no-store"
    return _json({"items": items})


@router.get("/lookup")
def lookup(request: Request, code: Annotated[str, Query(min_length=1, max_length=100)]):
    """Name/unit from an existing template row, else the ingredient master (unit = base unit name)."""
    require_permission(request, admin=True)
    code = code.strip()
    with open_connection() as connection:
        found = OrderTemplateRepository(connection).known_material(code)
    if found:
        return {"material_name": found["material_name"], "material_unit": found["material_unit"]}
    try:
        ingredient = _ingredients().find_ingredients([code]).get(code)
    except PyMongoError:
        logger.exception("Order template lookup failed code=%s", code)
        ingredient = None
    if not ingredient:
        return {"material_name": None, "material_unit": None}
    base = ingredient.get("baseUnit")
    unit = next((u.get("name") for u in ingredient.get("units") or [] if u.get("code") == base), None)
    return {"material_name": ingredient.get("name"), "material_unit": unit or base}


@router.post("/supplier")
def save_supplier(request: Request, data: SupplierItemsIn):
    user = require_permission(request, admin=True)
    codes = [item.material_code for item in data.items]
    duplicates = sorted({code for code in codes if codes.count(code) > 1})
    if duplicates:
        raise HTTPException(422, "รหัสวัตถุดิบซ้ำ: " + ", ".join(duplicates))
    items = [{"material_code": item.material_code, "material_name": item.material_name or None,
              "material_unit": item.material_unit or None, "note": item.note or None} for item in data.items]
    with open_connection() as connection:
        result = OrderTemplateRepository(connection).save_supplier_items(items, user["username"])
    logger.info("Supplier order template saved codes=%s by=%s", codes, user["username"])
    return result


@router.delete("/supplier/{material_code}", status_code=204)
def delete_supplier(request: Request, material_code: Annotated[str, Path(min_length=1, max_length=100)]):
    user = require_permission(request, admin=True)
    with open_connection() as connection:
        if not OrderTemplateRepository(connection).delete_supplier_item(material_code.strip(), user["username"]):
            raise HTTPException(404, "ไม่พบรายการ")
    return Response(status_code=204)


@router.put("/sources/{material_code}")
def set_source(request: Request, data: SourceIn, material_code: Annotated[str, Path(min_length=1, max_length=100)]):
    user = require_permission(request, admin=True)
    material_code = material_code.strip()
    with open_connection() as connection:
        if not OrderTemplateRepository(connection).set_source(material_code, data.orderfrom, user["username"]):
            raise HTTPException(422, f"วัตถุดิบ {material_code} ไม่อยู่ใน {data.orderfrom}")
    return {"material_code": material_code, "orderfrom": data.orderfrom}


@router.delete("/sources/{material_code}", status_code=204)
def clear_source(request: Request, material_code: Annotated[str, Path(min_length=1, max_length=100)]):
    require_permission(request, admin=True)
    with open_connection() as connection:
        if not OrderTemplateRepository(connection).clear_source(material_code.strip()):
            raise HTTPException(404, "ไม่พบรายการ")
    return Response(status_code=204)
