"""Accounting invoices for the accounting department (portal admin only); see app/services/accounting_invoice.py.

GET  /api/v1/accounting-invoices/options                 selling branches and active parties (issuer/customer)
POST /api/v1/accounting-invoices/preview                 {year, month, branchkeys} sheets, exclusions, blockers
POST /api/v1/accounting-invoices/issue                   {year, month, issue_date, branches: [{branchkey,
                                                          issuer_id, customer_id}]} issue every set, all or none
GET  /api/v1/accounting-invoices?year=&month=            invoices of the month with their receipts
GET  /api/v1/accounting-invoices/invoices/{id}/pdf       PDF frozen at issue time
GET  /api/v1/accounting-invoices/sets/{id}/pdf           issued (not cancelled) invoices of a set in one PDF
POST /api/v1/accounting-invoices/invoices/{id}/replace   {issue_date, reason, issuer_id?, customer_id?}
POST /api/v1/accounting-invoices/invoices/{id}/receipt   {issue_date, note?}
GET  /api/v1/accounting-invoices/receipts/{id}/pdf       receipt PDF frozen at issue time
GET|PUT /api/v1/accounting-invoices/settings/sheets      accountingCategory -> sheet 1-5
GET|PUT /api/v1/accounting-invoices/settings/units       invoice unit per material (default Order From unit)
"""

import logging
from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from playwright.async_api import Error as PlaywrightError
from pydantic import BaseModel, Field, StringConstraints

from app.food_cost_api import _ingredients, _json, _month_range
from app.portal_auth import require_permission
from app.repositories.accounting_invoice_repository import AccountingInvoiceRepository
from app.repositories.food_cost_repository import FoodCostRepository
from app.repositories.pnl_equipment_repository import PnlEquipmentRepository
from app.repositories.recipe_repository import open_connection
from app.repositories.waste_repository import WasteRepository
from app.services.accounting_invoice import (
    CATEGORY_SHEETS, NO_CATEGORY, InvoiceError, build_branch, invoice_no, issue_receipt, issue_sets,
    party_snapshot, replace_invoice,
)
from app.services.accounting_invoice_pdf import (
    documents_html, invoice_sections, receipt_sections, render_documents_pdf,
)
from app.services.recipe_costing import find_unit
from app.services.recipe_service import thai_today

router = APIRouter(prefix="/api/v1/accounting-invoices", tags=["accounting-invoices"])
logger = logging.getLogger(__name__)
UNIT_MATERIALS_DAYS = 400


def _admin(request: Request) -> dict:
    return require_permission(request, admin=True)


Admin = Annotated[dict, Depends(_admin)]
RowId = Annotated[int, Path(ge=1)]
Year = Annotated[int, Field(ge=2000, le=2100)]
Month = Annotated[int, Field(ge=1, le=12)]
IssueDate = Annotated[date, Field(ge=date(2000, 1, 1), le=date(2100, 12, 31))]
BranchKey = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=10)]


class PreviewIn(BaseModel):
    year: Year
    month: Month
    branchkeys: list[BranchKey] = Field(min_length=1, max_length=50)


class IssueBranch(BaseModel):
    branchkey: BranchKey
    issuer_id: int
    customer_id: int


class IssueIn(BaseModel):
    year: Year
    month: Month
    issue_date: IssueDate
    branches: list[IssueBranch] = Field(min_length=1, max_length=50)


class ReplaceIn(BaseModel):
    issue_date: IssueDate
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    issuer_id: int | None = None
    customer_id: int | None = None


class ReceiptIn(BaseModel):
    issue_date: IssueDate
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None


class SheetIn(BaseModel):
    category: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]
    sheet_no: Annotated[int, Field(ge=min(CATEGORY_SHEETS), le=max(CATEGORY_SHEETS))] | None


class SheetsIn(BaseModel):
    items: list[SheetIn] = Field(min_length=1, max_length=500)


class UnitIn(BaseModel):
    material_code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    display_unit: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)] | None


class UnitsIn(BaseModel):
    items: list[UnitIn] = Field(min_length=1, max_length=2000)


