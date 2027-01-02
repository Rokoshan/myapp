"""Admin-only Excel import for P&L closing-stock mockups.

Confirmed imports email a summary to ENDING_MOCKUP_ERROR_TO (defaults to EMAIL).
Unresolved costs and import errors are attached as a PDF; previews send no email.
"""

import logging
from collections import Counter
from datetime import datetime, timedelta
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile

from app.jobs.pnl_report_refresh import refresh_pnl_report
from app.jobs.pos_ending_mockup_job import price_rows
from app.portal_auth import require_admin
from app.repositories.ending_mockup_repository import EndingMockupRepository
from app.repositories.recipe_repository import open_connection
from app.services import ending_mockup_excel
from app.services.recipe_excel import MAX_FILE_BYTES, ExcelRecipeError
from app.services.report_pdf import render_report_pdf
from app.services.sending_email import EmailSender, recipients_from_env
from app.services.update_document_prices import REASON_LABELS

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/ending-mockup", tags=["ending-mockup"], dependencies=[Depends(require_admin)])
WorkbookFile = Annotated[UploadFile, File()]


@router.get("/template.xlsx")
def template():
    return Response(
        ending_mockup_excel.template_bytes(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="ending_mockup_template.xlsx"', "Cache-Control": "no-store"},
    )


def _import(file: UploadFile, *, commit: bool, actor: str = "") -> dict:
    if not (file.filename or "").lower().endswith(".xlsx"):
        raise HTTPException(422, "รองรับเฉพาะไฟล์ .xlsx")
    try:
        groups, errors = ending_mockup_excel.parse(
            file.file.read(MAX_FILE_BYTES + 1), datetime.now(ZoneInfo("Asia/Bangkok")).date(),
        )
    except ExcelRecipeError as exc:
        raise HTTPException(422, str(exc)) from exc

    with open_connection() as connection:
        repo = EndingMockupRepository(connection)
        branches = {row["branch_key"]: row["branch_name"] for row in repo.list_branches()
                    if row["branch_key"] != "1"}
        invalid = {branch for snapshots in groups.values() for branch in snapshots if branch not in branches}
        errors.extend(f"ไม่พบรหัสสาขาขาย {branch}" for branch in sorted(invalid))
        items = {
            (ending, branch): {"ending_date": ending, "branchkey": branch, "branch_name": branches.get(branch),
                               "rows": len(lines), "status": "ready", "unpriced": 0}
            for ending, snapshots in sorted(groups.items()) for branch, lines in sorted(snapshots.items())
        }
        if not commit:
            return {"items": list(items.values()), "errors": errors, "committed": False}
        if errors:
            raise HTTPException(422, errors)

        repo.ensure_tables()
        pending = {}
        years = set()
        try:
            for ending, snapshots in sorted(groups.items()):
                keys, finalized = repo.pending_branches(ending, set(snapshots), include_manual=True)
                affected = {ending.year, (ending + timedelta(days=1)).year}
                if finalized:
                    years.update(affected)
                for branch in snapshots.keys() - keys:
                    items[(ending, branch)]["status"] = "final"
                if keys:
                    pending[ending] = {branch: snapshots[branch] for branch in sorted(keys)}
            price_issues = {
                ending: price_rows(ending, snapshots)
                for ending, snapshots in pending.items()
            }
            for ending, snapshots in pending.items():
                unpriced_counts = Counter(issue.branch for issue in price_issues[ending])
                for branch, rows in snapshots.items():
                    unpriced = unpriced_counts[branch]
                    saved, previous = repo.replace(ending, branch, rows, unpriced, manual=True)
                    if saved:
                        years.update((ending.year, (ending + timedelta(days=1)).year))
                        items[(ending, branch)].update(status="saved", unpriced=unpriced)
                        logger.info("Ending mockup Excel replaced actor=%s ending_date=%s branch=%s "
                                    "previous_rows=%s rows=%d unpriced=%d",
                                    actor, ending, branch, previous, len(rows), unpriced)
                    else:
                        items[(ending, branch)]["status"] = "final"
        except Exception as exc:
            logger.exception("Ending mockup Excel import failed actor=%s", actor)
            saved_count = sum(item["status"] == "saved" for item in items.values())
            raise HTTPException(500, f"นำเข้าไม่ครบ: บันทึกแล้ว {saved_count} ชุด กรุณาตรวจสอบ Log") from exc
        finally:
            if years:
                refresh_pnl_report(years)
    unresolved = [
        {"ending_date": ending.isoformat(), "branchkey": issue.branch, "material_code": issue.material_code,
         "material_name": issue.material_name, "unit": issue.material_unit,
         "reason": REASON_LABELS.get(issue.reason, issue.reason), "detail": issue.detail}
        for ending, issues in price_issues.items() for issue in issues
        if items[(ending, issue.branch)]["status"] == "saved"
    ]
    return {"items": list(items.values()), "errors": [], "committed": True, "price_issues": unresolved}


def _send_import_email(result: dict, errors: list[str]) -> str:
    items = result.get("items", [])
    issues = result.get("price_issues", [])
    saved = sum(item["status"] == "saved" for item in items)
    skipped = sum(item["status"] == "final" for item in items)
    subject = "[Ending Mockup Excel] " + ("นำเข้าไม่สำเร็จ" if errors else "สรุปการนำเข้า")
    if errors:
        summary = f"พบข้อผิดพลาด {len(errors)} รายการ\n" + "\n".join(errors[:5])
    else:
        periods = ", ".join(sorted({item["ending_date"].strftime("%m/%Y") for item in items}))
        summary = f"งวด {periods}\nบันทึก {saved} ชุด · ข้าม {skipped} ชุด · ตีราคาไม่ได้ {len(issues)} รายการ"
    summary += "\nดู Log เพิ่มเติมได้ที่ logs/api.log"
    sections = []
    if errors:
        sections.append(("ข้อผิดพลาด", ["รายละเอียด"], [(error,) for error in errors]))
    if issues:
        columns = ("ending_date", "branchkey", "material_code", "material_name", "unit", "reason", "detail")
        sections.append(("รายการที่ตีราคาต้นทุนไม่ได้", ["งวด", "สาขา", "รหัสสินค้า", "ชื่อสินค้า", "หน่วย", "สาเหตุ", "รายละเอียด"],
                         [tuple(issue[column] for column in columns) for issue in issues]))

    attachments = None
    status = "sent"
    if sections:
        filename = "ending-mockup-excel-issues.pdf"
        try:
            attachments = [(filename, render_report_pdf(subject, summary, sections))]
            summary += f"\n\nรายละเอียดอยู่ในไฟล์แนบ {filename}"
        except Exception:
            logger.exception("Ending mockup Excel email PDF rendering failed")
            summary += "\n\nสร้างไฟล์ PDF ไม่สำเร็จ กรุณาดูรายละเอียดบนหน้านำเข้าหรือใน Log"
            status = "summary_only"
    try:
        EmailSender(recipients_from_env("ENDING_MOCKUP_ERROR_TO")).send_email(subject, summary, attachments=attachments)
    except Exception:
        logger.exception("Ending mockup Excel email delivery failed")
        return "failed"
    return status


@router.post("/import/preview")
def preview(file: WorkbookFile):
    return _import(file, commit=False)


@router.post("/import/commit")
def commit(file: WorkbookFile, user: Annotated[dict, Depends(require_admin)]):
    try:
        result = _import(file, commit=True, actor=user["username"])
    except Exception as exc:
        if not isinstance(exc, HTTPException):
            logger.exception("Ending mockup Excel import could not complete")
            exc = HTTPException(500, "นำเข้าไม่สำเร็จ กรุณาตรวจสอบ Log")
        errors = exc.detail if isinstance(exc.detail, list) else [exc.detail]
        email_status = _send_import_email({}, errors)
        if email_status == "failed":
            errors = [*errors, "ส่งอีเมลสรุปไม่สำเร็จ กรุณาตรวจสอบ Log"]
        elif email_status == "summary_only":
            errors = [*errors, "ส่งอีเมลแล้ว แต่สร้าง PDF ไม่สำเร็จ"]
        raise HTTPException(exc.status_code, errors) from exc
    return {**result, "email_status": _send_import_email(result, [])}
