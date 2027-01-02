"""Accounting invoices (ใบส่งของ/ใบแจ้งหนี้/ใบกำกับภาษี) of a branch and month, and their receipts.

Lines come from the branch's goods receipts in document_transactions (ใบรับสินค้าจากสั่งซื้อ RO,
ใบรับสินค้าจากโอนถ่าย RT, ใบรับสินค้าตรง DR) minus its transfers out (เอกสารโอนย้ายสินค้า WT with the branch as
from_branch). Only documents whose number follows [branch 3][type 2][MM][YYYY B.E.]/[6 digits], with the type
and month of the document, are used. Every row is converted to the ingredient base unit, grouped per material
for the month, and materials whose net quantity or amount is not positive are left out. Sheets 1-5 follow the
accountingCategory of the ingredient (mapped in Settings); sheet 6 holds the restaurant equipment records.
Quantities are shown in the Settings unit, else the Order From unit, else the base unit.

Numbers: DV{branchkey:2}{YY}{MM}-{seq:2} for invoices and RC{branchkey:2}{YY}{MM}{issue MM}-{seq of the invoice}
for receipts, YY/MM being the month of the data. A replacement invoice gets the next free sequence of its set
and the replaced one stays as CANCELLED.
"""

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from app.services.recipe_costing import find_unit

RECEIPT_TYPES = {"ใบรับสินค้าจากสั่งซื้อ": "RO", "ใบรับสินค้าจากโอนถ่าย": "RT", "ใบรับสินค้าตรง": "DR"}
TRANSFER_OUT_TYPE = "เอกสารโอนย้ายสินค้า"
DOCUMENT_TYPES = {**RECEIPT_TYPES, TRANSFER_OUT_TYPE: "WT"}
DOCUMENT_NO = re.compile(r"[0-9A-Z]{3}(RO|RT|DR|WT)(\d{2})(\d{4})/\d{6}")
CATEGORY_SHEETS = range(1, 6)
EQUIPMENT_SHEET = 6
EQUIPMENT_TITLE = "อุปกรณ์ห้องอาหาร"
NO_CATEGORY = ""
VAT_RATE = Decimal("0.07")
CENT = Decimal("0.01")
ISSUED = "ISSUED"
CANCELLED = "CANCELLED"


class InvoiceError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, ROUND_HALF_UP)


def matches_format(row: dict) -> bool:
    """The number follows the document format, with the row's document type, month and year (B.E.)."""
    found = DOCUMENT_NO.fullmatch((row.get("document_no") or "").strip())
    day = row["document_date"]
    return bool(found) and found[1] == DOCUMENT_TYPES.get(row["document_type"]) \
        and int(found[2]) == day.month and int(found[3]) == day.year + 543


def branch_code(branchkey: str) -> str:
    if not str(branchkey).isdigit() or len(str(branchkey)) > 2:
        raise InvoiceError(422, f"branchkey {branchkey} ใช้ในเลขเอกสารไม่ได้ (ต้องเป็นตัวเลขไม่เกิน 2 หลัก)")
    return str(branchkey).zfill(2)


def invoice_no(branchkey: str, year: int, month: int, seq: int) -> str:
    return f"DV{branch_code(branchkey)}{year % 100:02d}{month:02d}-{seq:02d}"


def receipt_no(branchkey: str, year: int, month: int, issue_month: int, seq: int) -> str:
    return f"RC{branch_code(branchkey)}{year % 100:02d}{month:02d}{issue_month:02d}-{seq:02d}"


@dataclass
class _Group:
    code: str
    name: str | None = None
    base_unit: str | None = None
    in_quantity: Decimal = Decimal(0)
    out_quantity: Decimal = Decimal(0)
    in_amount: Decimal = Decimal(0)
    out_amount: Decimal = Decimal(0)
    documents: set = field(default_factory=set)


def _display(ingredient: dict, code: str, settings: dict, order_units: dict) -> tuple[str, Decimal]:
    """(unit, base units per unit) shown on the invoice; the base unit when the chosen unit does not convert."""
    for unit in (settings.get(code), order_units.get(code)):
        found = find_unit(ingredient, unit) if unit else None
        if found and found[2] > 0:
            return unit, found[2]
    return ingredient["baseUnit"], Decimal(1)


