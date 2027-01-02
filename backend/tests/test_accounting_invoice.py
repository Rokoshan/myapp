from contextlib import contextmanager
from copy import deepcopy
from datetime import date
from decimal import Decimal

import pytest

from app.services.accounting_invoice import (
    CANCELLED, ISSUED, DuplicateDocumentError, InvoiceError, baht_text, branch_code, build_branch, invoice_no,
    issue_receipt, issue_sets, matches_format, replace_invoice, receipt_no,
)
from app.services.accounting_invoice_pdf import invoice_html, receipt_html

NOV = date(2026, 11, 5)
INGREDIENTS = {
    "FG1": {"code": "FG1", "baseUnit": "กรัม", "units": [
        {"code": "KG", "name": "กิโลกรัม", "factorToBase": 1000}, {"code": "PK", "name": "แพ็ค", "factorToBase": 500}]},
    "FG2": {"code": "FG2", "baseUnit": "ขวด", "units": []},
    "FG3": {"code": "FG3", "baseUnit": "ชิ้น", "units": []},
    "FG4": {"code": "FG4", "baseUnit": "ชิ้น", "units": []},
}
CATEGORIES = {"FG1": "วัตถุดิบ", "FG2": "เครื่องดื่ม", "FG3": "วัตถุดิบ", "FG4": None}
SHEETS = {"วัตถุดิบ": 1, "เครื่องดื่ม": 2, "": 3}


def row(document_no, code, unit, qty, cost, direction="in", document_type="ใบรับสินค้าจากสั่งซื้อ", day=NOV):
    return {"document_no": document_no, "document_type": document_type, "document_date": day, "material_code": code,
            "material_name": code, "material_unit": unit, "qty": Decimal(str(qty)), "material_cost": Decimal(str(cost)),
            "direction": direction}


def build(rows, equipment=(), sheets=SHEETS, settings=None):
    return build_branch(list(rows), list(equipment), INGREDIENTS, CATEGORIES, sheets, settings or {},
                        {"FG1": "กิโลกรัม"})


def test_document_format_must_match_type_month_and_year():
    assert matches_format(row("001RO112569/000001", "FG1", "กรัม", 1, 1))
    assert not matches_format(row("001RT112569/000001", "FG1", "กรัม", 1, 1))
    assert not matches_format(row("001RO102569/000001", "FG1", "กรัม", 1, 1))
    assert not matches_format(row("001RO112569/00001", "FG1", "กรัม", 1, 1))
    assert not matches_format(row("RO-0001", "FG1", "กรัม", 1, 1))


def test_units_are_converted_before_netting_transfers_out():
    result = build([
        row("001RO112569/000001", "FG1", "กิโลกรัม", 2, 100),
        row("001RT112569/000002", "FG1", "กรัม", 1000, "0.1", document_type="ใบรับสินค้าจากโอนถ่าย"),
        row("001WT112569/000003", "FG1", "แพ็ค", 1, 50, "out", "เอกสารโอนย้ายสินค้า"),
        row("001WT112569/000004", "FG2", "ขวด", 3, 20, "out", "เอกสารโอนย้ายสินค้า"),
        row("BAD-1", "FG1", "กิโลกรัม", 100, 100),
    ])
    assert result["blockers"] == []
    assert result["skipped_documents"] == ["BAD-1"]
    [sheet] = result["sheets"]
    [line] = sheet["lines"]
    assert (sheet["sheet_no"], line["material_code"], line["unit"]) == (1, "FG1", "กิโลกรัม")
    assert (line["base_quantity"], line["quantity"], line["amount"], line["unit_price"]) == (
        Decimal(2500), Decimal("2.5"), Decimal("250.00"), Decimal("100.0000"))
    assert (sheet["subtotal"], sheet["vat"], sheet["total"]) == (Decimal("250.00"), Decimal("17.50"), Decimal("267.50"))
    assert [item["material_code"] for item in result["excluded"]] == ["FG2"]


def test_settings_unit_overrides_order_unit():
    result = build([row("001RO112569/000001", "FG1", "กิโลกรัม", 2, 100)], settings={"FG1": "แพ็ค"})
    line = result["sheets"][0]["lines"][0]
    assert (line["quantity"], line["unit"], line["unit_price"]) == (Decimal(4), "แพ็ค", Decimal("50.0000"))


def test_unconvertible_units_and_unmapped_categories_block():
    result = build([row("001RO112569/000001", "FG3", "กล่อง", 1, 10), row("001RO112569/000002", "FG9", "ชิ้น", 1, 5),
                    row("001RO112569/000003", "FG4", "ชิ้น", 1, 10)], sheets={"วัตถุดิบ": 1})
    assert {item["material_code"] for item in result["unconvertible"]} == {"FG3", "FG9"}
    assert result["unmapped"] == [{"category": "", "material_codes": ["FG4"]}]
    assert len(result["blockers"]) == 3


