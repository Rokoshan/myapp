from contextlib import nullcontext
from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

from app.jobs import pos_ending_mockup_job as job
from app.services.update_document_prices import MISSING_PRICE, PriceIssue


ENDING_DATE = date(2026, 12, 31)


def test_job_replaces_nonzero_rows_retries_empty_and_skips_final(monkeypatch, caplog):
    repo = MagicMock()
    repo.pending_branches.side_effect = [({"7", "6", "5", "3"}, 1), ({"7", "6", "5"}, 1)]
    repo.replace.return_value = (True, 2)
    monkeypatch.setattr(job, "open_connection", nullcontext)
    monkeypatch.setattr(job, "EndingMockupRepository", lambda _: repo)
    scraper = MagicMock()
    scraper.import_ending_mockup = AsyncMock(return_value=(
        {"7": [["FGCK01001", "Cup", "10", "dozen"], ["FGCK01002", "Bowl", 0, "each"]],
         "6": [], "3": [["FGCK01003", "Plate", "2", "each"]]},
        {"5": "Unavailable"},
    ))
    monkeypatch.setattr(job.POSScraper, "import_ending_mockup", scraper.import_ending_mockup)
    prices = MagicMock()
    prices.get_units_by_codes.return_value = {
        "FGCK01001": {"units": [{"code": "dozen", "factorToBase": 12}]},
    }
    prices.get_price_history_by_codes.return_value = {
        "FGCK01001": [{"effectiveAt": datetime(2026, 12, 31, tzinfo=timezone.utc),
                       "baseQuantity": 1, "price": {"amount": "2.50"}}],
    }
    monkeypatch.setattr(job, "IngredientRepository", lambda: prices)
    refresh = MagicMock()
    monkeypatch.setattr(job, "refresh_pnl_report", refresh)
    caplog.set_level("INFO", logger=job.__name__)

    assert job.run(ENDING_DATE, max_concurrency=2) == ({"5": "Unavailable"}, [])
    scraper.import_ending_mockup.assert_awaited_once_with(
        2, ending_date=ENDING_DATE, branch_keys={"7", "6", "5", "3"},
    )
    repo.record_attempt.assert_any_call(ENDING_DATE, "6", "No count history rows")
    repo.record_attempt.assert_any_call(ENDING_DATE, "5", "Unavailable")
    prices.get_price_history_by_codes.assert_called_once_with(["FGCK01001"], ENDING_DATE)
    repo.replace.assert_called_once_with(
        ENDING_DATE, "7", [("FGCK01001", "Cup", Decimal("10"), "dozen", Decimal("30.00"))], 0,
    )
    assert "previous_rows=2 rows=1 row_count_changed=True zero_rows_removed=1" in caplog.text
    refresh.assert_called_once_with({2026, 2027})


def test_job_does_not_open_pos_when_all_branches_are_final(monkeypatch):
    repo = MagicMock()
    repo.pending_branches.return_value = (set(), 0)
    monkeypatch.setattr(job, "open_connection", nullcontext)
    monkeypatch.setattr(job, "EndingMockupRepository", lambda _: repo)
    scrape = AsyncMock()
    refresh = MagicMock()
    monkeypatch.setattr(job.POSScraper, "import_ending_mockup", scrape)
    monkeypatch.setattr(job, "refresh_pnl_report", refresh)

    assert job.run(ENDING_DATE) == ({}, [])
    scrape.assert_not_awaited()
    repo.replace.assert_not_called()
    refresh.assert_not_called()


def test_cli_sends_one_email_after_run_with_failed_branches_and_price_issues(monkeypatch):
    sender = MagicMock()
    render = MagicMock(return_value=b"%PDF-mock")
    monkeypatch.setattr(job, "EmailSender", sender)
    monkeypatch.setattr(job, "render_report_pdf", render)
    monkeypatch.setenv("ENDING_MOCKUP_ERROR_TO", "ops@example.com, finance@example.com")
    monkeypatch.setattr(job, "configure_logging", MagicMock())

    def run(ending_date, max_concurrency):
        sender.assert_not_called()
        return {"5": "POS URL should not be emailed"}, [
            PriceIssue(MISSING_PRICE, "FGCK01001", "แก้วน้ำพลาสติก", "โหล", "7", ending_date, "Ending Mockup", "7"),
        ]

    monkeypatch.setattr(job, "run", run)
    assert job.cli(["--month", "12", "--year", "2020"]) == 1

    sender.assert_called_once_with(["ops@example.com", "finance@example.com"])
    sender.return_value.send_email.assert_called_once()
    subject, body = sender.return_value.send_email.call_args.args
    assert "12/2020" in subject
    assert "สาขา 5" in body and "สาขา 7: ตีราคาไม่สำเร็จ 1 รายการ" in body
    assert "POS URL" not in body
    assert sender.return_value.send_email.call_args.kwargs["attachments"] == [
        ("ending-mockup-errors-2020-12.pdf", b"%PDF-mock"),
    ]
    title, summary, sections = render.call_args.args
    assert (title, summary) == (subject, body)
    assert sections[0][2][0][:4] == ("7", "FGCK01001", "แก้วน้ำพลาสติก", "โหล")


def test_cli_skips_email_when_clear_and_notifies_on_job_exception(monkeypatch):
    notify = MagicMock()
    monkeypatch.setattr(job, "notify_errors", notify)
    monkeypatch.setattr(job, "configure_logging", MagicMock())
    notify.return_value = True
    run = MagicMock(side_effect=[({}, []), RuntimeError("database details")])
    monkeypatch.setattr(job, "run", run)
    args = ["--month", "12", "--year", "2020"]

    assert job.cli(args) == 0
    notify.assert_not_called()
    assert job.cli(args) == 1
    notify.assert_called_once_with(date(2020, 12, 31), ["งานหยุดก่อนเสร็จ: RuntimeError"], [])


def test_cli_still_sends_summary_when_pdf_cannot_be_rendered(monkeypatch, caplog):
    sender = MagicMock()
    monkeypatch.setattr(job, "EmailSender", sender)
    monkeypatch.setattr(job, "configure_logging", MagicMock())
    monkeypatch.setattr(job, "run", MagicMock(return_value=({"5": "Unavailable"}, [])))
    renderer = MagicMock(side_effect=RuntimeError("Chromium unavailable"))
    monkeypatch.setattr(job, "render_report_pdf", renderer)

    assert job.cli(["--month", "12", "--year", "2020"]) == 1
    assert renderer.call_args.args[2] == []
    email = sender.return_value.send_email.call_args
    assert "สร้างไฟล์ PDF ไม่สำเร็จ" in email.args[1]
    assert email.kwargs["attachments"] is None
    assert "Ending mockup error PDF rendering failed" in caplog.text