def build_branch(rows: list[dict], equipment: list[dict], ingredients: dict, categories: dict, sheet_map: dict,
                 settings_units: dict, order_units: dict) -> dict:
    """Sheets, left-out materials and the problems that block issuing for one branch and month.

    rows: document_transactions of the branch (receipts) and its transfers out, with `direction` in/out.
    categories: {material_code: accountingCategory}; sheet_map: {accountingCategory or "": sheet 1-5}.
    """
    groups: dict[str, _Group] = {}
    skipped, unconvertible = set(), {}
    for row in rows:
        if not matches_format(row):
            skipped.add(row["document_no"])
            continue
        code = row["material_code"].strip()
        ingredient = ingredients.get(code)
        found = find_unit(ingredient, row["material_unit"]) if ingredient and ingredient.get("baseUnit") else None
        if not found or found[2] <= 0:
            unconvertible[(code, row["material_unit"])] = {
                "material_code": code, "material_name": row.get("material_name"), "unit": row["material_unit"],
                "reason": "ไม่พบวัตถุดิบใน Ingredient" if not ingredient else "ไม่มีตัวคูณของหน่วยนี้"}
            continue
        group = groups.setdefault(code, _Group(code, row.get("material_name"), ingredient["baseUnit"]))
        quantity = Decimal(row["qty"]) * found[2]
        amount = Decimal(row["qty"]) * Decimal(row["material_cost"] or 0)
        if row["direction"] == "in":
            group.in_quantity += quantity
            group.in_amount += amount
        else:
            group.out_quantity += quantity
            group.out_amount += amount
        group.documents.add(row["document_no"])

    sheets: dict[int, list] = defaultdict(list)
    excluded, unmapped = [], {}
    for code in sorted(groups):
        group = groups[code]
        quantity, amount = group.in_quantity - group.out_quantity, money(group.in_amount - group.out_amount)
        summary = {"material_code": code, "material_name": group.name, "base_unit": group.base_unit,
                   "in_quantity": group.in_quantity, "out_quantity": group.out_quantity,
                   "base_quantity": quantity, "amount": amount}
        if quantity <= 0 or amount <= 0:
            excluded.append({**summary, "reason": "ยอดสุทธิติดลบหรือเป็นศูนย์"})
            continue
        category = (categories.get(code) or NO_CATEGORY).strip()
        sheet = sheet_map.get(category)
        if sheet not in CATEGORY_SHEETS:
            unmapped.setdefault(category, []).append(code)
            continue
        unit, factor = _display(ingredients[code], code, settings_units, order_units)
        shown = quantity / factor
        sheets[sheet].append({**summary, "category": category, "quantity": shown, "unit": unit,
                              "unit_price": (amount / shown).quantize(Decimal("0.0001"), ROUND_HALF_UP),
                              "documents": len(group.documents)})
    for row in equipment:
        amount = money(Decimal(row["net_amount"]))
        quantity = Decimal(row["quantity"])
        sheets[EQUIPMENT_SHEET].append({
            "material_code": None, "material_name": row["item_name"], "category": EQUIPMENT_TITLE,
            "quantity": quantity, "unit": row.get("unit") or "-", "amount": amount, "entry_date": row["entry_date"],
            "unit_price": (amount / quantity).quantize(Decimal("0.0001"), ROUND_HALF_UP)})

    titles = _sheet_titles(sheet_map)
    result_sheets = []
    for sheet in sorted(sheets):
        subtotal = sum((line["amount"] for line in sheets[sheet]), Decimal(0))
        vat = money(subtotal * VAT_RATE)
        result_sheets.append({"sheet_no": sheet, "title": titles.get(sheet, f"แผ่นที่ {sheet}"), "lines": sheets[sheet],
                              "subtotal": subtotal, "vat_rate": VAT_RATE, "vat": vat, "total": subtotal + vat})
    blockers = [f"ไม่มีตัวคูณหน่วย {item['material_code']} {item['material_name'] or ''} หน่วย {item['unit']}"
                f" ({item['reason']})" for item in unconvertible.values()]
    blockers += [f"หมวดบัญชี \"{category or '(ไม่มีหมวด)'}\" ยังไม่ได้กำหนดแผ่น: {', '.join(codes)}"
                 for category, codes in sorted(unmapped.items())]
    return {"sheets": result_sheets, "excluded": excluded, "skipped_documents": sorted(skipped),
            "unconvertible": list(unconvertible.values()),
            "unmapped": [{"category": category, "material_codes": codes} for category, codes in sorted(unmapped.items())],
            "blockers": blockers}


def _sheet_titles(sheet_map: dict) -> dict[int, str]:
    names = defaultdict(list)
    for category, sheet in sorted(sheet_map.items()):
        names[sheet].append(category or "(ไม่มีหมวด)")
    titles = {sheet: " / ".join(categories) for sheet, categories in names.items()}
    titles[EQUIPMENT_SHEET] = EQUIPMENT_TITLE
    return titles


DIGITS = ["", "หนึ่ง", "สอง", "สาม", "สี่", "ห้า", "หก", "เจ็ด", "แปด", "เก้า"]
PLACES = ["", "สิบ", "ร้อย", "พัน", "หมื่น", "แสน"]


