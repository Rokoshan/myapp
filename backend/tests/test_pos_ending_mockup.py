import asyncio
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import urlsplit

from playwright.async_api import async_playwright

from app.engines.pos_scraper import POSScraper


class POSEndingMockupTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_login_checks_the_existing_pos_ready_marker(self):
        for location in ("backoffice", "inventory"):
            with self.subTest(location=location):
                scraper = POSScraper(import_location=location, fast_mode=False)
                page = scraper.page = AsyncMock()
                page.locator = MagicMock(return_value=AsyncMock())
                page.frame_locator = MagicMock()
                page.frame_locator.return_value.locator.return_value = AsyncMock()
                with (
                    patch.dict("os.environ", POS_USERNAME="test-user", POS_PASSWORD="test-password"),
                    patch.object(scraper, "init_browser", new_callable=AsyncMock),
                ):
                    self.assertIs(await scraper.login(), page)
                if location == "backoffice":
                    page.goto.assert_awaited_once_with(scraper.backoffice_login_url)
                    ready = page.frame_locator('[name="Menu"]').locator("#Text_LogoutParam")
                else:
                    page.goto.assert_awaited_once_with(scraper.inventory_login_url)
                    ready = page.locator("#menu_hlLogOut")
                ready.wait_for.assert_awaited_once_with(state="visible", timeout=15000)

    async def test_parallel_branches_return_rows_skip_empty_history_and_report_failure(self):
        async with async_playwright() as playwright:
            if not Path(playwright.chromium.executable_path).exists():
                self.skipTest("Playwright Chromium is not installed")

        scraper = POSScraper(headless=True, fast_mode=False)
        new_context = scraper._new_context
        first_pair = {"zeed-terminal21", "zeed-mercury"}
        started = set()
        both_started = asyncio.Event()
        seen = {}
        contexts = []
        closed = []
        context_counts = []
        filters = {"DateFrom": "31", "MonthFrom": "12", "YearFrom": "2026",
                   "DateTo": "31", "MonthTo": "1", "YearTo": "2027"}
        selects = "".join(
            f'<tr><td><select id="ddl{name}"><option value="0">0</option>'
            f'<option>{value}</option></select></td></tr>'
            for name, value in filters.items()
        )
        check_filters = " && ".join(f"ddl{name}.value === '{value}'" for name, value in filters.items())

        async def route_pos(route):
            request = route.request
            url = urlsplit(request.url)
            host = url.hostname.split(".")[0]
            seen[host] = url.port
            if host == "zeed-silom":
                await route.abort()
                return
            if request.method == "GET":
                if host in first_pair:
                    started.add(host)
                    if started == first_pair:
                        both_started.set()
                    try:
                        await asyncio.wait_for(both_started.wait(), timeout=5)
                    except TimeoutError:
                        await route.abort()
                        return
                await route.fulfill(content_type="text/html", body="""
                    <form method="post">
                        <input name="txtUsr"><input name="txtPwd" type="password">
                        <input type="submit">
                    </form>
                """)
                return
            if request.post_data != "txtUsr=test-user&txtPwd=test-password":
                await route.abort()
                return
            history = '<tr><td>History header</td></tr>'
            if host != "zeed-one":
                history += f"""
                    <tr ondblclick="if ({check_filters}) theGrid.hidden = false">
                        <td>Latest record</td>
                    </tr>
                """
            await route.fulfill(content_type="text/html", body=f"""
                <button id="btnCountStockHistory" onclick="historyPanel.hidden = false">History</button>
                <div id="historyPanel" hidden>
                    <table class="admintable">{selects}</table>
                    <table id="historyTable">{history}</table>
                </div>
                <table id="theGrid" hidden>
                    <tr><th>Header</th></tr>
                    <tr><td></td><td>{host}</td><td>Item</td><td></td><td></td>
                        <td></td><td>3</td><td></td><td></td><td>&nbsp;</td></tr>
                </table>
            """)

        async def route_context(browser):
            context = await new_context(browser)
            contexts.append(context)
            context.on("close", lambda _: closed.append(context))
            context_counts.append(len(browser.contexts))
            await context.route("**/*", route_pos)
            return context

        with (
            patch.dict("os.environ", POS_USERNAME="test-user", POS_PASSWORD="test-password",
                       ENDING_MOCKUP_PORT="8001", ENDING_MOCKUP_R9_PORT="8002"),
            patch.object(scraper, "_new_context", side_effect=route_context),
            self.assertLogs("app.engines.pos_scraper", level="INFO") as logs,
        ):
            imported, failures = await scraper.import_ending_mockup(
                max_concurrency=2, ending_date=date(2026, 12, 31),
            )

        self.assertEqual(started, first_pair)
        self.assertEqual(max(context_counts), 2)
        self.assertCountEqual(closed, contexts)
        self.assertEqual(len(contexts), 9)
        self.assertEqual(seen["zeed-rama9"], 8002)
        self.assertEqual(seen["zeed-terminal21"], 8001)
        self.assertEqual(set(failures), {"11"})
        self.assertTrue(any("Ending mockup failed branch=11" in entry for entry in logs.output))
        self.assertTrue(any(
            "Ending mockup no history records branch=14 ending_date=2026-12-31" in entry
            for entry in logs.output
        ))
        self.assertEqual(imported.pop("14"), [])
        self.assertEqual(imported, {
            branch: [[f"zeed-{host}", "Item", "3", 0]]
            for branch, host in {
                "7": "terminal21", "6": "mercury", "3": "rama9", "5": "allseason",
                "10": "r3", "12": "sdc", "13": "icon",
            }.items()
        })
