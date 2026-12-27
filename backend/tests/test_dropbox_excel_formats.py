import io
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
import pytest
from dropbox.files import FileMetadata, FolderMetadata
from openpyxl import Workbook
from openpyxl.utils.datetime import to_excel

from app.engines.onedrive_excel import DropBoxClient, OneDriveClient


@pytest.fixture
def client():
    with patch(
        "app.engines.onedrive_excel.TransactionRepository.execute_custom_query",
        return_value=pd.DataFrame({"branchkey": [6]}),
    ), patch("app.engines.onedrive_excel.dropbox.Dropbox"):
        yield DropBoxClient(year=2026, month=10)


def _file(name, parent):
    return FileMetadata(name=name, path_lower=f"{parent}/{name.lower()}")


@pytest.fixture
def workbook_contents():
    day = datetime(2026, 10, 4)
    workbook = Workbook()
    expense = workbook.active
    expense.title = "Oct Financial"
    expense.append(("Date", "Items", "Category") + (None,) * 10 + ("Expenses", "Vat"))
    expense.append((day, "Modern branch", "Internet") + (None,) * 10 + (200, 14))
    expense.append((to_excel(day), "Modern central", "Internet") + (None,) * 8 + (-300, None, None, 21))
    expense.append((day, "Total", "Internet") + (None,) * 10 + (200,))
    withholding = workbook.create_sheet(" oCt  69 ")
    withholding.append(("00201", "Modern supplier", "Service", day, 200, 6))
    content = io.BytesIO()
    workbook.save(content)
    workbook.close()
    return {
        "xls": Path(__file__).with_name("dropbox_financial_sample.xls").read_bytes(),
        "xlsx": content.getvalue(),
    }


def _mock_downloads(client, workbook_contents):
    def download(path):
        extension = Path(path).suffix.lstrip(".")
        return None, nullcontext(SimpleNamespace(content=workbook_contents[extension]))

    client.dbx.files_download.side_effect = download