def _branches(connection) -> dict[str, dict]:
    """{branchkey: {branchkey, name, branch}}; branch is the shopinfo.branch name used by document_transactions."""
    return {str(shop["branch_key"]): {"branchkey": str(shop["branch_key"]),
                                      "name": shop["branch_thai"] or shop["branch"] or shop["short_name"],
                                      "branch": shop["branch"]}
            for shop in FoodCostRepository(connection).sales_shops()}


def _pick_branches(connection, keys: list[str]) -> list[dict]:
    branches = _branches(connection)
    missing = [key for key in keys if key not in branches]
    if missing:
        raise HTTPException(422, f"ไม่พบสาขา {', '.join(missing)}")
    return [branches[key] for key in dict.fromkeys(keys)]


def _compute(connection, branches: list[dict], year: int, month: int) -> dict[str, dict]:
    """{branchkey: build_branch result} from the current data of the month."""
    start, end = _month_range(year, month)
    repo = AccountingInvoiceRepository(connection)
    sheet_map = repo.sheet_map()
    settings = {code: row["display_unit"] for code, row in repo.display_units().items()}
    rows = {branch["branchkey"]: repo.document_rows(branch["branch"], start, end) for branch in branches}
    codes = sorted({row["material_code"].strip() for items in rows.values() for row in items})
    ingredients_repo = _ingredients()
    ingredients = ingredients_repo.find_ingredients(codes) if codes else {}
    categories = ingredients_repo.find_accounting_categories(codes)
    order_units = {row["material_code"]: row["material_unit"]
                   for row in WasteRepository(connection).order_materials(codes)} if codes else {}
    equipment = PnlEquipmentRepository(connection)
    results = {}
    for branch in branches:
        lines = sorted(equipment.list_equipment(start, end, branch["branchkey"]),
                       key=lambda row: (row["entry_date"], row["id"]))
        results[branch["branchkey"]] = build_branch(rows[branch["branchkey"]], lines, ingredients, categories,
                                                    sheet_map, settings, order_units)
    return results


def _render_invoices(payloads: list[dict]) -> list[bytes]:
    return render_documents_pdf([documents_html(p["doc_no"], invoice_sections([p])) for p in payloads])


def _render_receipts(payloads: list[dict]) -> list[bytes]:
    return render_documents_pdf([documents_html(p["doc_no"], receipt_sections(p)) for p in payloads])


def _run(action):
    try:
        return action()
    except InvoiceError as exc:
        raise HTTPException(exc.status, exc.message) from exc
    except (PlaywrightError, TimeoutError) as exc:
        logger.exception("Accounting invoice PDF rendering failed")
        raise HTTPException(500, "สร้าง PDF ไม่สำเร็จ ยังไม่ได้บันทึกเอกสาร") from exc


def _pdf(content: bytes | None, filename: str) -> Response:
    if not content:
        raise HTTPException(404, "ไม่พบไฟล์ PDF")
    return Response(content, media_type="application/pdf", headers={
        "Cache-Control": "no-store", "Content-Disposition": f'attachment; filename="{filename}"'})


@router.get("/options")
def options(response: Response, _: Admin):
    with open_connection() as connection:
        branches = [{"branchkey": b["branchkey"], "name": b["name"]} for b in _branches(connection).values()]
        parties = AccountingInvoiceRepository(connection).parties()
    response.headers["Cache-Control"] = "no-store"
    return _json({"branches": branches, "parties": parties, "today": thai_today()})


@router.post("/preview")
def preview(_: Admin, data: PreviewIn):
    with open_connection() as connection:
        branches = _pick_branches(connection, data.branchkeys)
        existing = set(AccountingInvoiceRepository(connection).existing_sets(data.year, data.month))
        results = _compute(connection, branches, data.year, data.month)
    items = []
    for branch in branches:
        result = results[branch["branchkey"]]
        for seq, sheet in enumerate(result["sheets"], 1):
            sheet["doc_no"] = _run(lambda: invoice_no(branch["branchkey"], data.year, data.month, seq))
        items.append({"branch": {"branchkey": branch["branchkey"], "name": branch["name"]},
                      "issued": branch["branchkey"] in existing, **result})
    return _json({"year": data.year, "month": data.month, "branches": items})


