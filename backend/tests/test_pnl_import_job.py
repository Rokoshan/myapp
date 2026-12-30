from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch

import pandas as pd

from app.engines.onedrive_excel import DropBoxClient
from app.jobs import pnl_import_job as job

ALIASES = [
    {"source": "rental", "alias": "SLM", "branchkey": "11"},
    {"source": "salary", "alias": "Silom Complex", "branchkey": "11"},
    {"source": "salary", "alias": "ส่วนกลาง", "branchkey": "1"},
    {"source": "branch_expense", "alias": "SLM", "branchkey": "11"},
]


class FakeCursor:
    def __init__(self, db):
        self.db = db
        self.sql = ""

    def execute(self, sql, params=None):
        self.sql = sql
        self.db.calls.append((sql, params))

    def executemany(self, sql, rows):
        self.db.calls.append((sql, list(rows)))

    def fetchall(self):
        if "branch_aliases" in self.sql:
            return ALIASES
        return [{"source": s, "period_key": k, "notified_hash": h} for (s, k), h in self.db.notified.items()]

    def close(self):
        pass


class FakeConnection:
    def __init__(self, db):
        self.db = db

    def start_transaction(self):
        pass

    def cursor(self, dictionary=False):
        return FakeCursor(self.db)

    def commit(self):
        pass

    def rollback(self):
        pass


class FakeMySQL:
    def __init__(self, notified=None):
        self.calls = []
        self.notified = notified or {}

    @contextmanager
    def get_cursor(self, dictionary=True):
        yield FakeCursor(self)

    @contextmanager
    def get_connection(self):
        yield FakeConnection(self)

    def statements(self, prefix):
        return [params for sql, params in self.calls if sql.startswith(prefix)]


class FakeDropbox:
    complete_expense_data = DropBoxClient.complete_expense_data

    def __init__(self, year, month):
        self.year, self.month = year, month

    def gathering_expenses_datas(self, export=True):
        assert not export
        if self.month != 10:
            return pd.DataFrame(columns=["Date", "Items", "Category", "Expenses", "Vat", "branchkey"])
        return pd.DataFrame({
            "Date": pd.to_datetime(["2026-10-09", "2026-10-03"]), "Items": ["ค่าเช่า บจก.แอล เอช", "น้ำแข็ง"],
            "Category": ["ค่าเช่า", "วัตถุดิบเครื่องดื่ม"], "cost_group": ["ค่าเช่า", None],
            "Expenses": [1000.0, 2805.0],
            "Vat": ["Vat", "Non Vat"], "branchkey": [11, 1],
        })

    def gathering_withholding_datas(self, month=None):
        return pd.DataFrame({"no": ["002-69-10-001"], "description": ["บจก.แอล เอช"], "payment_type": ["ค่าเช่า"],
                             "date": ["2569-10-09"], "amount": [1000], "wht": [50], "branchkey": ["11"]})

    def gathering_rental_datas(self):
        return pd.DataFrame({"Date": pd.to_datetime(["2026-01-01", "2026-02-01"]), "Branch": ["SLM", "XX"],
                             "Items": ["ค่าเช่า", "ค่าไฟฟ้า"], "Values": [24921.29, 100.0], "group": ["ค่าเช่า", "ค่าไฟ"]})


class FakeOneDrive:
    def __init__(self, year, salary="ok"):
        self.year, self.salary = year, salary

    def gathering_salary_datas(self):
        if self.salary is None:
            return None
        return pd.DataFrame({
            "branch": ["Silom Complex", "ส่วนกลาง"], "year": [self.year] * 2,
            "month": pd.array([1, None], dtype="Int64"), "service": [100.0, None], "values": [5000.0, 800.0],
            "type": ["salary", "bonus"],
        })

    def gathering_branch_expense_datas(self):
        return pd.DataFrame({"branch": ["SLM"], "year": [self.year], "month": pd.array([3], dtype="Int64"),
                             "type": ["Entertain"], "values": [6783.0]})


