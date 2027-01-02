"""PDF of accounting invoices and receipts from their frozen payloads (app/services/accounting_invoice.py).

Every document is printed twice, ต้นฉบับ then สำเนา, each starting on a new A4 portrait page.
Call render_documents_pdf from a worker thread or a plain synchronous program.
"""

import asyncio
import html
import sys
from datetime import date
from decimal import Decimal

from playwright.async_api import async_playwright

COPIES = ("ต้นฉบับ", "สำเนา")
THAI_MONTHS = ["", "มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม", "มิถุนายน", "กรกฎาคม", "สิงหาคม",
               "กันยายน", "ตุลาคม", "พฤศจิกายน", "ธันวาคม"]
STYLE = """
@page { size: A4 portrait; margin: 12mm 10mm; }
body { font-family: Tahoma, "Loma", "Garuda", Arial, sans-serif; font-size: 11px; color: #111; margin: 0; }
.doc { break-after: page; }
.doc:last-child { break-after: auto; }
.head { display: flex; justify-content: space-between; gap: 16px; }
.party b { font-size: 13px; }
.title { text-align: right; }
.title h1 { font-size: 17px; margin: 0 0 4px; }
.copy { display: inline-block; border: 1px solid #111; padding: 1px 10px; margin-bottom: 6px; }
.box { display: flex; justify-content: space-between; gap: 16px; border: 1px solid #111; padding: 6px 8px;
       margin: 10px 0; }
.line { white-space: pre-line; }
table { border-collapse: collapse; width: 100%; table-layout: fixed; }
td { overflow-wrap: anywhere; }
thead { display: table-header-group; }
tr { break-inside: avoid; }
th, td { border: 1px solid #111; padding: 3px 5px; vertical-align: top; }
th { background: #eee; }
.num { text-align: right; white-space: nowrap; }
.center { text-align: center; }
.totals td { border: 1px solid #111; }
.sign { display: flex; justify-content: space-around; margin-top: 40px; text-align: center; break-inside: avoid; }
.sign div { width: 40%; }
.cancelled { color: #b00; font-weight: bold; font-size: 14px; }
"""


def _e(value) -> str:
    return html.escape("" if value is None else str(value))


def _amount(value, places: int = 2) -> str:
    return f"{Decimal(str(value)):,.{places}f}"


def _quantity(value) -> str:
    text = f"{Decimal(str(value)):,.3f}".rstrip("0").rstrip(".")
    return text or "0"


def _price(value) -> str:
    """Unit price with 2 to 4 decimals."""
    text = f"{Decimal(str(value)):,.4f}"
    while text.endswith("0") and len(text.rsplit(".", 1)[1]) > 2:
        text = text[:-1]
    return text


def thai_date(value) -> str:
    day = date.fromisoformat(value) if isinstance(value, str) else value
    return f"{day.day} {THAI_MONTHS[day.month]} {day.year + 543}"


def period_text(period: dict) -> str:
    return f"{THAI_MONTHS[period['month']]} {period['year'] + 543}"


def _party(party: dict | None) -> str:
    if not party:
        return ""
    lines = [f"<b>{_e(party.get('name'))}</b>"]
    if party.get("branch_label"):
        lines.append(_e(party["branch_label"]))
    if party.get("address"):
        lines.append(f'<span class="line">{_e(party["address"])}</span>')
    if party.get("tax_id"):
        lines.append(f"เลขประจำตัวผู้เสียภาษี {_e(party['tax_id'])}")
    if party.get("phone"):
        lines.append(f"โทร {_e(party['phone'])}")
    return "<br>".join(lines)


def _head(title: str, copy: str, payload: dict, fields: list[tuple[str, str]]) -> str:
    rows = "".join(f"<div>{_e(label)} <b>{_e(value)}</b></div>" for label, value in fields)
    cancelled = '<div class="cancelled">ยกเลิก</div>' if payload.get("status") == "CANCELLED" else ""
    return (f'<div class="head"><div class="party">{_party(payload.get("issuer"))}</div>'
            f'<div class="title"><span class="copy">{_e(copy)}</span><h1>{_e(title)}</h1>{rows}{cancelled}</div></div>'
            f'<div class="box"><div><div>ลูกค้า</div><div class="party">{_party(payload.get("customer"))}</div></div>'
            f'<div>สาขา <b>{_e(payload["branch"]["name"])}</b><br>ข้อมูลเดือน <b>{_e(period_text(payload["period"]))}</b>'
            f'<br>หมวด <b>{_e(payload.get("title"))}</b></div></div>')


def _totals(payload: dict, columns: int) -> str:
    vat_percent = _quantity(Decimal(str(payload["vat_rate"])) * 100)
    span = columns - 1
    return (f'<tr class="totals"><td colspan="{span}" class="num">รวมเป็นเงิน</td>'
            f'<td class="num">{_amount(payload["subtotal"])}</td></tr>'
            f'<tr class="totals"><td colspan="{span}" class="num">ภาษีมูลค่าเพิ่ม {vat_percent}%</td>'
            f'<td class="num">{_amount(payload["vat"])}</td></tr>'
            f'<tr class="totals"><td colspan="{span - 1}">({_e(payload["total_text"])})</td>'
            f'<td class="num"><b>จำนวนเงินรวมทั้งสิ้น</b></td>'
            f'<td class="num"><b>{_amount(payload["total"])}</b></td></tr>')


