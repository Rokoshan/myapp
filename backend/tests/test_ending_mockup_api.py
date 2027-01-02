from contextlib import closing, nullcontext
from datetime import date
from decimal import Decimal
from io import BytesIO
from unittest.mock import MagicMock

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app import ending_mockup_api as api
from app.repositories.ending_mockup_repository import EndingMockupRepository
from app.services.ending_mockup_excel import SHEET, template_bytes
from app.services.update_document_prices import MISSING_PRICE, PriceIssue


def workbook(*rows):
    with closing(load_workbook(BytesIO(template_bytes()))) as book:
        for row in rows:
            book[SHEET].append(row)
        output = BytesIO()
        book.save(output)
        return {"file": ("multiple.xlsx", output.getvalue())}

def setup(monkeypatch):
    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[api.require_admin] = lambda: {"username": "admin"}
    repo = MagicMock()
    repo.list_branches.return_value = [
        {"branch_key": key, "branch_name": key} for key in ("1", "7", "13", "14")
    ]
    monkeypatch.setattr(api, "open_connection", nullcontext)
    monkeypatch.setattr(api, "EndingMockupRepository", lambda _: repo)
    monkeypatch.setattr(api, "price_rows", (pricer := MagicMock(return_value=[])))
    monkeypatch.setattr(api, "refresh_pnl_report", (refresh := MagicMock()))
    monkeypatch.setattr(api, "EmailSender", MagicMock())
    monkeypatch.setattr(api, "render_report_pdf", MagicMock(return_value=b"%PDF-test"))
    return app, repo, pricer, refresh


def test_preview_then_import_multiple_branches_and_skip_actual(monkeypatch):
    app, repo, pricer, refresh = setup(monkeypatch)
    repo.pending_branches.return_value = ({"7", "14"}, 1)
    repo.replace.return_value = (True, 1)
    files = workbook(
        (12, 2020, 7, "FG001", "Cup", 10, "dozen"),
        (12, 2020, 7, "FG002", "Bowl", 0, "each"),
        (12, 2020, 13, "FG001", "Cup", 5, "dozen"),
        (12, 2020, 14, "FG001", "Cup", 0, "dozen"),
    )
    with TestClient(app) as client:
        template = client.get("/api/v1/ending-mockup/template.xlsx")
        assert template.is_success and template.content.startswith(b"PK")
        preview = client.post("/api/v1/ending-mockup/import/preview", files=files)
        assert preview.is_success and not preview.json()["errors"]
        assert {row["branchkey"]: row["rows"] for row in preview.json()["items"]} == {"7": 1, "13": 1, "14": 0}
        repo.ensure_tables.assert_not_called()
        repo.replace.assert_not_called()
        api.EmailSender.assert_not_called()
        result = client.post("/api/v1/ending-mockup/import/commit", files=files)

    ending = date(2020, 12, 31)
    assert result.is_success
    assert result.json()["email_status"] == "sent"
    api.EmailSender.return_value.send_email.assert_called_once()
    assert {row["branchkey"]: row["status"] for row in result.json()["items"]} == {
        "7": "saved", "13": "final", "14": "saved",
    }
    repo.pending_branches.assert_called_once_with(ending, {"7", "13", "14"}, include_manual=True)
    repo.replace.assert_any_call(ending, "7", [("FG001", "Cup", Decimal(10), "dozen", None)], 0, manual=True)
    repo.replace.assert_any_call(ending, "14", [], 0, manual=True)
    pricer.assert_called_once()
    refresh.assert_called_once_with({2020, 2021})


def test_invalid_workbook_and_non_admin_do_not_write(monkeypatch):
    app, repo, _, _ = setup(monkeypatch)
    files = workbook((12, 2020, 1, "FG001", "Cup", 10, "dozen"),
                     (12, 2020, 7, "FG002", "Bowl", "=2+3", "each"))
    with TestClient(app) as client:
        result = client.post("/api/v1/ending-mockup/import/commit", files=files)
        assert result.status_code == 422
        assert len(result.json()["detail"]) == 2
        assert api.render_report_pdf.call_args.args[2][0][2] == [(error,) for error in result.json()["detail"]]

        def non_admin():
            raise HTTPException(403)

        app.dependency_overrides[api.require_admin] = non_admin
        assert client.post("/api/v1/ending-mockup/import/commit", files=files).status_code == 403
    repo.ensure_tables.assert_not_called()
    repo.replace.assert_not_called()
    api.EmailSender.return_value.send_email.assert_called_once()


def test_import_exposes_unpriced_item_details_and_attaches_pdf(monkeypatch):
    app, repo, pricer, _ = setup(monkeypatch)
    ending = date(2020, 12, 31)
    repo.pending_branches.return_value = ({"7"}, 0)
    repo.replace.return_value = (True, None)
    pricer.return_value = [
        PriceIssue(MISSING_PRICE, "FG001", "แก้วน้ำ", "โหล", "7", ending, "Ending Mockup", "7", "ไม่มีราคาสิ้นงวด")
    ]
    monkeypatch.setenv("ENDING_MOCKUP_ERROR_TO", "ops@example.com")
    files = workbook((12, 2020, 7, "FG001", "แก้วน้ำ", 10, "โหล"))

    with TestClient(app) as client:
        response = client.post("/api/v1/ending-mockup/import/commit", files=files)

    assert response.is_success
    result = response.json()
    assert result["email_status"] == "sent"
    issue, = result["price_issues"]
    assert (issue["material_code"], issue["material_name"], issue["unit"], issue["detail"]) == (
        "FG001", "แก้วน้ำ", "โหล", "ไม่มีราคาสิ้นงวด",
    )
    api.EmailSender.assert_called_once_with(["ops@example.com"])
    assert api.EmailSender.return_value.send_email.call_args.kwargs["attachments"] == [
        ("ending-mockup-excel-issues.pdf", b"%PDF-test"),
    ]
    assert api.render_report_pdf.call_args.args[2][0][2][0][2:5] == ("FG001", "แก้วน้ำ", "โหล")

    api.EmailSender.return_value.send_email.side_effect = OSError("SMTP unavailable")
    with TestClient(app) as client:
        response = client.post("/api/v1/ending-mockup/import/commit", files=files)
    assert response.is_success
    assert response.json()["email_status"] == "failed"
    assert response.json()["items"][0]["status"] == "saved"


def test_automatic_replace_does_not_overwrite_manual_snapshot(monkeypatch):
    repo = EndingMockupRepository(MagicMock())
    monkeypatch.setattr(repo, "transaction", nullcontext)
    results = iter([{"status": "mockup", "row_count": 1}, {"branchkey": "7"}])
    monkeypatch.setattr(repo, "_one", lambda *_: next(results))
    execute = MagicMock()
    monkeypatch.setattr(repo, "_execute", execute)
    assert repo.replace(date(2020, 12, 31), "7", [], 0) == (False, 1)
    execute.assert_not_called()