def test_gathers_expenses_from_mixed_excel_files(client, workbook_contents, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _mock_downloads(client, workbook_contents)
    client.dbx.files_list_folder.side_effect = lambda path: SimpleNamespace(entries=[
        _file("Financial 2026.XLS", path.lower()),
        _file("Financial 2026.xlsx", path.lower()),
        _file("Financial 2026.pdf", path.lower()),
    ] if path.endswith("/Mercury") else [])

    result = client.gathering_expenses_datas().set_index("Items")

    assert result["Expenses"].to_dict() == {
        "Legacy branch": 100, "Modern branch": 200, "Modern central": 300,
    }
    expected_branchkeys = {"Legacy branch": 6, "Modern branch": 6, "Modern central": 1}
    assert result["branchkey"].to_dict() == expected_branchkeys
    exported = pd.read_excel(tmp_path / "result_2026_10.xlsx", dtype={"branchkey": str})
    assert exported.set_index("Items")["branchkey"].to_dict() == {
        item: str(key) for item, key in expected_branchkeys.items()
    }
    assert result["Date"].to_dict() == {
        "Legacy branch": datetime(2026, 10, 3),
        "Modern branch": datetime(2026, 10, 4),
        "Modern central": datetime(2026, 10, 4),
    }
    assert result.loc["Legacy branch", "Vat"] == ""


@pytest.mark.parametrize("nested", [False, True])
def test_gathers_withholding_from_mixed_excel_files(client, workbook_contents, nested):
    _mock_downloads(client, workbook_contents)
    folder = "/year" if nested else ""
    files = [
        _file("สรุปใบหัก คิทเช่น Oct 69.XLS", folder),
        _file("สรุปใบหัก คิทเช่น Oct 69.xlsx", folder),
        _file("สรุปใบหัก คิทเช่น Oct 69.pdf", folder),
    ]

    def list_folder(path, recursive):
        entries = (
            [FolderMetadata(name="2569", path_lower=folder)]
            if nested and not recursive else files
        )
        return SimpleNamespace(entries=entries, has_more=False)

    client.dbx.files_list_folder.side_effect = list_folder

    result = client.gathering_withholding_datas()

    assert result[["no", "branchkey", "date", "wht"]].to_dict("records") == [
        {"no": "00101", "branchkey": "7", "date": datetime(2026, 10, 3), "wht": 3},
        {"no": "00201", "branchkey": "6", "date": datetime(2026, 10, 4), "wht": 6},
    ]


def test_adjusts_and_exports_only_unique_withholding_matches(client, tmp_path, monkeypatch, caplog):
    monkeypatch.chdir(tmp_path)
    expenses = pd.DataFrame([
        ("2026-10-03", "Supplier invoice", 100, 6),
        ("2026-10-03", "Vendor CashCoupon", 103, "6"),
        ("2026-10-03", "Supplier invoice", 100, 7),
        ("2026-10-04", "Supplier invoice", 100, 6),
        ("2026-10-03", "Other invoice", 100, 6),
        ("2026-10-03", "Ambiguous invoice", 100, 6),
    ], columns=["Date", "Items", "Expenses", "branchkey"], index=[0, 0, 1, 2, 3, 4])
    withholding = pd.DataFrame([
        ("2569-10-03", "Supplier", 10, "6"),
        ("2026-10-03 12:00", "Vendor", 25, 6.0),
        ("2026-10-03", "Ambiguous", 15, "6"),
        ("2026-10-03", "Ambiguous", 20, "6"),
        ("2026-10-03", " ", 5, "6"),
    ], columns=["date", "description", "wht", "branchkey"])

    result = client.complete_expense_data(expenses, withholding)

    assert result["Expenses"].tolist() == [99.30, 101.25, 100, 100, 100, 100]
    pd.testing.assert_frame_equal(result.drop(columns="Expenses"), expenses.drop(columns="Expenses"))
    assert expenses["Expenses"].tolist() == [100, 103, 100, 100, 100, 100]
    assert withholding.loc[0, "date"] == "2569-10-03"
    assert pd.read_excel(tmp_path / "expense_files.xlsx")["Expenses"].tolist() == result["Expenses"].tolist()
    assert "Multiple withholding matches for expense row 6" in caplog.text


def test_keeps_expenses_when_no_withholding_is_available(client):
    expenses = pd.DataFrame({"Expenses": [100]})

    pd.testing.assert_frame_equal(client.complete_expense_data(expenses, pd.DataFrame()), expenses)


def _rental_workbook(*, include_total=True):
    workbook = Workbook()
    for sheet, columns, costs in (
        (workbook.active, ("ค่าเช่า ", "ค่าไฟฟ้า"), (100, 20)),
        (workbook.create_sheet("CK"), ("ค่าเช่า",), (200,)),
    ):
        for row in (
            ("title",), (), ("ประจำเดือน", "Branch"),
            (None, *columns, " รวมเป็นเงิน ", "จ่ายเช็คเลขที่"),
            (datetime(2026, 1, 1), *costs, sum(costs), "001"),
            (None, 0),
            (datetime(2026, 2, 1), 50),
            *(((" รวมทั้งปี ", *costs),) if include_total else ()),
            (None, "note underneath"),
        ):
            sheet.append(row)
    workbook.active.title = "T21"
    content = io.BytesIO()
    workbook.save(content)
    workbook.close()
    return content.getvalue()


@pytest.mark.parametrize("nested", [False, True])
def test_gathers_rental_tables_for_buddhist_year(client, nested):
    parent = "/2569" if nested else client.rental_folder_path
    kitchen = _file("สรุปค่าเช่าร้าน ประจำปี 2569_คิทเช่น.xlsx", parent)
    cuisine = _file("สรุปค่าเช่าร้าน ประจำปี 2569_คูซีน.XLSX", parent)
    files = [
        kitchen,
        cuisine,
        _file("สรุปค่าเช่าร้าน ประจำปี 2568_คิทเช่น.xlsx", parent),
        _file("สรุปค่าเช่าร้าน ประจำปี 2569_คูซีน.xls", parent),
    ]
    client.dbx.files_list_folder.side_effect = lambda path, recursive: SimpleNamespace(
        entries=[FolderMetadata(name="2569", path_lower=parent)] if nested and not recursive else files,
        has_more=False,
    )
    _mock_downloads(client, {"xlsx": _rental_workbook()})

    result = client.gathering_rental_datas()

    assert list(result) == ["T21", "CK"]
    jan, feb = datetime(2026, 1, 1), datetime(2026, 2, 1)
    for branch, values in (
        ("T21", [(jan, "ค่าเช่า", 100), (jan, "ค่าเช่า", 0),
                 (feb, "ค่าเช่า", 50), (jan, "ค่าไฟฟ้า", 20)]),
        ("CK", [(jan, "ค่าเช่า", 200), (jan, "ค่าเช่า", 0), (feb, "ค่าเช่า", 50)]),
    ):
        pd.testing.assert_frame_equal(
            result[branch],
            pd.DataFrame(
                [(day, branch, item, value) for day, item, value in values * 2],
                columns=["Date", "Branch", "Items", "Values"],
            ),
            check_dtype=False,
        )


def test_rental_sheet_without_annual_total_reports_source(client):
    file = _file("สรุปค่าเช่าร้าน ประจำปี 2569_คิทเช่น.xlsx", "/2569")
    client.dbx.files_list_folder.return_value = SimpleNamespace(entries=[file], has_more=False)
    _mock_downloads(client, {"xlsx": _rental_workbook(include_total=False)})

    with pytest.raises(ValueError, match="T21: ไม่พบแถว 'รวมทั้งปี'"):
        client.gathering_rental_datas()

@pytest.mark.parametrize("sheet_names", [["Sheet1"], ["2025", "2026"]])
def test_gathers_salary_by_branch_and_month(sheet_names):
    workbook = Workbook()
    workbook.active.title = sheet_names[0]
    for sheet_name in sheet_names[1:]:
        workbook.create_sheet(sheet_name)
    if len(sheet_names) > 1:
        workbook[sheet_names[0]].append((None, "Jan", "Jan_SV"))
        workbook[sheet_names[0]].append(("Terminal 21", 999, 99))
    sheet = workbook[sheet_names[-1]]
    sheet.append(("Unnamed: 0", "Unnamed: 1"))
    sheet.append((None, "Jan", "Jan_SV", "Feb", "Feb_SV") + (None,) * 9 + ("โบนัสประจำปี", "จำนวนเงิน", None, "ตารางเงินหักจาก SV", "Jan", "Feb"))
    sheet.append(("Terminal 21", 100, 10, None, None) + (None,) * 9 + ("Terminal 21", 1000, None, "Terminal 21", 5, None))
    sheet.append(("Central", 300, None, 400, None) + (None,) * 9 + ("One Bangkok", None, None, "Central", None, 7))
    sheet.append(())
    sheet.append((None, "Jul", "Jul_SV"))
    sheet.append(("Terminal 21", 200, 20))
    content = io.BytesIO()
    workbook.save(content)

    with patch("app.engines.onedrive_excel.ConfidentialClientApplication"), patch.object(
        OneDriveClient, "_download_excel_from_root_path", return_value=content.getvalue()
    ):
        result = OneDriveClient(year=2026).gathering_salary_datas()

    assert result.astype(object).where(result.notna(), None).to_dict("records") == [
        {"branch": "Terminal 21", "year": 2026, "month": 1, "service": 10, "values": 100, "type": "salary"},
        {"branch": "Central", "year": 2026, "month": 1, "service": None, "values": 300, "type": "salary"},
        {"branch": "Central", "year": 2026, "month": 2, "service": None, "values": 400, "type": "salary"},
        {"branch": "Terminal 21", "year": 2026, "month": 7, "service": 20, "values": 200, "type": "salary"},
        {"branch": "Terminal 21", "year": 2026, "month": None, "service": None, "values": 1000, "type": "bonus"},
        {"branch": "Terminal 21", "year": 2026, "month": 1, "service": None, "values": 5, "type": "other"},
        {"branch": "Central", "year": 2026, "month": 2, "service": None, "values": 7, "type": "other"},
    ]
