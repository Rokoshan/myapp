import asyncio
import sys
from pathlib import Path

from playwright.async_api import async_playwright

TEMPLATE = Path(__file__).resolve().parent.parent / "templates" / "weekly_orders.html"


async def _render(report: dict) -> bytes:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        try:
            page = await browser.new_page()
            # Block all network access; the report data is passed in directly.
            await page.route("**/*", lambda route: route.abort())
            await page.set_content(TEMPLATE.read_text(encoding="utf-8"), wait_until="load")
            await page.evaluate("data => window.renderReport(data)", report)
            await page.emulate_media(media="print")
            return await page.pdf(
                prefer_css_page_size=True, print_background=True, display_header_footer=False,
            )
        finally:
            await browser.close()


def render_weekly_orders_pdf(report: dict) -> bytes:
    """Render the weekly orders template to PDF bytes. Call from a worker thread."""
    # Uvicorn may install a selector loop on Windows, which cannot start the browser subprocess.
    loop = asyncio.ProactorEventLoop() if sys.platform == "win32" else asyncio.new_event_loop()
    try:
        return loop.run_until_complete(asyncio.wait_for(_render(report), timeout=60))
    finally:
        loop.close()