def _run(db, **kwargs):
    with patch.object(job, "datetime") as clock, patch("app.services.report_pdf.send_report_email") as send:
        clock.now.return_value = datetime(2026, 11, 5, 6, 30, tzinfo=job.THAI_TZ)
        result = job.run(year=2026, month=10, dropbox_factory=FakeDropbox, mysql_client=db,
                         onedrive_factory=kwargs.pop("onedrive_factory", FakeOneDrive), **kwargs)
    return result, send


def test_run_replaces_clean_periods_and_emails_rejected_ones():
    db = FakeMySQL()
    result, send = _run(db)

    assert {(s.source, s.period_key): s.status for s in result.sources} == {
        ("expenses", "2026-10"): "imported", ("branch_expense", "2026"): "imported",
        ("rental", "2026"): "rejected", ("salary", "2026"): "imported",
    }
    assert db.statements("DELETE FROM pnl_expense_lines") == [(date(2026, 10, 1),)]
    assert db.statements("INSERT INTO pnl_expense_lines") == [[
        (date(2026, 10, 1), "11", date(2026, 10, 9), "ค่าเช่า บจก.แอล เอช", "ค่าเช่า", "ค่าเช่า", "Vat",
         Decimal("996.50")),
        (date(2026, 10, 1), "1", date(2026, 10, 3), "น้ำแข็ง", "วัตถุดิบเครื่องดื่ม", None, "Non Vat",
         Decimal("2805.00")),
    ]]
    assert db.statements("DELETE FROM pnl_salary_lines") == [(2026,)]
    assert db.statements("INSERT INTO pnl_salary_lines") == [[
        (2026, date(2026, 1, 1), "11", "salary", Decimal("5000.00"), Decimal("100.00")),
        (2026, None, "1", "bonus", Decimal("800.00"), None),
    ]]
    assert db.statements("DELETE FROM pnl_branch_expense_lines") == [(date(2026, 1, 1), date(2026, 12, 1))]
    assert db.statements("DELETE FROM pnl_rental_lines") == []
    send.assert_called_once()
    subject, _, sections = send.call_args.args[1:4]
    assert subject == "[P&L] ข้อมูลต้นทุนที่ยังนำเข้าไม่ได้ 1 รายการ"
    assert sections[0][2] == [["ค่าเช่า", "2026", "XX", "ไม่พบชื่อสาขา 'XX' ใน branch_aliases (source 'rental')"]]
    assert db.statements("UPDATE pnl_imports SET notified_hash") == [[("rental", "2026")]]
    assert result.emailed and not result.failed


def test_month_without_data_keeps_previous_rows_and_failed_download_fails_job():
    db = FakeMySQL()
    with patch.object(job, "datetime") as clock, patch("app.services.report_pdf.send_report_email"):
        clock.now.return_value = datetime(2026, 11, 5, tzinfo=job.THAI_TZ)
        result = job.run(("expenses", "salary"), 2026, 11, dropbox_factory=FakeDropbox, mysql_client=db,
                         onedrive_factory=lambda year: FakeOneDrive(year, salary=None))

    assert [(s.source, s.status) for s in result.sources] == [("expenses", "empty"), ("salary", "failed")]
    assert db.statements("DELETE") == []
    assert [params[2] for params in db.statements("INSERT INTO pnl_imports")] == ["empty", "failed"]
    assert result.failed


def test_run_skips_email_when_issues_were_already_sent():
    first, _ = _run(FakeMySQL(), dry_run=True)
    notified = {(s.source, s.period_key): s.issue_hash for s in first.sources if s.issues}

    result, send = _run(FakeMySQL(notified))

    send.assert_not_called()
    assert not result.emailed


def test_target_periods():
    assert job.target_periods(None, None, date(2027, 1, 5)) == ([date(2026, 12, 1), date(2027, 1, 1)], [2026, 2027])
    assert job.target_periods(2026, 10, date(2027, 1, 5)) == ([date(2026, 10, 1)], [2026])
    assert job.target_periods(2027, None, date(2027, 3, 5)) == (
        [date(2027, 1, 1), date(2027, 2, 1), date(2027, 3, 1)], [2027])
