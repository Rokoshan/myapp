from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.services.pnl_report import ENTERTAIN_REPLACED, build_report, classify, stock_only_kind


@pytest.mark.parametrize("source, branchkey, line_type, group, item, expected", [
    ("expenses", "7", "expense", "VAT", "VAT_T21", None),
    ("expenses", "3", "expense", "ดอกเบี้ยเงินกู้", "จ่ายชำระเงินกู้ บมจ.ธนาคารไทยเครดิต", None),
    ("expenses", "3", "expense", "ดอกเบี้ยเงินกู้", "ดอกเบี้ย เงินกู้ธนาคาร", "interest"),
    ("expenses", "1", "expense", "ค่าบริการ", "วัน แบงค็อก ค่าเช่า=139,080 ค่าบริการ=175,552", None),
    ("expenses", "13", "expense", "ค่าบริการ", "งานซ่อมตู้เย็น", "exp_other"),
    ("expenses", "7", "expense", "ค่าใช้จ่ายครัวกลาง", "กระดาษความร้อน", None),
    ("expenses", "1", "expense", "ค่าใช้จ่ายครัวกลาง", "ดูดไขมัน CK", "hq_transport"),
    ("expenses", "1", "expense", "ค่าใช้จ่ายครัวกลาง", "งานปรับปรุงครัวใหม่ CK", "hq_kitchen"),
    ("expenses", "1", "expense", "บัตรเครดิต", "fee", "hq_admin"),
    ("rental", "5", "expense", "เงินมัดจำ", "เงินมัดจำ", None),
    ("rental", "1", "expense", "ค่าไฟ", "ค่าไฟฟ้า", "hq_utility"),
    ("salary", "7", "other", "other", "other", "rev_other"),
    ("salary", "1", "service", "service", "service", "hq_salary"),
    ("petty_cash", "7", "expense", "ค่ารถ", "แท็กซี่", None),
    ("petty_cash", "7", "expense", "อาหาร", "หมู", "cogs_petty_food"),
    ("petty_cash", "7", "expense", "ขนมหวาน", "นม", "cogs_petty_dessert"),
    ("petty_cash", "7", "expense", "อื่น", "น้ำแข็ง", "exp_other"),
    ("petty_cash", "7", "expense", "ส่วนลด", "ส่วนลด", "exp_other"),
    ("petty_cash", "1", "expense", "อาหาร", "หมู", "hq_transport"),
    ("petty_cash", "1", "expense", "เครื่องดื่ม", "น้ำ", "hq_transport"),
    ("petty_cash", "1", "expense", "ขนมหวาน", "นม", "hq_transport"),
    ("petty_cash", "1", "expense", "อื่น", "น้ำแข็ง", "hq_admin"),
    ("branch_expense", "7", "expense", "เงินสดย่อย(เบ็ดเตล็ด)", "", "exp_admin_misc"),
])
def test_classify(source, branchkey, line_type, group, item, expected):
    account, reason, _ = classify(source, branchkey, line_type, group, item)
    assert account == expected
    assert (reason is None) == (expected is not None)


def test_classify_flags_unknown_group():
    assert classify("expenses", "7", "expense", "หมวดใหม่", "x") == ("exp_other", None, False)


def test_build_report_petty_cash_replaces_branch_expense_only_where_present():
    branches = [{"branchkey": "7", "key": "Terminal", "name_en": "T21", "name_th": "อโศก"},
                {"branchkey": "6", "key": "Mercury", "name_en": "MV", "name_th": "เมอคิวรี"}]
    lines = [line("branch_expense", 3, "7", "เงินสดย่อย(เบ็ดเตล็ด)", 500),
             line("petty_cash", 3, "7", "อาหาร", 120),
             line("petty_cash", 3, "7", "เครื่องดื่ม", 30),
             line("petty_cash", 3, "7", "อื่น", 40),
             line("petty_cash", 3, "7", "ค่ารถ", 99),
             line("expenses", 3, "7", "ค่ารถ(อาหาร)", 60),
             line("branch_expense", 3, "6", "เงินสดย่อย(เบ็ดเตล็ด)", 200)]

    report = build_report(2026, branches, lines, sales=[], stock=[])

    t21 = report["branches"]["Terminal"]["months"]["Mar"]
    assert (t21["cogs_petty_food"], t21["cogs_petty_drink"], t21["cogs_food"], t21["cogs"]) == (120, 30, 120, 150)
    assert (t21["exp_other"], t21["exp_admin_misc"], t21["exp_transport_food"]) == (40, 0, 60)
    assert report["branches"]["Mercury"]["months"]["Mar"]["exp_admin_misc"] == 200
    assert {(e["source"], e["cost_group"]) for e in report["excluded"]} == {
        ("branch_expense", "เงินสดย่อย(เบ็ดเตล็ด)"), ("petty_cash", "ค่ารถ")}
    assert any(w.startswith("ยังไม่มีเงินสดย่อย") and "Mar (MV)" in w for w in report["warnings"])


