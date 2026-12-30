from contextlib import contextmanager
from datetime import date, datetime
from unittest.mock import patch

from app.jobs import petty_cash_job as job
from test_dropbox_excel_formats import _petty_cash_workbook

ROOT = "Operation/Operation/Have a Zeed/Documents/PettyCash"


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
            return [{"alias": "Silom", "branchkey": "11"}, {"alias": "Rama9", "branchkey": "3"}]
        return [{"source_file": file, "notified_hash": value} for file, value in self.db.notified.items()]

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
        self.db.commits += 1

    def rollback(self):
        pass


class FakeMySQL:
    def __init__(self, notified=None):
        self.calls = []
        self.commits = 0
        self.notified = notified or {}

    @contextmanager
    def get_cursor(self, dictionary=True):
        yield FakeCursor(self)

    @contextmanager
    def get_connection(self):
        yield FakeConnection(self)

    def statements(self, prefix):
        return [params for sql, params in self.calls if sql.startswith(prefix)]


class FakeOneDrive:
    def __init__(self, workbooks):
        self.workbooks = workbooks

    def list_petty_cash_files(self, year, month):
        folder = f"{ROOT}/Area1/{year}/{job_month(month)}"
        return [{"area": 1, "name": name, "path": f"{folder}/{name}"} for name in self.workbooks]

    def _download_excel_from_root_path(self, path):
        return self.workbooks[path.rsplit("/", 1)[1]]


def job_month(month):
    from app.engines.onedrive_excel import MONTH_FOLDERS
    return MONTH_FOLDERS[month - 1]


def _client():
    return FakeOneDrive({
        "PettyCash_Silom.xlsm": _petty_cash_workbook(("1", [
            (datetime(2026, 4, 2), None, "กล้วย", None, None, 39, None, None, None, 39),
        ])),
        "PettyCash_Rama9.xlsm": _petty_cash_workbook(("1", [
            ("77/12/2569", None, "ไม่มีวันที่ที่ถูกต้อง", 10, None, None, None, None, None, 10),
        ])),
        "PettyCash_Unknown.xlsm": b"",
    })


def test_run_replaces_clean_workbooks_and_emails_rejected_ones():
    db = FakeMySQL()
    with patch("app.services.report_pdf.send_report_email") as send:
        result = job.run(2026, 4, client=_client(), mysql_client=db)

    period = date(2026, 4, 1)
    assert db.statements("DELETE FROM petty_cash_lines") == [("11", period)]
    assert db.statements("INSERT INTO petty_cash_lines") == [[
        ("11", period, date(2026, 4, 2), "กล้วย", "ขนมหวาน", job.Decimal("39.0"),
         "Area1/2026/April/PettyCash_Silom.xlsm", "1", 4),
    ]]
    statuses = {params[0]: (params[2], params[3]) for params in db.statements("INSERT INTO petty_cash_imports")}
    assert statuses == {
        "Area1/2026/April/PettyCash_Silom.xlsm": ("11", "imported"),
        "Area1/2026/April/PettyCash_Rama9.xlsm": ("3", "rejected"),
        "Area1/2026/April/PettyCash_Unknown.xlsm": (None, "rejected"),
    }
    send.assert_called_once()
    subject, _, sections = send.call_args.args[1:4]
    assert subject == "[Petty Cash] ไฟล์เงินสดย่อยที่ต้องแก้ไข 2 ไฟล์"
    assert [row[5] for row in sections[0][2]] == [
        "วันที่ไม่ถูกต้อง", "ไม่พบชื่อสาขา 'Unknown' ใน branch_aliases (source 'petty_cash')",
    ]
    assert db.statements("UPDATE petty_cash_imports SET notified_hash") == [[
        ("Area1/2026/April/PettyCash_Rama9.xlsm",), ("Area1/2026/April/PettyCash_Unknown.xlsm",),
    ]]
    assert result.emailed and not result.failed


def test_run_skips_email_when_issues_were_already_sent():
    first = job.collect_workbooks(_client(), [date(2026, 4, 1)], {"silom": "11", "rama9": "3"})
    notified = {w.source_file: w.issue_hash for w in first.workbooks if w.issues}
    db = FakeMySQL(notified)

    with patch("app.services.report_pdf.send_report_email") as send:
        result = job.run(2026, 4, client=_client(), mysql_client=db)

    send.assert_not_called()
    assert not result.emailed


def test_two_workbooks_for_one_branch_are_both_rejected():
    client = _client()
    client.workbooks = {"PettyCash_Silom.xlsm": client.workbooks["PettyCash_Silom.xlsm"]}
    client.workbooks["PettyCash_silom.xlsx"] = client.workbooks["PettyCash_Silom.xlsm"]

    result = job.collect_workbooks(client, [date(2026, 4, 1)], {"silom": "11"})

    assert [w.errors[0]["reason"] for w in result.workbooks] == ["สาขาเดียวกันมีหลายไฟล์ในเดือนเดียวกัน"] * 2


def test_failed_download_is_rejected_and_fails_the_job():
    client = _client()
    client.workbooks = {"PettyCash_Silom.xlsm": None}

    result = job.collect_workbooks(client, [date(2026, 4, 1)], {"silom": "11"})

    assert result.failed and result.rejected == result.workbooks


def test_default_periods_are_previous_and_current_month():
    assert job.target_periods(None, None, date(2027, 1, 5)) == [date(2026, 12, 1), date(2027, 1, 1)]
    assert job.target_periods(None, 2, date(2027, 1, 5)) == [date(2027, 2, 1)]