def test_equipment_is_sheet_six_with_its_unit():
    result = build([row("001RO112569/000001", "FG4", "ชิ้น", 1, 10)], equipment=[
        {"item_name": "จาน", "quantity": Decimal(4), "unit": "ใบ", "net_amount": Decimal("100.00"), "entry_date": NOV}])
    assert [sheet["sheet_no"] for sheet in result["sheets"]] == [3, 6]
    line = result["sheets"][1]["lines"][0]
    assert (line["unit"], line["unit_price"], result["sheets"][1]["total"]) == ("ใบ", Decimal("25.0000"), Decimal("107.00"))


def test_document_numbers():
    assert invoice_no("1", 2026, 11, 1) == "DV012611-01"
    assert receipt_no("13", 2026, 11, 12, 2) == "RC13261112-02"
    with pytest.raises(InvoiceError):
        branch_code("HQ1")


@pytest.mark.parametrize("amount, text", [
    ("1021.50", "หนึ่งพันยี่สิบเอ็ดบาทห้าสิบสตางค์"), ("1", "หนึ่งบาทถ้วน"), ("11", "สิบเอ็ดบาทถ้วน"),
    ("0.25", "ศูนย์บาทยี่สิบห้าสตางค์"), ("2100000", "สองล้านหนึ่งแสนบาทถ้วน"), ("21000001", "ยี่สิบเอ็ดล้านเอ็ดบาทถ้วน"),
])
def test_baht_text(amount, text):
    assert baht_text(Decimal(amount)) == text


class FakeRepo:
    def __init__(self):
        self.sets, self.invoices, self.receipts = {}, {}, {}

    @contextmanager
    def transaction(self):
        saved = deepcopy((self.sets, self.invoices, self.receipts))
        try:
            yield
        except BaseException:
            self.sets, self.invoices, self.receipts = saved
            raise

    def existing_sets(self, year, month):
        return [s["branchkey"] for s in self.sets.values() if (s["period_year"], s["period_month"]) == (year, month)]

    def create_set(self, branchkey, year, month, username):
        if branchkey in self.existing_sets(year, month):
            raise DuplicateDocumentError(branchkey)
        set_id = len(self.sets) + 1
        self.sets[set_id] = {"id": set_id, "branchkey": branchkey, "period_year": year, "period_month": month}
        return set_id

    def insert_invoice(self, set_id, payload, pdf, username, replaces_id=None):
        invoice_id = len(self.invoices) + 1
        self.invoices[invoice_id] = {"id": invoice_id, "set_id": set_id, "doc_no": payload["doc_no"],
                                     "seq": payload["seq"], "sheet_no": payload["sheet_no"], "status": ISSUED,
                                     "issue_date": date.fromisoformat(payload["issue_date"]), "payload_json": payload,
                                     "pdf": pdf, "replaces_id": replaces_id}
        return invoice_id

    def invoice(self, invoice_id, lock=False):
        invoice = self.invoices.get(invoice_id)
        if invoice is None:
            return None
        s = self.sets[invoice["set_id"]]
        return {**invoice, "branchkey": s["branchkey"], "period_year": s["period_year"],
                "period_month": s["period_month"]}

    def lock_set(self, set_id):
        return self.sets[set_id]

    def next_seq(self, set_id):
        return max(i["seq"] for i in self.invoices.values() if i["set_id"] == set_id) + 1

    def cancel_invoice(self, invoice_id, replaced_by_id, reason, username):
        self.invoices[invoice_id].update(status=CANCELLED, replaced_by_id=replaced_by_id, cancel_reason=reason)

    def receipt_of(self, invoice_id):
        return next((r for r in self.receipts.values() if r["invoice_id"] == invoice_id), None)

    def insert_receipt(self, invoice_id, payload, pdf, username):
        receipt_id = len(self.receipts) + 1
        self.receipts[receipt_id] = {"id": receipt_id, "invoice_id": invoice_id, "doc_no": payload["doc_no"],
                                     "payload": payload, "pdf": pdf}
        return receipt_id


ISSUER = {"id": 1, "name": "ผู้ออก"}
CUSTOMER = {"id": 2, "name": "ลูกค้า"}


def render(payloads):
    return [f"pdf:{payload['doc_no']}".encode() for payload in payloads]


def branch_request(branchkey, result):
    return {"branch": {"branchkey": branchkey, "name": f"สาขา {branchkey}"}, "result": result, "issuer": ISSUER,
            "customer": CUSTOMER}


def two_sheets():
    return build([row("001RO112569/000001", "FG1", "กิโลกรัม", 2, 100),
                  row("001RO112569/000002", "FG2", "ขวด", 2, 30)])


