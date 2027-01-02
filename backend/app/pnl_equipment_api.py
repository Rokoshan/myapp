"""Restaurant equipment records for the branch P&L (portal admin only): items bought outside the purchasing
system, entered per branch and date with name, quantity, optional unit, price, total and whether the total includes VAT.
The P&L books them in exp_equipment before VAT (total / 1.07 for rows with VAT).

GET    /api/v1/pnl-equipment?year=&month=[&branchkey=]   rows of the month and the selling branches
POST   /api/v1/pnl-equipment                             {branchkey, entry_date, items: [...]} create rows
PUT    /api/v1/pnl-equipment/{id}                        update a row
DELETE /api/v1/pnl-equipment/{id}                        delete a row
"""

from datetime import date
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from pydantic import BaseModel, Field, StringConstraints

from app.food_cost_api import _json, _month_range
from app.portal_auth import require_permission
from app.repositories.food_cost_repository import FoodCostRepository
from app.repositories.pnl_equipment_repository import PnlEquipmentRepository
from app.repositories.recipe_repository import open_connection

router = APIRouter(prefix="/api/v1/pnl-equipment", tags=["pnl-equipment"])
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]


def _admin(request: Request) -> dict:
    return require_permission(request, admin=True)


Admin = Annotated[dict, Depends(_admin)]
RowId = Annotated[int, Path(ge=1)]


class EquipmentItem(BaseModel):
    item_name: Text
    quantity: Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=3)]
    unit: Annotated[str, StringConstraints(strip_whitespace=True, max_length=25)] | None = None
    unit_price: Annotated[Decimal, Field(ge=0, max_digits=14, decimal_places=2)]
    total: Annotated[Decimal, Field(ge=0, max_digits=14, decimal_places=2)]
    has_vat: bool = False
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None


class EquipmentHead(BaseModel):
    branchkey: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=10)]
    entry_date: Annotated[date, Field(ge=date(2000, 1, 1), le=date(2100, 12, 31))]


class EquipmentIn(EquipmentHead, EquipmentItem):
    pass


class EquipmentBatch(EquipmentHead):
    items: list[EquipmentItem] = Field(min_length=1, max_length=200)


def _branches(connection) -> list[dict]:
    return [{"branchkey": str(s["branch_key"]), "name": s["branch_thai"] or s["branch"] or s["short_name"]}
            for s in FoodCostRepository(connection).sales_shops()]


def _check_branch(branchkey: str, connection) -> None:
    if branchkey not in {b["branchkey"] for b in _branches(connection)}:
        raise HTTPException(422, f"ไม่พบสาขา {branchkey}")


def _row(head: EquipmentHead, item: EquipmentItem) -> dict:
    return {"branchkey": head.branchkey, "entry_date": head.entry_date, **item.model_dump(),
            "unit": item.unit or None, "note": item.note or None}


@router.get("")
def list_rows(response: Response, _: Admin, year: Annotated[int, Query(ge=2000, le=2100)],
              month: Annotated[int, Query(ge=1, le=12)], branchkey: str | None = None):
    response.headers["Cache-Control"] = "no-store"
    with open_connection() as connection:
        rows = PnlEquipmentRepository(connection).list_equipment(*_month_range(year, month), branchkey or None)
        return _json({"branches": _branches(connection), "items": rows})


@router.post("", status_code=201)
def create_rows(user: Admin, data: EquipmentBatch):
    with open_connection() as connection:
        _check_branch(data.branchkey, connection)
        repo = PnlEquipmentRepository(connection)
        repo.ensure_equipment_table()
        with repo.transaction():
            ids = [repo.create_equipment(_row(data, item), user["username"]) for item in data.items]
    return {"ids": ids}


@router.put("/{row_id}")
def update_row(user: Admin, row_id: RowId, data: EquipmentIn):
    with open_connection() as connection:
        _check_branch(data.branchkey, connection)
        repo = PnlEquipmentRepository(connection)
        if repo.get_equipment(row_id) is None:
            raise HTTPException(404, "ไม่พบรายการ")
        with repo.transaction():
            repo.update_equipment(row_id, _row(data, data), user["username"])
    return {"id": row_id}


@router.delete("/{row_id}", status_code=204)
def delete_row(_: Admin, row_id: RowId):
    with open_connection() as connection:
        repo = PnlEquipmentRepository(connection)
        repo.ensure_equipment_table()
        with repo.transaction():
            if not repo.delete_equipment(row_id):
                raise HTTPException(404, "ไม่พบรายการ")