def _thai_number(number: int, more_before: bool = False) -> str:
    """Thai words of a non-negative integer; more_before when higher digits (millions) precede it."""
    if number >= 1_000_000:
        millions, rest = divmod(number, 1_000_000)
        return _thai_number(millions, more_before) + "ล้าน" + _thai_number(rest, True)
    text, digits = "", str(number)
    for index, char in enumerate(digits):
        digit, place = int(char), len(digits) - index - 1
        if digit == 0:
            continue
        if place == 1 and digit == 1:
            text += "สิบ"
        elif place == 1 and digit == 2:
            text += "ยี่สิบ"
        elif place == 0 and digit == 1 and (len(digits) > 1 or more_before):
            text += "เอ็ด"
        else:
            text += DIGITS[digit] + PLACES[place]
    return text


def baht_text(amount: Decimal) -> str:
    """Thai words of a baht amount, e.g. 1021.50 -> หนึ่งพันยี่สิบเอ็ดบาทห้าสิบสตางค์."""
    baht, satang = divmod(int(money(amount) * 100), 100)
    words = (_thai_number(baht) or "ศูนย์") + "บาท"
    return words + (_thai_number(satang) + "สตางค์" if satang else "ถ้วน")


# --- issuing ------------------------------------------------------------------------------------

PARTY_FIELDS = ("id", "name", "tax_id", "branch_label", "address", "phone")


def plain(value):
    """JSON-ready copy: Decimal as exact strings, dates as ISO text."""
    if isinstance(value, Decimal):
        text = format(value.normalize(), "f")
        return "0" if text in ("-0", "") else text
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    return value


def party_snapshot(parties: list[dict], party_id: int, role: str) -> dict:
    """Frozen copy of an active party that may act as `role` (issuer or customer)."""
    party = next((item for item in parties if item["id"] == party_id), None)
    if party is None or not party[f"is_{role}"]:
        raise InvoiceError(422, f"ไม่พบ{'ผู้ออกเอกสาร' if role == 'issuer' else 'ลูกค้า'} id {party_id}")
    return {key: party.get(key) for key in PARTY_FIELDS}


def invoice_payload(branch: dict, year: int, month: int, sheet: dict, seq: int, issue_date: date, issuer: dict,
                    customer: dict, replaces_no: str | None = None) -> dict:
    """Frozen content of one invoice; branch = {branchkey, name}."""
    lines = [{"material_code": line["material_code"], "material_name": line["material_name"],
              "quantity": line["quantity"].quantize(Decimal("0.001"), ROUND_HALF_UP), "unit": line["unit"],
              "unit_price": line["unit_price"], "amount": line["amount"]} for line in sheet["lines"]]
    payload = {"doc_no": invoice_no(branch["branchkey"], year, month, seq), "seq": seq, "status": ISSUED,
               "sheet_no": sheet["sheet_no"], "title": sheet["title"], "issue_date": issue_date,
               "period": {"year": year, "month": month}, "branch": branch, "issuer": issuer, "customer": customer,
               "lines": lines, "subtotal": sheet["subtotal"], "vat_rate": sheet["vat_rate"], "vat": sheet["vat"],
               "total": sheet["total"], "total_text": baht_text(sheet["total"]), "replaces_no": replaces_no}
    return plain(payload)


def receipt_payload(invoice: dict, issue_date: date, note: str | None) -> dict:
    """Receipt of a whole invoice; invoice = repository row with payload_json."""
    source = invoice["payload_json"]
    payload = {key: source[key] for key in ("branch", "period", "issuer", "customer", "title", "subtotal",
                                             "vat_rate", "vat", "total", "total_text")}
    payload.update({"doc_no": receipt_no(invoice["branchkey"], invoice["period_year"], invoice["period_month"],
                                         issue_date.month, invoice["seq"]),
                    "issue_date": issue_date, "invoice_id": invoice["id"], "invoice_no": invoice["doc_no"],
                    "invoice_date": invoice["issue_date"], "note": note or None})
    return plain(payload)


