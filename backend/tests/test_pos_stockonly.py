import unittest
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, call, patch

import pandas as pd
from playwright.async_api import TimeoutError as PlaywrightTimeoutError, async_playwright

from app.engines.pos_scraper import POSScraper, _parse_stockonly_rows


class POSStockOnlyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.clock = patch("app.engines.pos_scraper.datetime").start()
        self.addCleanup(patch.stopall)
        self.clock.now.return_value.date.return_value = date(2026, 12, 2)
        self.repository = MagicMock()
        self.repository.imported_dates.return_value = set()
        self.repository.save_day.return_value = True
        patch("app.engines.pos_scraper.StockOnlyRepository", return_value=self.repository).start()
        self.scraper = POSScraper()
        self.scraper.tran_repo = MagicMock()
        self.scraper.tran_repo.execute_custom_query.return_value = pd.DataFrame(
            {"branchkey": [2, " 3 "]}
        )
        self.scraper.login = AsyncMock()
        self.scraper.context = MagicMock()

    @staticmethod
    def make_page():
        page = AsyncMock()
        page.evaluate.return_value = [{"color": [255, 255, 255], "colspan": 1, "cells": ["header"]}]
        locators = {}

        def locator(selector):
            if selector not in locators:
                locators[selector] = AsyncMock()
                locators[selector].locator = MagicMock(return_value=AsyncMock())
            return locators[selector]

        page.locator = MagicMock(side_effect=locator)
        return page

    async def test_submits_each_branch_with_requested_month_and_year(self):
        pages = [self.make_page(), self.make_page()]
        self.scraper.context.new_page = AsyncMock(side_effect=pages)

        result = await self.scraper.import_stockonly(2026, 12, 1, 3)

        self.assertEqual(result, {"2": [], "3": []})
        for page, branch in zip(pages, ["2", "3"]):
            page.locator("select#cboShopInfo").select_option.assert_awaited_once_with(branch)
            date_box = page.locator("div#DailyDate_DateText")
            date_box.locator.assert_has_calls([
                call('select[name="DocDaily_Day"]'),
                call('select[name="DocDaily_Month"]'),
                call('select[name="DocDaily_Year"]'),
            ])
            date_box.locator.return_value.select_option.assert_has_awaits([call("1"), call("12"), call("2026")])
            page.locator("input#SubmitForm").dispatch_event.assert_awaited_once_with("click")
            self.assertEqual(page.wait_for_selector.await_args_list, [
                call("span#MyTable", state="visible", timeout=150000),
                call("span#startTable tbody", state="attached", timeout=30000),
            ])
            page.close.assert_awaited_once()
        self.assertEqual(self.repository.save_day.call_count, 2)

    async def test_report_timeout_prevents_extraction(self):
        page = self.make_page()
        page.wait_for_selector.side_effect = PlaywrightTimeoutError("MyTable did not appear")

        with self.assertRaisesRegex(PlaywrightTimeoutError, "MyTable did not appear"):
            await self.scraper._extract_stockonly_data(page)

        page.evaluate.assert_not_awaited()

    async def test_empty_report_is_logged_and_saved_without_retry(self):
        self.scraper.tran_repo.execute_custom_query.return_value = pd.DataFrame({"branchkey": [10]})
        page = self.make_page()
        page.evaluate.return_value.append({
            "color": [255, 255, 255], "colspan": 4,
            "cells": ["", "0", "NaN", "0.00", "NaN", "0.00", "0.00", "NaN", ""],
        })
        self.scraper.context.new_page = AsyncMock(return_value=page)

        with self.assertLogs("app.engines.pos_scraper", level="INFO") as captured:
            result = await self.scraper.import_stockonly(2026, 12, 1, 3)

        self.assertEqual(result, {"10": []})
        self.repository.save_day.assert_called_once_with("10", date(2026, 12, 1), [])
        self.scraper.context.new_page.assert_awaited_once()
        self.assertTrue(any(
            "ไม่มีข้อมูล" in message and "branch=10 date=2026-12-01" in message
            for message in captured.output
        ))
        self.assertFalse(any("ERROR" in message for message in captured.output))

    def test_nonzero_or_malformed_summary_is_not_marked_empty(self):
        header = {"color": [80, 112, 147], "colspan": 1, "cells": ["header"]}
        cells = ["", "0", "NaN", "0.00", "NaN", "0.00", "0.00", "NaN", ""]
        for index, value in [(0, "unexpected error"), (1, "1"), (3, "214.00"), (6, "NaN")]:
            with self.subTest(index=index):
                modified = cells.copy()
                modified[index] = value
                with self.assertRaisesRegex(ValueError, "Invalid stock-only section headers"):
                    _parse_stockonly_rows([
                        header, {"color": [255, 255, 255], "colspan": 4, "cells": modified},
                    ])

    async def test_retries_failed_branch_and_reports_exhausted_attempts(self):
        self.scraper.tran_repo.execute_custom_query.return_value = pd.DataFrame({"branchkey": [2, 3]})
        failed_pages = [self.make_page(), self.make_page()]
        successful_page = self.make_page()
        for page in failed_pages:
            page.goto.side_effect = RuntimeError("request failed")
        self.scraper.context.new_page = AsyncMock(side_effect=[*failed_pages, successful_page])

        with self.assertRaisesRegex(RuntimeError, "branch=2: request failed"):
            await self.scraper.import_stockonly(2026, 12, 1, 2)

        self.assertEqual(self.scraper.context.new_page.await_count, 3)
        for page in [*failed_pages, successful_page]:
            page.close.assert_awaited_once()
        successful_page.locator("select#cboShopInfo").select_option.assert_awaited_once_with("3")

    async def test_retries_then_succeeds(self):
        self.scraper.tran_repo.execute_custom_query.return_value = pd.DataFrame({"branchkey": [2]})
        failed_page, successful_page = self.make_page(), self.make_page()
        failed_page.goto.side_effect = RuntimeError("temporary error")
        self.scraper.context.new_page = AsyncMock(side_effect=[failed_page, successful_page])

        await self.scraper.import_stockonly(2026, 12, 1, 2)

        failed_page.close.assert_awaited_once()
        successful_page.locator("select#cboShopInfo").select_option.assert_awaited_once_with("2")
        successful_page.close.assert_awaited_once()

    async def test_results_are_returned_under_the_correct_branch(self):
        pages = [self.make_page(), self.make_page()]
        blue = [80, 112, 147]
        white = [255, 255, 255]
        gray = [235, 235, 235]
        for page, code in zip(pages, ["P002", "P003"]):
            page.evaluate.return_value = [
                {"color": white, "colspan": 1, "cells": ["header"]},
                {"color": blue, "colspan": 12, "cells": ["Cash"]},
                {"color": blue, "colspan": 12, "cells": ["Food : Rice"]},
                {"color": white, "colspan": 1, "cells": ["1", code, "Rice", "10", "2", "", "20"]},
                {"color": white, "colspan": 12, "cells": ["total"]},
                {"color": gray, "colspan": 1, "cells": ["footer"]},
                {"color": gray, "colspan": 1, "cells": ["footer"]},
            ]
        self.scraper.context.new_page = AsyncMock(side_effect=pages)

        result = await self.scraper.import_stockonly(2026, 12, 2, 1)

        self.assertEqual(result["2"][0]["product_code"], "P002")
        self.assertEqual(result["3"][0]["product_code"], "P003")
        self.scraper.tran_repo.execute_custom_query.assert_called_once()

    async def test_invalid_parameters_and_no_branches_fail_before_login(self):
        for args in [(2026, 13, 1, 1), (2026, 12, 0, 1), (2026, 12, 1, 0)]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                await self.scraper.import_stockonly(*args)
        self.scraper.tran_repo.execute_custom_query.return_value = pd.DataFrame()
        with self.assertRaisesRegex(RuntimeError, "No branches found"):
            await self.scraper.import_stockonly(2026, 12, 1, 1)
        self.scraper.login.assert_not_awaited()

    async def test_skips_existing_days_but_imports_missing_days(self):
        self.clock.now.return_value.date.return_value = date(2026, 12, 4)
        self.repository.imported_dates.side_effect = [
            {date(2026, 12, 1), date(2026, 12, 3)},
            {date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 3)},
        ]
        self.scraper.context.new_page = AsyncMock(return_value=self.make_page())

        await self.scraper.import_stockonly(2026, 12, 1, 1)

        self.repository.save_day.assert_called_once_with("2", date(2026, 12, 2), [])
        self.scraper.context.new_page.assert_awaited_once()

    async def test_complete_or_future_month_does_not_login(self):
        self.repository.imported_dates.return_value = {date(2026, 12, 1)}
        self.assertEqual(await self.scraper.import_stockonly(2026, 12, 1, 1), {})
        self.assertEqual(await self.scraper.import_stockonly(2027, 1, 1, 1), {})
        self.scraper.login.assert_not_awaited()

    async def test_previous_december_includes_last_day(self):
        self.clock.now.return_value.date.return_value = date(2027, 1, 2)
        self.scraper.tran_repo.execute_custom_query.return_value = pd.DataFrame({"branchkey": [2]})
        self.repository.imported_dates.return_value = {date(2026, 12, day) for day in range(1, 31)}
        self.scraper.context.new_page = AsyncMock(return_value=self.make_page())

        await self.scraper.import_stockonly(2026, 12, 1, 1)

        self.repository.save_day.assert_called_once_with("2", date(2026, 12, 31), [])

    async def test_save_failure_is_retried_and_not_reported_as_success(self):
        self.scraper.tran_repo.execute_custom_query.return_value = pd.DataFrame({"branchkey": [2]})
        self.scraper.context.new_page = AsyncMock(side_effect=[self.make_page(), self.make_page()])
        self.repository.save_day.side_effect = RuntimeError("database write failed")

        with self.assertRaisesRegex(RuntimeError, "branch=2: database write failed"):
            await self.scraper.import_stockonly(2026, 12, 1, 2)

        self.assertEqual(self.repository.save_day.call_count, 2)

    async def test_report_rows_are_extracted_without_headers_totals_or_footers(self):
        async with async_playwright() as playwright:
            if not Path(playwright.chromium.executable_path).exists():
                self.skipTest("Playwright Chromium is not installed")
            browser = await playwright.chromium.launch()
            try:
                page = await browser.new_page()
                await page.set_content("""
                    <style>.smallText { background-color: white; }</style>
                    <span id="MyTable"><span id="startTable"><table>
                      <tr><th>Report header</th></tr>
                      <tr><td colspan="12" bgcolor="#507093"> Cash </td></tr>
                      <tr><td colspan="12" bgcolor="#507093"> Food : Rice </td></tr>
                      <tr bgcolor="white"><td>1</td><td>P001</td><td>ข้าว</td>
                        <td>1,200.00</td><td>2</td><td>ignored</td><td>2,400.00</td></tr>
                      <tr><td>2</td><td>P002</td><td>Noodles</td>
                        <td>50</td><td>3</td><td>ignored</td><td>150</td></tr>
                      <tr bgcolor="#ffffff"><td colspan="4">Rice total</td>
                        <td>5</td><td>100%</td><td>2550</td><td>100%</td><td>0</td>
                        <td>2550</td><td>100%</td><td></td></tr>
                      <tr><td colspan="12" bgcolor="#507093">Food : Soup</td></tr>
                      <tr bgcolor="white"><td>1</td><td>P003</td><td>Soup</td>
                        <td>20</td><td>2</td><td>ignored</td><td>40</td></tr>
                      <tr bgcolor="white"><td colspan="4">Soup total</td></tr>
                      <tr bgcolor="#ebebeb"><td colspan="4" class="smallText">subtotal</td></tr>
                      <tr><td colspan="12" bgcolor="#507093">Drinks : Coffee</td></tr>
                      <tr bgcolor="white"><td>1</td><td>P004</td><td>Coffee</td>
                        <td>30</td><td>1</td><td>ignored</td><td>30</td></tr>
                      <tr bgcolor="white"><td colspan="4">Coffee total</td></tr>
                      <tr bgcolor="#ebebeb"><td>Drinks total</td></tr>
                      <tr bgcolor="#ebebeb"><td>Cash total</td></tr>
                      <tr><td colspan="12" bgcolor="#507093">Card</td></tr>
                      <tr><td colspan="12" bgcolor="#507093">Drinks : Tea</td></tr>
                      <tr><td>1</td><td>P005</td><td>Tea</td>
                        <td>20</td><td>1</td><td>ignored</td><td>20</td></tr>
                      <tr><td colspan="12">Total</td></tr>
                      <tr bgcolor="#ebebeb"><td>subtotal</td></tr>
                      <tr bgcolor="#ebebeb"><td>footer</td></tr>
                    </table></span></span>
                """)
                result = await self.scraper._extract_stockonly_data(page)
                await page.set_content("""
                    <span id="MyTable"><span id="startTable"><table><tbody>
                      <tr><td bgcolor="#507093">Product code</td></tr>
                      <tr bgcolor="white"><td colspan="4"></td><td>0</td><td>NaN</td>
                        <td>0.00</td><td>NaN</td><td>0.00</td><td>0.00</td><td>NaN</td><td></td></tr>
                    </tbody></table></span></span>
                """)
                empty_result = await self.scraper._extract_stockonly_data(page)
            finally:
                await browser.close()

        self.assertEqual(empty_result, [])
        self.assertEqual(result, [
            {"payment_type": "Cash", "productgroup": "Food", "productdept": "Rice",
             "product_code": "P001", "product_name": "ข้าว", "unit_price": "1,200.00",
             "quantity": "2", "total_price": "2,400.00"},
            {"payment_type": "Cash", "productgroup": "Food", "productdept": "Rice",
             "product_code": "P002", "product_name": "Noodles", "unit_price": "50",
             "quantity": "3", "total_price": "150"},
            {"payment_type": "Cash", "productgroup": "Food", "productdept": "Soup",
             "product_code": "P003", "product_name": "Soup", "unit_price": "20",
             "quantity": "2", "total_price": "40"},
            {"payment_type": "Cash", "productgroup": "Drinks", "productdept": "Coffee",
             "product_code": "P004", "product_name": "Coffee", "unit_price": "30",
             "quantity": "1", "total_price": "30"},
            {"payment_type": "Card", "productgroup": "Drinks", "productdept": "Tea",
             "product_code": "P005", "product_name": "Tea", "unit_price": "20",
             "quantity": "1", "total_price": "20"},
        ])

    def test_incomplete_report_is_not_silently_returned(self):
        header = {"color": [255, 255, 255], "colspan": 1, "cells": ["header"]}
        blue = {"color": [80, 112, 147], "colspan": 12, "cells": ["Cash"]}
        group = {"color": [80, 112, 147], "colspan": 12, "cells": ["Food : Rice"]}
        total = {"color": [255, 255, 255], "colspan": 12, "cells": ["total"]}
        gray = {"color": [235, 235, 235], "colspan": 1, "cells": ["footer"]}

        self.assertEqual(_parse_stockonly_rows([header]), [])
        with self.assertRaisesRegex(ValueError, "missing payment type"):
            _parse_stockonly_rows([header, group, total, gray])
        with self.assertRaisesRegex(ValueError, "has no total row"):
            _parse_stockonly_rows([header, blue, group, gray])
        with self.assertRaisesRegex(ValueError, "Invalid stock-only section labels"):
            _parse_stockonly_rows([header, blue, blue, total, gray, gray])
        with self.assertRaisesRegex(ValueError, "at least 7"):
            _parse_stockonly_rows([header, blue, group, total, total, gray, gray])
        with self.assertRaisesRegex(ValueError, "Invalid stock-only section labels"):
            _parse_stockonly_rows([header, blue, group, total, gray, blue])
        with self.assertRaisesRegex(ValueError, "Invalid stock-only section headers"):
            _parse_stockonly_rows([header, blue, group, total, gray, total])

    def test_footer_count_does_not_consume_next_section_headers(self):
        header = {"color": [255, 255, 255], "colspan": 1, "cells": ["header"]}
        payment = {"color": [80, 112, 147], "colspan": 12, "cells": ["Cash"]}
        group = {"color": [80, 112, 147], "colspan": 12, "cells": ["Food : Rice"]}
        product = {"color": [255, 255, 255], "colspan": 1,
                   "cells": ["1", "P001", "Rice", "10", "2", "", "20"]}
        total = {"color": [255, 255, 255], "colspan": 4, "cells": ["total"]}
        gray = {"color": [235, 235, 235], "colspan": 4, "cells": ["subtotal"]}

        for footer_count in (0, 1, 2):
            with self.subTest(footer_count=footer_count):
                section = [payment, group, product, total, *([gray] * footer_count)]
                records = _parse_stockonly_rows([header, *section, *section])
                self.assertEqual(len(records), 2)
                self.assertEqual([record["product_code"] for record in records], ["P001", "P001"])