def test_issue_numbers_sheets_in_order_and_freezes_pdf():
    repo = FakeRepo()
    issued = issue_sets(repo, [branch_request("7", two_sheets()), branch_request("13", build([
        row("011RO112569/000001", "FG2", "ขวด", 1, 30)]))], 2026, 11, date(2026, 12, 1), "admin", render)
    assert [item["doc_no"] for item in issued] == ["DV072611-01", "DV072611-02", "DV132611-01"]
    first = repo.invoices[1]
    assert first["pdf"] == b"pdf:DV072611-01"
    assert first["payload_json"]["total"] == "214"
    assert first["payload_json"]["customer"] == CUSTOMER
    assert first["payload_json"]["total_text"] == "สองร้อยสิบสี่บาทถ้วน"


def test_issue_is_all_or_nothing():
    repo = FakeRepo()
    blocked = build([row("001RO112569/000001", "FG3", "กล่อง", 1, 10)])
    with pytest.raises(InvoiceError) as error:
        issue_sets(repo, [branch_request("7", two_sheets()), branch_request("13", blocked)], 2026, 11,
                   date(2026, 12, 1), "admin", render)
    assert error.value.status == 422 and repo.sets == {} and repo.invoices == {}
    issue_sets(repo, [branch_request("7", two_sheets())], 2026, 11, date(2026, 12, 1), "admin", render)
    with pytest.raises(InvoiceError) as error:
        issue_sets(repo, [branch_request("7", two_sheets())], 2026, 11, date(2026, 12, 1), "admin", render)
    assert error.value.status == 409


def test_replace_cancels_old_and_uses_next_number_then_receipt_blocks_replacing():
    repo = FakeRepo()
    issue_sets(repo, [branch_request("7", two_sheets())], 2026, 11, date(2026, 12, 1), "admin", render)
    recalculated = build([row("001RO112569/000001", "FG1", "กิโลกรัม", 3, 100),
                          row("001RO112569/000002", "FG2", "ขวด", 2, 30)])
    new = replace_invoice(repo, 1, recalculated, None, {"id": 3, "name": "ลูกค้าใหม่"}, date(2026, 12, 2),
                          "แก้จำนวน", "admin", render)
    assert new == {"id": 3, "doc_no": "DV072611-03", "cancelled_id": 1}
    assert repo.invoices[1]["status"] == CANCELLED and repo.invoices[1]["replaced_by_id"] == 3
    payload = repo.invoices[3]["payload_json"]
    assert (payload["replaces_no"], payload["total"], payload["customer"]["name"]) == ("DV072611-01", "321", "ลูกค้าใหม่")
    with pytest.raises(InvoiceError):
        replace_invoice(repo, 1, recalculated, None, None, date(2026, 12, 2), "ซ้ำ", "admin", render)

    receipt = issue_receipt(repo, 3, date(2027, 1, 10), None, "admin", render)
    assert receipt["doc_no"] == "RC07261101-03"
    assert repo.receipts[1]["payload"]["invoice_no"] == "DV072611-03"
    with pytest.raises(InvoiceError) as error:
        issue_receipt(repo, 3, date(2027, 1, 10), None, "admin", render)
    assert error.value.status == 409
    with pytest.raises(InvoiceError) as error:
        replace_invoice(repo, 3, recalculated, None, None, date(2027, 1, 11), "แก้", "admin", render)
    assert error.value.status == 409


def test_receipt_date_not_before_invoice():
    repo = FakeRepo()
    issue_sets(repo, [branch_request("7", two_sheets())], 2026, 11, date(2026, 12, 1), "admin", render)
    with pytest.raises(InvoiceError) as error:
        issue_receipt(repo, 1, date(2026, 11, 30), None, "admin", render)
    assert error.value.status == 422


def test_pdf_html_has_copy_labels_numbers_and_totals():
    repo = FakeRepo()
    issue_sets(repo, [branch_request("7", two_sheets())], 2026, 11, date(2026, 12, 1), "admin", render)
    payload = repo.invoices[1]["payload_json"]
    html = invoice_html(payload, "สำเนา")
    assert all(text in html for text in ("สำเนา", "DV072611-01", "1 ธันวาคม 2569", "พฤศจิกายน 2569", "200.00",
                                         "14.00", "214.00", "สองร้อยสิบสี่บาทถ้วน", "กิโลกรัม"))
    issue_receipt(repo, 1, date(2026, 12, 20), "โอนเงิน", "admin", render)
    html = receipt_html(repo.receipts[1]["payload"], "ต้นฉบับ")
    assert all(text in html for text in ("ใบเสร็จรับเงิน", "RC07261112-01", "DV072611-01", "214.00", "โอนเงิน"))