@router.post("/issue", status_code=201)
def issue(user: Admin, data: IssueIn):
    with open_connection() as connection:
        repo = AccountingInvoiceRepository(connection)
        parties = repo.parties()
        branches = _pick_branches(connection, [item.branchkey for item in data.branches])
        if len(branches) != len(data.branches):
            raise HTTPException(422, "เลือกสาขาซ้ำ")
        results = _compute(connection, branches, data.year, data.month)

        def action():
            requests = [{"branch": {"branchkey": branch["branchkey"], "name": branch["name"]},
                         "result": results[branch["branchkey"]],
                         "issuer": party_snapshot(parties, item.issuer_id, "issuer"),
                         "customer": party_snapshot(parties, item.customer_id, "customer")}
                        for branch, item in zip(branches, data.branches)]
            return issue_sets(repo, requests, data.year, data.month, data.issue_date, user["username"],
                              _render_invoices)

        return {"invoices": _run(action)}


@router.get("")
def list_invoices(response: Response, _: Admin, year: Annotated[int, Query(ge=2000, le=2100)],
                  month: Annotated[int, Query(ge=1, le=12)]):
    with open_connection() as connection:
        rows = AccountingInvoiceRepository(connection).period_invoices(year, month)
    response.headers["Cache-Control"] = "no-store"
    return _json({"invoices": rows})


@router.get("/invoices/{invoice_id}/pdf", response_class=Response, responses={200: {"content": {"application/pdf": {}}}})
def invoice_pdf(_: Admin, invoice_id: RowId):
    with open_connection() as connection:
        row = AccountingInvoiceRepository(connection).invoice_pdf(invoice_id)
    if row is None:
        raise HTTPException(404, "ไม่พบใบแจ้งหนี้")
    return _pdf(row["pdf"], f"{row['doc_no']}.pdf")


@router.get("/sets/{set_id}/pdf", response_class=Response, responses={200: {"content": {"application/pdf": {}}}})
def set_pdf(_: Admin, set_id: RowId):
    with open_connection() as connection:
        repo = AccountingInvoiceRepository(connection)
        invoice_set = repo.invoice_set(set_id)
        payloads = repo.set_payloads(set_id) if invoice_set else []
    if not payloads:
        raise HTTPException(404, "ไม่พบเอกสารในชุดนี้")
    title = f"{payloads[0]['doc_no'].rsplit('-', 1)[0]}"
    pdf = _run(lambda: render_documents_pdf([documents_html(title, invoice_sections(payloads))])[0])
    return _pdf(pdf, f"{title}-set.pdf")


@router.post("/invoices/{invoice_id}/replace", status_code=201)
def replace(user: Admin, invoice_id: RowId, data: ReplaceIn):
    with open_connection() as connection:
        repo = AccountingInvoiceRepository(connection)
        repo.ensure_tables()
        old = repo.invoice(invoice_id)
        if old is None:
            raise HTTPException(404, "ไม่พบใบแจ้งหนี้")
        parties = repo.parties()
        branch = _pick_branches(connection, [old["branchkey"]])[0]
        result = _compute(connection, [branch], old["period_year"], old["period_month"])[branch["branchkey"]]
        return _run(lambda: replace_invoice(
            repo, invoice_id, result,
            party_snapshot(parties, data.issuer_id, "issuer") if data.issuer_id else None,
            party_snapshot(parties, data.customer_id, "customer") if data.customer_id else None,
            data.issue_date, data.reason, user["username"], _render_invoices))


@router.post("/invoices/{invoice_id}/receipt", status_code=201)
def receipt(user: Admin, invoice_id: RowId, data: ReceiptIn):
    with open_connection() as connection:
        repo = AccountingInvoiceRepository(connection)
        repo.ensure_tables()
        return _run(lambda: issue_receipt(repo, invoice_id, data.issue_date, data.note, user["username"],
                                          _render_receipts))