def _signatures(left: str, right: str) -> str:
    return (f'<div class="sign"><div>..............................................<br>{_e(left)}<br>'
            f'วันที่ ........../........../..........</div><div>..............................................<br>'
            f'{_e(right)}<br>วันที่ ........../........../..........</div></div>')


def invoice_html(payload: dict, copy: str) -> str:
    head = _head("ใบส่งของ / ใบแจ้งหนี้ / ใบกำกับภาษี", copy, payload,
                 [("เลขที่", payload["doc_no"]), ("วันที่", thai_date(payload["issue_date"]))])
    if payload.get("replaces_no"):
        head += f'<div>ออกแทนฉบับเลขที่ {_e(payload["replaces_no"])}</div>'
    rows = "".join(
        f'<tr><td class="center">{index}</td><td>{_e(line.get("material_code") or "")}</td>'
        f'<td>{_e(line["material_name"])}</td><td class="num">{_quantity(line["quantity"])}</td>'
        f'<td>{_e(line["unit"])}</td><td class="num">{_price(line["unit_price"])}</td>'
        f'<td class="num">{_amount(line["amount"])}</td></tr>'
        for index, line in enumerate(payload["lines"], 1))
    table = ('<table><thead><tr><th class="center" style="width:6%">ลำดับ</th><th style="width:12%">รหัส</th>'
             '<th>รายการ</th><th class="num" style="width:10%">จำนวน</th><th style="width:9%">หน่วย</th>'
             '<th class="num" style="width:12%">ราคาต่อหน่วย</th><th class="num" style="width:14%">จำนวนเงิน</th></tr></thead>'
             f'<tbody>{rows}{_totals(payload, 7)}</tbody></table>')
    return f'<section class="doc">{head}{table}{_signatures("ผู้รับสินค้า", "ผู้ส่งสินค้า / ผู้มีอำนาจลงนาม")}</section>'


def receipt_html(payload: dict, copy: str) -> str:
    head = _head("ใบเสร็จรับเงิน", copy, payload,
                 [("เลขที่", payload["doc_no"]), ("วันที่", thai_date(payload["issue_date"]))])
    row = (f'<tr><td class="center">1</td><td>ชำระค่าสินค้าตามใบแจ้งหนี้เลขที่ {_e(payload["invoice_no"])} '
           f'ลงวันที่ {_e(thai_date(payload["invoice_date"]))}</td><td class="num">{_amount(payload["subtotal"])}</td></tr>')
    note = f'<div style="margin-top:8px">หมายเหตุ: {_e(payload["note"])}</div>' if payload.get("note") else ""
    table = ('<table><thead><tr><th class="center" style="width:8%">ลำดับ</th><th>รายการ</th>'
             '<th class="num" style="width:18%">จำนวนเงิน</th></tr></thead>'
             f'<tbody>{row}{_totals(payload, 3)}</tbody></table>')
    return f'<section class="doc">{head}{table}{note}{_signatures("ผู้จ่ายเงิน", "ผู้รับเงิน")}</section>'


def documents_html(title: str, sections: list[str]) -> str:
    return (f'<!doctype html><html lang="th"><head><meta charset="utf-8"><title>{_e(title)}</title>'
            f'<style>{STYLE}</style></head><body>{"".join(sections)}</body></html>')


def invoice_sections(payloads: list[dict]) -> list[str]:
    return [invoice_html(payload, copy) for payload in payloads for copy in COPIES]


def receipt_sections(payload: dict) -> list[str]:
    return [receipt_html(payload, copy) for copy in COPIES]


async def _render(documents: list[str]) -> list[bytes]:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        try:
            page = await browser.new_page()
            await page.route("**/*", lambda route: route.abort())
            results = []
            for document in documents:
                await page.set_content(document, wait_until="load")
                results.append(await page.pdf(
                    prefer_css_page_size=True, print_background=True, display_header_footer=True,
                    header_template="<span></span>",
                    footer_template='<div style="font-size:8px;width:100%;text-align:right;padding-right:10mm">'
                                    '<span class="pageNumber"></span>/<span class="totalPages"></span></div>'))
            return results
        finally:
            await browser.close()


def render_documents_pdf(documents: list[str]) -> list[bytes]:
    """One PDF per HTML document, rendered with a single browser."""
    if not documents:
        return []
    loop = asyncio.ProactorEventLoop() if sys.platform == "win32" else asyncio.new_event_loop()
    try:
        return loop.run_until_complete(asyncio.wait_for(_render(documents), timeout=60 + 15 * len(documents)))
    finally:
        loop.close()