def issue_sets(repo, branches: list[dict], year: int, month: int, issue_date: date, username: str,
               render) -> list[dict]:
    """Issue the invoices of several branches for a month, all or none.

    branches: [{branch: {branchkey, name}, result: build_branch(...), issuer, customer}] with party snapshots.
    render(payloads) -> one PDF per payload. Numbers are 01.. over the sheets with lines, in sheet order.
    """
    taken = set(repo.existing_sets(year, month))
    for item in branches:
        branch, result = item["branch"], item["result"]
        if branch["branchkey"] in taken:
            raise InvoiceError(409, f"สาขา {branch['name']} ออกเอกสารเดือนนี้แล้ว (ใช้การออกฉบับแทน)")
        if result["blockers"]:
            raise InvoiceError(422, f"สาขา {branch['name']} ยังออกเอกสารไม่ได้: {result['blockers'][0]}")
        if not result["sheets"]:
            raise InvoiceError(422, f"สาขา {branch['name']} ไม่มีรายการในเดือนนี้")
    planned = [(item, [invoice_payload(item["branch"], year, month, sheet, seq, issue_date, item["issuer"],
                                       item["customer"]) for seq, sheet in enumerate(item["result"]["sheets"], 1)])
               for item in branches]
    pdfs = iter(render([payload for _, payloads in planned for payload in payloads]))
    issued = []
    try:
        with repo.transaction():
            for item, payloads in planned:
                set_id = repo.create_set(item["branch"]["branchkey"], year, month, username)
                for payload in payloads:
                    invoice_id = repo.insert_invoice(set_id, payload, next(pdfs), username)
                    issued.append({"id": invoice_id, "set_id": set_id, "doc_no": payload["doc_no"]})
    except DuplicateDocumentError as exc:
        raise InvoiceError(409, f"เลขเอกสารหรือชุดเอกสาร {exc} มีอยู่แล้ว กรุณาโหลดข้อมูลใหม่") from exc
    return issued


def replace_invoice(repo, invoice_id: int, result: dict, issuer: dict | None, customer: dict | None,
                    issue_date: date, reason: str, username: str, render) -> dict:
    """Cancel an issued invoice without a receipt and issue its sheet again, recalculated, with a new number."""
    old = _replaceable(repo, invoice_id)
    sheet = next((item for item in result["sheets"] if item["sheet_no"] == old["sheet_no"]), None)
    if result["blockers"]:
        raise InvoiceError(422, f"ยังออกเอกสารไม่ได้: {result['blockers'][0]}")
    if sheet is None:
        raise InvoiceError(422, "แผ่นนี้ไม่มีรายการแล้วตามข้อมูลปัจจุบัน")
    source = old["payload_json"]
    seq = repo.next_seq(old["set_id"])
    payload = invoice_payload(source["branch"], old["period_year"], old["period_month"], sheet, seq, issue_date,
                              issuer or source["issuer"], customer or source["customer"], old["doc_no"])
    pdf = render([payload])[0]
    try:
        with repo.transaction():
            repo.lock_set(old["set_id"])
            _replaceable(repo, invoice_id, lock=True)
            if repo.next_seq(old["set_id"]) != seq:
                raise InvoiceError(409, "มีการออกเอกสารในชุดนี้พร้อมกัน กรุณาลองใหม่")
            new_id = repo.insert_invoice(old["set_id"], payload, pdf, username, replaces_id=invoice_id)
            repo.cancel_invoice(invoice_id, new_id, reason, username)
    except DuplicateDocumentError as exc:
        raise InvoiceError(409, f"เลขเอกสาร {exc} มีอยู่แล้ว กรุณาลองใหม่") from exc
    return {"id": new_id, "doc_no": payload["doc_no"], "cancelled_id": invoice_id}


def _replaceable(repo, invoice_id: int, lock: bool = False) -> dict:
    invoice = repo.invoice(invoice_id, lock=lock)
    if invoice is None:
        raise InvoiceError(404, "ไม่พบใบแจ้งหนี้")
    if invoice["status"] != ISSUED:
        raise InvoiceError(409, f"ใบแจ้งหนี้ {invoice['doc_no']} ถูกยกเลิกแล้ว")
    receipt = repo.receipt_of(invoice_id)
    if receipt is not None:
        raise InvoiceError(409, f"ใบแจ้งหนี้ {invoice['doc_no']} ออกใบเสร็จ {receipt['doc_no']} แล้ว")
    return invoice


def issue_receipt(repo, invoice_id: int, issue_date: date, note: str | None, username: str, render) -> dict:
    """Receipt for the full amount of an issued invoice; one receipt per invoice."""
    invoice = _replaceable(repo, invoice_id)
    if issue_date < invoice["issue_date"]:
        raise InvoiceError(422, "วันที่ใบเสร็จต้องไม่ก่อนวันที่ใบแจ้งหนี้")
    payload = receipt_payload(invoice, issue_date, note)
    pdf = render([payload])[0]
    try:
        with repo.transaction():
            _replaceable(repo, invoice_id, lock=True)
            receipt_id = repo.insert_receipt(invoice_id, payload, pdf, username)
    except DuplicateDocumentError as exc:
        raise InvoiceError(409, f"เลขใบเสร็จ {exc} มีอยู่แล้ว") from exc
    return {"id": receipt_id, "doc_no": payload["doc_no"]}


class DuplicateDocumentError(Exception):
    """A set, invoice or receipt number that already exists (raised by the repository)."""