def line(source, month, branchkey, group, amount, line_type="expense", item=""):
    return {"source": source, "month": month, "branchkey": branchkey, "line_type": line_type,
            "cost_group": group, "item": item, "amount": amount}


def test_repository_lines_include_petty_cash_workbook_lines():
    from app.repositories.pnl_report_repository import PnlReportRepository
    repo = PnlReportRepository(MagicMock())
    repo.ensure_equipment_table = MagicMock()
    petty = {"source": "petty_cash", "month": 11, "branchkey": "7", "line_type": "petty_cash",
             "cost_group": "อาหาร", "item": "ไข่", "amount": 120}
    repo._all = MagicMock(side_effect=lambda sql, params: [petty] if "FROM petty_cash_lines" in sql else [])

    assert repo.lines(2026) == [petty]


def test_equipment_unit_round_trip(monkeypatch):
    import sqlite3
    from contextlib import closing
    from datetime import date
    from decimal import Decimal

    from app.pnl_equipment_api import EquipmentBatch, EquipmentIn, _row
    from app.repositories.pnl_equipment_repository import PnlEquipmentRepository

    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE pnl_equipment_lines (
            id INTEGER PRIMARY KEY, branchkey TEXT, entry_date DATE, item_name TEXT, quantity NUMERIC,
            unit TEXT, unit_price NUMERIC, total NUMERIC, has_vat INTEGER, note TEXT,
            created_by TEXT, updated_by TEXT, created_at TEXT, updated_at TEXT
        )""")

        def execute(sql, params):
            return db.execute(sql.replace("%s", "?"), tuple(str(v) if isinstance(v, (date, Decimal)) else v for v in params))

        def execute_write(sql, params):
            cursor = execute(sql, params)
            return cursor.lastrowid, cursor.rowcount

        repo = PnlEquipmentRepository(db)
        monkeypatch.setattr(repo, "ensure_equipment_table", lambda: None)
        monkeypatch.setattr(repo, "_execute", execute_write)
        monkeypatch.setattr(repo, "_all", lambda sql, params: [dict(row) for row in execute(sql, params)])

        head = {"branchkey": "7", "entry_date": date(2026, 12, 1)}
        item = {"item_name": "แก้ว", "quantity": 2, "unit_price": 53.5, "total": 107, "has_vat": True}
        batch = EquipmentBatch(**head, items=[{**item, "unit": "  ใบ  "}, item])
        first_id, second_id = [repo.create_equipment(_row(batch, row), "admin") for row in batch.items]

        def listed():
            return {row["id"]: (row["unit"], row["net_amount"])
                    for row in repo.list_equipment(date(2026, 12, 1), date(2027, 1, 1))}

        assert listed() == {first_id: ("ใบ", 100), second_id: (None, 100)}
        for value, expected in [("กล่อง", "กล่อง"), ("   ", None)]:
            edit = EquipmentIn(**head, **item, unit=value)
            assert repo.update_equipment(first_id, _row(edit, edit), "admin")
            assert listed()[first_id] == (expected, 100)


def test_ending_mockup_is_used_for_december_and_january_until_actual_exists(monkeypatch):
    import sqlite3
    from contextlib import closing
    from datetime import date

    from app.repositories.ending_mockup_repository import CARRY_FORWARD, EndingMockupRepository
    from app.repositories.pnl_report_repository import PnlReportRepository

    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.create_function("MONTH", 1, lambda value: date.fromisoformat(value).month)
        db.create_function("LEFT", 2, lambda value, n: value[:n] if value is not None else None)
        db.executescript("""
            CREATE TABLE shopinfo (branchkey TEXT, branch TEXT);
            INSERT INTO shopinfo VALUES ('13', 'Icon'), ('7', 'Terminal');
            CREATE TABLE ending_mockup_status (ending_date TEXT, branchkey TEXT, status TEXT);
            INSERT INTO ending_mockup_status VALUES
                ('2026-12-31', '13', 'mockup'), ('2026-12-31', '7', 'unpriced'),
                ('2026-10-31', '13', 'unpriced');
            CREATE TABLE ending_mockup_lines (
                ending_date TEXT, branchkey TEXT, quantity NUMERIC, unit_cost NUMERIC, material_code TEXT
            );
            INSERT INTO ending_mockup_lines VALUES
                ('2026-12-31', '13', 10, 30, 'FGCK01001'),
                ('2026-12-31', '13', 4, 7, 'BVTE00001'),
                ('2026-12-31', '7', 20, NULL, 'FGCK01001'),
                ('2026-12-31', '7', 3, 5, 'FGCK01002'),
                ('2026-12-31', '7', 4, NULL, 'BVTE00001'),
                ('2026-10-31', '13', 8, NULL, 'FGCK01001');
            CREATE TABLE document_transactions (
                document_date TEXT, branch TEXT, document_type TEXT, from_branch TEXT,
                material_code TEXT, qty NUMERIC, material_cost NUMERIC
            );
        """)
        repo = PnlReportRepository(db)
        monkeypatch.setattr(EndingMockupRepository, "ensure_tables", lambda _: None)

        def query(sql, params):
            sql = sql.replace("%s", "?").replace("DATE_ADD(m.ending_date, INTERVAL 1 DAY)",
                                                  "date(m.ending_date, '+1 day')")
            rows = [dict(row) for row in db.execute(sql, tuple(str(p) for p in params))]
            for row in rows:
                if "document_date" in row:
                    row["document_date"] = date.fromisoformat(row["document_date"])
            return rows

        monkeypatch.setattr(repo, "_all", query)
        branches = [{"branchkey": k, "key": k, "name_en": name, "name_th": name}
                    for k, name in [("13", "Icon"), ("7", "Terminal")]]

        def report(year):
            stock, dates = repo.stock(year)
            return build_report(year, branches, [], [], stock, dates)

        december = report(2026)
        icon = december["branches"]["13"]
        assert icon["months"]["Dec"]["cogs_close_food"] == -300
        assert icon["mockup_stock"] == {"Dec": ["cogs_close_drink", "cogs_close_food"]}
        assert "stock_close" in december["available"]["Dec"]
        assert "stock_close" not in december["available"]["Oct"]
        terminal = december["branches"]["7"]
        assert terminal["months"]["Dec"]["cogs_close_food"] == -15
        assert terminal["months"]["Dec"]["cogs_close_drink"] == 0
        assert terminal["mockup_stock"] == {"Dec": ["cogs_close_food"]}
        assert any("ยอดสต็อกเบื้องต้นยังตีราคาไม่ครบ" in warning and "Dec" in warning
                   for warning in december["warnings"])
        january = report(2027)["branches"]
        assert january["13"]["months"]["Jan"]["cogs_open_food"] == 300
        assert january["13"]["mockup_stock"] == {"Jan": ["cogs_open_drink", "cogs_open_food"]}
        assert january["7"]["months"]["Jan"]["cogs_open_food"] == 15
        assert january["7"]["mockup_stock"] == {"Jan": ["cogs_open_food"]}

        db.execute("INSERT INTO document_transactions VALUES (?, ?, ?, NULL, 'FGCK01001', ?, ?)",
                   ("2027-01-01", "Icon", CARRY_FORWARD, 0, 5))
        actual = report(2026)["branches"]["13"]
        assert "mockup_stock" not in actual
        assert actual["months"]["Dec"]["cogs_close_food"] == 0
        assert actual["months"]["Dec"]["cogs_close_drink"] == 0

        db.execute("INSERT INTO document_transactions VALUES (?, ?, ?, NULL, 'FGCK01001', ?, ?)",
                   ("2027-01-01", "Terminal", CARRY_FORWARD, 2, 20))
        revised = report(2027)
        assert revised["branches"]["7"]["months"]["Jan"]["cogs_open_food"] == 40
        assert "mockup_stock" not in revised["branches"]["7"]
        assert not any("ยอดสต็อกเบื้องต้นยังตีราคาไม่ครบ" in warning for warning in revised["warnings"])


def test_build_report_totals_allocation_and_bonus():
    branches = [{"branchkey": "7", "key": "Terminal", "name_en": "T21", "name_th": "อโศก"},
                {"branchkey": "6", "key": "Mercury", "name_en": "MV", "name_th": "เมอคิวรี"}]
    sales = [{"branchkey": "7", "month": 2, "category": "food", "amount": 300},
             {"branchkey": "7", "month": 2, "category": "service", "amount": 100},
             {"branchkey": "6", "month": 2, "category": "drink", "amount": 100}]
    stock = [{"branchkey": "7", "month": 2, "kind": "open", "category": "food", "amount": 50},
             {"branchkey": "7", "month": 2, "kind": "pur", "category": "food", "amount": 100},
             {"branchkey": "7", "month": 2, "kind": "close", "category": "food", "amount": 30},
             {"branchkey": "7", "month": 2, "kind": "pur", "category": "supplies", "amount": 7}]
    lines = [line("rental", 2, "7", "ค่าเช่า", 40),
             line("expenses", 2, "7", "VAT", 999),
             line("salary", None, "7", "bonus", 10, line_type="bonus"),
             line("salary", 2, "1", "salary", 50, line_type="salary"),
             line("expenses", 2, "1", "ดอกเบี้ยเงินกู้", 20, item="ดอกเบี้ย")]

    report = build_report(2026, branches, lines, sales, stock, stock_dates={2, 3}, sales_last_day={2: 15})

    t21 = report["branches"]["Terminal"]["months"]["Feb"]
    assert t21["revenue"] == 400
    assert (t21["cogs_food"], t21["cogs_close_food"], t21["cogs"]) == (120, -30, 120)
    assert t21["gross_profit"] == 280
    assert t21["exp_supplies"] == 7
    assert t21["exp_salary"] == 10
    assert t21["direct_expense"] == 57
    assert (t21["hq_salary"], t21["interest"]) == (40, 16)
    assert t21["net_profit"] == 280 - 57 - 40 - 16
    assert t21["ebitda"] == t21["net_profit"] + 16
    mercury = report["branches"]["Mercury"]["months"]["Feb"]
    assert (mercury["hq_salary"], mercury["interest"]) == (10, 4)
    assert report["excluded"] == [{"source": "expenses", "cost_group": "VAT",
                                   "reason": "ภาษีมูลค่าเพิ่ม ไม่ใช่ค่าใช้จ่าย", "amount": 999.0}]
    assert report["warnings"] == ["ยอดขาย POS ยังไม่ครบเดือน (มีถึงวันที่): Feb 15"]
    assert report["pending_review"] == []
    assert (report["available"]["Jan"], report["available"]["Mar"]) == (["stock_close"], [])
    assert "stock_close" in report["available"]["Feb"]


def test_report_cache_refresh_and_clear(monkeypatch):
    from contextlib import nullcontext

    from app import pnl_report_api

    stored, age = {}, {"seconds": 0}

    class FakeRepository:
        def __init__(self, connection):
            pass

        def report_cache_stamp(self, year):
            return {"generated_at": stored[year][1], "age_seconds": age["seconds"]} if year in stored else None

        def report_cache_payload(self, year):
            return stored[year][0]

        def save_report_cache(self, year, payload, generated_at):
            stored[year] = (payload, generated_at)

        def clear_report_cache(self):
            stored.clear()

    calls = []
    monkeypatch.setattr(pnl_report_api, "PnlReportRepository", FakeRepository)
    monkeypatch.setattr(pnl_report_api, "open_connection", lambda: nullcontext())
    monkeypatch.setattr(pnl_report_api, "_compute_report", lambda year: calls.append(year) or {"year": year})
    monkeypatch.setattr(pnl_report_api, "_cache", {})
    response = MagicMock(headers={})

    first = pnl_report_api.report(response, {}, 2026)
    assert pnl_report_api.report(response, {}, 2026) is first
    pnl_report_api._cache.clear()  # another worker or a restart: read the stored report
    assert pnl_report_api.report(response, {}, 2026) == first
    assert calls == [2026]
    pnl_report_api.report(response, {}, 2026, refresh=True)
    age["seconds"] = pnl_report_api.REPORT_CACHE_SECONDS
    pnl_report_api.report(response, {}, 2026)
    age["seconds"] = 0
    pnl_report_api.clear_report_cache()
    assert not stored
    pnl_report_api.report(response, {}, 2026)
    assert calls == [2026] * 4
    assert "generated_at" in first


def test_only_successful_data_writes_clear_report_cache(monkeypatch):
    import asyncio

    from app import api

    cleared = []
    monkeypatch.setattr(api, "clear_report_cache", lambda: cleared.append(True))

    async def send(method, path, status):
        request = MagicMock(method=method)
        request.url.path = path

        async def call_next(_):
            return MagicMock(status_code=status)

        await api.clear_pnl_report_cache(request, call_next)

    for case in [("POST", "/api/v1/waste/7/documents/1/confirm", 200), ("DELETE", "/api/v1/pnl-equipment/1", 204),
                 ("GET", "/api/v1/waste/7/documents", 200), ("POST", "/api/v1/pnl-equipment", 422),
                 ("POST", "/api/v1/auth/login", 200), ("POST", "/api/v1/ingredients/X/base-unit/preview", 200)]:
        asyncio.run(send(*case))
    assert len(cleared) == 2


def test_intercompany_central_expense_is_excluded():
    branches = [{"branchkey": "7", "key": "7", "name_en": "T21", "name_th": None}]
    sales = [{"branchkey": "7", "month": 3, "category": "food", "amount": 1000}]
    lines = [line("expenses", 3, "7", "ค่าใช้จ่ายบริหาร", 300, item="ค่าใช้จ่ายส่วนกลาง เดือน มี.ค."),
             line("expenses", 3, "7", "ค่าใช้จ่ายบริหาร", 50, item="ค่าเครื่องเขียน")]

    report = build_report(2026, branches, lines, sales, [])

    assert report["branches"]["7"]["months"]["Mar"]["exp_admin_misc"] == 50
    assert [(e["cost_group"], e["amount"]) for e in report["excluded"]] == [("ค่าใช้จ่ายบริหาร", 300.0)]
    assert report["pending_review"] == []


@pytest.mark.parametrize("payment_type, kind", [("Finish Waste", "waste"), (" finish waste ", "waste"),
                                                ("Training", "tae"), ("Meeting", "tae"), ("สมชาย", "tae"),
                                                (None, "tae")])
def test_stock_only_kind(payment_type, kind):
    assert stock_only_kind(payment_type) == kind


def test_entertain_is_replaced_only_in_stock_only_months():
    assert classify("branch_expense", "7", "expense", "Entertain", "", stock_only=False)[0] == "exp_training"
    assert classify("branch_expense", "7", "expense", "Entertain", "", stock_only=True) == \
        (None, ENTERTAIN_REPLACED, True)
    assert classify("equipment", "7", "record", "อุปกรณ์ห้องอาหาร", "แก้วน้ำ") == ("exp_equipment", None, True)


def test_deductions_move_cost_out_of_cogs_and_recipe_food_cost():
    branches = [{"branchkey": "7", "key": "7", "name_en": "T21", "name_th": None}]
    sales = [{"branchkey": "7", "month": 12, "category": "food", "amount": 800},
             {"branchkey": "7", "month": 12, "category": "drink", "amount": 200},
             {"branchkey": "7", "month": 12, "category": "service", "amount": 50}]
    stock = [{"branchkey": "7", "month": 12, "kind": "pur", "category": "food", "amount": 300},
             {"branchkey": "7", "month": 12, "kind": "pur", "category": "drink", "amount": 60},
             {"branchkey": "7", "month": 12, "kind": "pur", "category": "supplies", "amount": 40}]
    deductions = [{"branchkey": "7", "month": 12, "kind": "tae", "category": "food", "amount": 25,
                   "source": "stock_only"},
                  {"branchkey": "7", "month": 12, "kind": "waste", "category": "drink", "amount": 10,
                   "source": "waste"},
                  {"branchkey": "7", "month": 12, "kind": "waste", "category": "supplies", "amount": 4,
                   "source": "waste"}]
    lines = [line("branch_expense", 12, "7", "Entertain", 70)]

    report = build_report(2026, branches, lines, sales, stock, deductions=deductions,
                          recipe=[{"branchkey": "7", "month": 12, "percent": 30}], stock_only_months={12})

    dec = report["branches"]["7"]["months"]["Dec"]
    assert (dec["cogs_tae_food"], dec["cogs_waste_drink"], dec["cogs_waste_total"]) == (-25, -10, -10)
    assert (dec["cogs_food"], dec["cogs_drink"], dec["cogs"]) == (275, 50, 325)
    assert (dec["exp_training"], dec["exp_waste"], dec["exp_supplies"]) == (25, 14, 36)
    assert dec["exp_admin_misc"] == 0
    assert (dec["food_cost_recipe"], dec["food_cost_recipe_base"]) == (300, 1000)
    assert report["available"]["Dec"] == ["sales", "stock", "stock_only", "waste"]
    assert [e["reason"] for e in report["excluded"]] == [ENTERTAIN_REPLACED]


def test_branches_follow_fixed_order_and_display_names():
    branches = [{"branchkey": k, "key": f"b{k}", "name_en": f"Name {k}", "name_th": None}
                for k in ("14", "10", "3", "99", "7", "5")]
    report = build_report(2026, branches, [], [], [])
    assert report["branch_order"] == ["b7", "b3", "b5", "b10", "b14", "b99"]
    assert list(report["branches"]) == report["branch_order"]
    assert (report["branches"]["b5"]["name_en"], report["branches"]["b10"]["name_en"],
            report["branches"]["b14"]["name_en"]) == ("All Seasons", "Terminal Rama 3", "Name 14")


def test_build_report_warns_when_hq_cannot_be_allocated():
    branches = [{"branchkey": "7", "key": "7", "name_en": "T21", "name_th": None}]
    report = build_report(2026, branches, [line("rental", 3, "1", "ค่าไฟ", 25)], [], [], stock_dates=set())
    assert report["branches"]["7"]["months"]["Mar"]["hq_utility"] == 0
    assert list(report["branches"]["7"]["months"]) == ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
                                                       "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    assert set(report["branches"]["7"]["months"]["Jan"].values()) == {0}
    assert (report["available"]["Jan"], report["available"]["Mar"]) == ([], ["rental"])
    assert "ไม่มียอดขาย จึงยังไม่ได้ปันส่วนค่าใช้จ่ายส่วนกลาง (CK): Mar 25.00" in report["warnings"]
    assert "ไม่มีมูลค่าสินค้ายกยอดปลายงวด ต้นทุนขายยังไม่ครบ: Mar" in report["warnings"]


def test_report_requires_pnl_view(tmp_path, monkeypatch):
    from app.api import app
    from app.portal_auth import save_user

    monkeypatch.setenv("PORTAL_AUTH_DB", str(tmp_path / "auth.sqlite3"))
    monkeypatch.setenv("PORTAL_COOKIE_SECURE", "false")
    save_user("boss", "test-password-only-123", True, [])
    save_user("staff", "test-password-only-123", False, ["food_cost.view"])
    save_user("finance", "test-password-only-123", False, ["pnl.view"])
    repo = MagicMock()
    repo.branches.return_value = [{"branchkey": "7", "key": "Terminal", "name_en": "T21", "name_th": None}]
    repo.lines.return_value = [line("rental", 11, "7", "ค่าเช่า", 40)]
    repo.sales.return_value = [{"branchkey": "7", "month": 11, "category": "food", "amount": 100}]
    repo.stock.return_value = ([], {11, 12})
    repo.sales_last_day.return_value = {11: 30}
    monkeypatch.setattr("app.pnl_report_api.open_connection", MagicMock())
    monkeypatch.setattr("app.pnl_report_api.PnlReportRepository", lambda _: repo)

    with TestClient(app) as client:
        def login(username):
            response = client.post("/api/v1/auth/login", headers={"X-Portal-Request": "1"},
                                   json={"username": username, "password": "test-password-only-123"})
            return {"X-Portal-Request": "1", "X-CSRF-Token": response.json()["csrf_token"]}

        headers = login("staff")
        assert client.get("/api/v1/pnl-report?year=2026", headers=headers).status_code == 403
        assert client.get("/admin/pnl").status_code == 403
        headers = login("finance")
        assert client.get("/admin/pnl").status_code == 200
        assert client.get("/api/v1/pnl-report/mapping", headers=headers).status_code == 200
        headers = login("boss")
        page = client.get("/admin/pnl")
        assert page.status_code == 200 and "/api/v1/pnl-report" in page.text
        response = client.get("/api/v1/pnl-report?year=2026", headers=headers)
        assert response.status_code == 200, response.text
        nov = response.json()["branches"]["Terminal"]["months"]["Nov"]
        assert (nov["revenue"], nov["exp_rent"], nov["profit_before"]) == (100, 40, 60)
        details = client.get("/api/v1/pnl-report/lines?year=2026&month=11&branch_key=7", headers=headers).json()
        assert details[0]["account"] == "exp_rent"