@router.get("/receipts/{receipt_id}/pdf", response_class=Response, responses={200: {"content": {"application/pdf": {}}}})
def receipt_pdf(_: Admin, receipt_id: RowId):
    with open_connection() as connection:
        row = AccountingInvoiceRepository(connection).receipt_pdf(receipt_id)
    if row is None:
        raise HTTPException(404, "ไม่พบใบเสร็จ")
    return _pdf(row["pdf"], f"{row['doc_no']}.pdf")


@router.get("/settings/sheets")
def sheet_settings(response: Response, _: Admin):
    """Every accountingCategory of the ingredients, "" for none, and saved ones, with their sheet."""
    with open_connection() as connection:
        saved = AccountingInvoiceRepository(connection).sheet_map()
    categories = sorted(set(_ingredients().accounting_categories()) | set(saved) | {NO_CATEGORY})
    response.headers["Cache-Control"] = "no-store"
    return {"sheets": list(CATEGORY_SHEETS),
            "items": [{"category": category, "sheet_no": saved.get(category)} for category in categories]}


@router.put("/settings/sheets")
def save_sheet_settings(user: Admin, data: SheetsIn):
    with open_connection() as connection:
        AccountingInvoiceRepository(connection).save_sheet_map(
            [{"category": item.category, "sheet_no": item.sheet_no} for item in data.items], user["username"])
    return {"saved": len(data.items)}


def _units(ingredient: dict | None) -> list[dict]:
    if not ingredient:
        return []
    base = (ingredient.get("baseUnit") or "").strip()
    units = [{"unit": base, "factor": "1"}] if base else []
    for item in ingredient.get("units") or []:
        name = (item.get("name") or item.get("code") or "").strip()
        found = find_unit(ingredient, name) if name and name != base else None
        if found:
            units.append({"unit": name, "factor": found[2]})
    return units


@router.get("/settings/units")
def unit_settings(response: Response, _: Admin):
    """Materials of receipts/transfers in the last UNIT_MATERIALS_DAYS days and those with a saved unit."""
    with open_connection() as connection:
        repo = AccountingInvoiceRepository(connection)
        saved = repo.display_units()
        names = {row["material_code"].strip(): row["material_name"]
                 for row in repo.document_materials(thai_today() - timedelta(days=UNIT_MATERIALS_DAYS))}
        codes = sorted(names.keys() | saved.keys())
        order = {row["material_code"]: row["material_unit"]
                 for row in WasteRepository(connection).order_materials(codes)} if codes else {}
    ingredients = _ingredients().find_ingredients(codes) if codes else {}
    response.headers["Cache-Control"] = "no-store"
    return _json([{
        "material_code": code, "material_name": names.get(code) or (ingredients.get(code) or {}).get("name"),
        "base_unit": (ingredients.get(code) or {}).get("baseUnit"), "order_unit": order.get(code),
        "display_unit": (saved.get(code) or {}).get("display_unit"),
        "updated_by": (saved.get(code) or {}).get("updated_by"), "updated_at": (saved.get(code) or {}).get("updated_at"),
        "units": _units(ingredients.get(code))} for code in codes])


@router.put("/settings/units")
def save_unit_settings(user: Admin, data: UnitsIn):
    """Save all items or none; a unit must convert for the ingredient (null resets to the Order From unit)."""
    items = {item.material_code: item.display_unit for item in data.items}
    ingredients = _ingredients().find_ingredients(sorted(items)) if any(items.values()) else {}
    errors = {code: f"หน่วย {unit} ไม่มีในวัตถุดิบ" for code, unit in items.items()
              if unit and not (ingredients.get(code) and find_unit(ingredients[code], unit))}
    if errors:
        raise HTTPException(422, {"message": "บันทึกไม่สำเร็จ", "errors": errors})
    with open_connection() as connection:
        AccountingInvoiceRepository(connection).save_display_units(
            [{"material_code": code, "display_unit": unit} for code, unit in items.items()], user["username"])
    return {"saved": len(items)}
