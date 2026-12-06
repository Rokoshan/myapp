"""Render simple tabular reports (title, summary, tables) to PDF with Chromium.

Used for issue/summary emails whose detail tables are too large for an email body.
Call render_report_pdf from a worker thread or a plain synchronous program.
"""

import asyncio
import html
import logging
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

from playwright.async_api import async_playwright

logger = logging.getLogger("app.services.report_pdf")
THAI_TZ = ZoneInfo("Asia/Bangkok")
STYLE = """
@page { size: A4 landscape; margin: 10mm; }
body { font-family: Tahoma, "Loma", "Garuda", Arial, sans-serif; font-size: 10px; color: #172b3a; margin: 0; }
h1 { font-size: 16px; margin: 0 0 4px; }
h2 { font-size: 13px; margin: 14px 0 6px; }
.muted { color: #536675; }
.summary { white-space: pre-line; margin: 8px 0; }
table { border-collapse: collapse; width: 100%; }
thead { display: table-header-group; }
tr { break-inside: avoid; }
th, td { border: 1px solid #aabac7; padding: 3px 5px; text-align: left; vertical-align: top; }
th { background: #eaf1f5; }
tbody tr:nth-child(even) { background: #f5f8fa; }
"""


def build_report_html(title: str, summary: str, sections: list) -> str:
    """sections: [(heading, headers, rows)]; every cell is escaped text."""
    generated = datetime.now(THAI_TZ).strftime("%d/%m/%Y %H:%M")
    parts = [
        '<!doctype html><html lang="th"><head><meta charset="utf-8">',
        f"<title>{html.escape(title)}</title><style>{STYLE}</style></head><body>",
        f"<h1>{html.escape(title)}</h1><div class=\"muted\">สร้างเมื่อ {generated}</div>",
        f'<div class="summary">{html.escape(summary)}</div>',
    ]
    for heading, headers, rows in sections:
        parts.append(f"<h2>{html.escape(heading)} ({len(rows)})</h2><table><thead><tr>")
        parts.append("".join(f"<th>{html.escape(h)}</th>" for h in headers))
        parts.append("</tr></thead><tbody>")
        parts.extend("<tr>" + "".join(f"<td>{html.escape(str(v))}</td>" for v in row) + "</tr>" for row in rows)
        parts.append("</tbody></table>")
    parts.append("</body></html>")
    return "".join(parts)


async def _render(document: str) -> bytes:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        try:
            page = await browser.new_page()
            await page.route("**/*", lambda route: route.abort())
            await page.set_content(document, wait_until="load")
            return await page.pdf(
                prefer_css_page_size=True, print_background=True, display_header_footer=True,
                header_template="<span></span>",
                footer_template='<div style="font-size:8px;width:100%;text-align:right;padding-right:10mm">'
                                '<span class="pageNumber"></span>/<span class="totalPages"></span></div>',
            )
        finally:
            await browser.close()


def render_report_pdf(title: str, summary: str, sections: list) -> bytes:
    loop = asyncio.ProactorEventLoop() if sys.platform == "win32" else asyncio.new_event_loop()
    try:
        return loop.run_until_complete(
            asyncio.wait_for(_render(build_report_html(title, summary, sections)), timeout=120))
    finally:
        loop.close()


def send_report_email(recipients_env: str, subject: str, summary: str, sections: list, filename: str) -> None:
    """Email the summary as the body and the tables as an attached PDF (none when there are no rows).

    If rendering fails the summary is still sent, with a note to check the log.
    """
    from app.services.sending_email import EmailSender, recipients_from_env

    sections = [section for section in sections if section[2]]
    body, attachments = summary, None
    if sections:
        try:
            attachments = [(filename, render_report_pdf(subject, summary, sections))]
            body += f"\n\nรายละเอียดอยู่ในไฟล์แนบ {filename}"
        except Exception:
            logger.exception("Report PDF rendering failed filename=%s", filename)
            body += "\n\nสร้างไฟล์ PDF รายละเอียดไม่สำเร็จ กรุณาตรวจสอบ log หรือรันคำสั่งด้านบนด้วย --dry-run"
    EmailSender(recipients_from_env(recipients_env)).send_email(subject, body, attachments=attachments)
