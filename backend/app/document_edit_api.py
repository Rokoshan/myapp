"""Admin edits of POS documents (document_transactions), kept when the POS document import runs again.

GET    /api/v1/document-edits?year=&month=[&document_type=&branch=&q=&locked_only=]  documents of the month
GET    /api/v1/document-edits/materials?q=                                          materials for new lines
GET    /api/v1/document-edits/{document_no}                                         lines, lock and history
PUT    /api/v1/document-edits/{document_no}   {document_date, branch, reason, lines}   save and lock
DELETE /api/v1/document-edits/{document_no}                                         undo: restore POS lines, unlock

Saving replaces the document's lines in document_transactions (line_no renumbered from 1). Existing lines
(line_no given) keep their other columns and take the new qty and material_cost; new lines (no line_no) need
material_code, material_name and material_unit and take the header columns of the document.
See app/repositories/document_overrides.py for the tables and how imports skip locked documents.
"""

from datetime import date
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from pydantic import BaseModel, Field, StringConstraints

from app.food_cost_api import _json, _month_range
from app.portal_auth import require_permission
from app.repositories.document_overrides import DocumentOverrideRepository
from app.repositories.recipe_repository import open_connection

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
        row.update(line_no=position, qty=line.qty, material_cost=line.material_cost,
                   document_date=data.document_date, branch=data.branch)
        rows.append(row)
    return rows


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


@router.get("/{document_no}")
def get_document(response: Response, _: Admin, document_no: DocumentNo):
    response.headers["Cache-Control"] = "no-store"
    with open_connection() as connection:
        repo = DocumentOverrideRepository(connection)
        repo.ensure_tables()
        lines = repo.lines(document_no)
        if not lines:
            raise HTTPException(404, "ไม่พบเอกสาร")
        return _json({"lines": lines, "override": repo.override(document_no), "history": repo.history(document_no)})


@router.put("/{document_no}")
def save_document(user: Admin, document_no: DocumentNo, data: DocumentEdit):
    with open_connection() as connection:
        repo = DocumentOverrideRepository(connection)
        repo.ensure_tables()
        if data.branch not in repo.branches():
            raise HTTPException(422, f"ไม่พบสาขา {data.branch}")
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


@router.delete("/{document_no}")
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
