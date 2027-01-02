import asyncio
import calendar
import html as html_lib
import os
import random
import pandas as pd
import re

from playwright.async_api import Browser, BrowserContext, Page, Playwright, async_playwright
import sys
from pathlib import Path

root_dir = Path(__file__).resolve().parent.parent.parent
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
    
from dotenv import load_dotenv
from app.repositories.transaction_repository import TransactionRepository
from app.repositories.weekly_orders_repository import EXCLUDED_REPORT_BRANCH
from app.repositories.sales_import_status_repository import SalesImportStatusRepository
from app.repositories.stockonly_repository import StockOnlyRepository
from app.services.sales_completeness import (
    FINAL as FINAL_STATUS, SUSPECT as SUSPECT_STATUS, CompletenessRules, final_low_email, next_status, plan_sales_days,
)
from app.services.sending_email import EmailSender, recipients_from_env
from app.services.import_ending_template import import_ending_template, except_count_branches
from datetime import datetime, date, tzinfo, timedelta
from zoneinfo import ZoneInfo
from time import perf_counter, sleep
from uuid import uuid4
from urllib.parse import urljoin
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

env_path = Path(__file__).resolve().parent.parent.parent / ".env"
load_dotenv(env_path)

import logging 

logger = logging.getLogger("app.engines.pos_scraper" if __name__ == "__main__" else __name__)

# material_code -> material_unit that replaces the POS unit before document_transactions are saved.
# Use for products whose unit is wrong at the source and cannot be fixed there: '<material_code>': '<unit>'.
DOCUMENT_UNIT_OVERRIDES: dict[str, str] = {
    'BVTE01008': 'ถุง'
}

def apply_document_unit_overrides(documents: list[dict], overrides: dict[str, str] | None = None) -> dict[str, int]:
    """Replace material_unit (in place) of dataTable rows whose material_code is a key of overrides.

    Rows follow TransactionRepository.DOCUMENT_LINE_FIELDS_V2. Returns code -> number of rows changed.
    """
    overrides = DOCUMENT_UNIT_OVERRIDES if overrides is None else overrides
    fields = TransactionRepository.DOCUMENT_LINE_FIELDS_V2
    code_i, unit_i = fields.index('material_code'), fields.index('material_unit')
    mapping = {str(code).strip(): unit for code, unit in overrides.items()}
    changed: dict[str, int] = {}
    if not mapping:
        return changed
    for document in documents:
        for row in (document.get('data') or {}).get('dataTable') or []:
            if not isinstance(row, list) or len(row) <= max(code_i, unit_i):
                continue
            code = str(row[code_i] or '').strip()
            unit = mapping.get(code)
            if unit is not None and row[unit_i] != unit:
                row[unit_i] = unit
                changed[code] = changed.get(code, 0) + 1
    return changed


def format_duration(delta) -> str:
    total_seconds = int(delta.total_seconds())
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def _parse_stockonly_rows(rows: list[dict]) -> list[dict]:
    if not rows:
        raise ValueError("Stock-only report table has no header")

    if len(rows) == 2:
        summary = rows[1]
        cells = summary["cells"]
        if (
            summary["color"] == [255, 255, 255]
            and summary["colspan"] == 4
            and len(cells) == 9
            and not cells[0].strip()
            and all(re.fullmatch(r"0+(?:\.0+)?", cells[i].strip()) for i in (1, 3, 5, 6))
        ):
            return []

    def is_section_header(row: dict) -> bool:
        return row["color"] == [80, 112, 147] and row["colspan"] == 12 and bool(row["cells"])

    records = []
    index = 1
    payment_type = ""
    fields = ("product_code", "product_name", "unit_price", "quantity", "total_price")
    while index < len(rows):
        if not is_section_header(rows[index]):
            raise ValueError(f"Invalid stock-only section headers at row {index + 1}")
        # A payment header is only present when starting a new payment section.
        if index + 1 < len(rows) and is_section_header(rows[index + 1]):
            payment_type = rows[index]["cells"][0].strip()
            index += 1
        if not payment_type:
            raise ValueError(f"Invalid stock-only section headers at row {index + 1}: missing payment type")
        group, separator, dept = rows[index]["cells"][0].partition(":")
        if not separator or not group.strip() or not dept.strip():
            raise ValueError(f"Invalid stock-only section labels at row {index + 1}")
        index += 1

        data_rows = []
        while index < len(rows) and rows[index]["color"] == [255, 255, 255]:
            data_rows.append(rows[index]["cells"])
            index += 1
        if not data_rows:
            raise ValueError(f"Stock-only section has no total row at row {index + 1}")
        for cells in data_rows[:-1]:
            if len(cells) <= 6:
                raise ValueError(f"Stock-only product row has {len(cells)} cells, expected at least 7")
            record = {
                "payment_type": payment_type,
                "productgroup": group.strip(),
                "productdept": dept.strip(),
            }
            record.update(zip(fields, (cells[i].strip() for i in (1, 2, 3, 4, 6))))
            records.append(record)

        while index < len(rows) and rows[index]["color"] == [235, 235, 235]:
            index += 1
    return records


class BaseScraper:
    def __init__(self, headless: bool = False):
        self.headless = headless
        self.playwright = None
        self.browser = None
        self.context = None
        self.page = None
        
    async def init_browser(self):
        self.playwright = await async_playwright().start()
        self.browser = await self._launch_browser(self.playwright)
        self.context = await self._new_context(self.browser)
        self.page = await self.context.new_page()

    async def _launch_browser(self, playwright: Playwright) -> Browser:
        launch_args = [
            '--disable-blink-features=AutomationControlled',
            '--disable-dev-shm-usage',
            '--no-sandbox',
            '--disable-features=IsolateOrigins,site-per-process',
        ]
        return await playwright.chromium.launch(
            headless=self.headless,
            args=launch_args,
        )
    async def _new_context(self, browser: Browser) -> BrowserContext:
        context = await browser.new_context(
            viewport={'width': 1440, 'height': 900},
            screen={'width': 1440, 'height': 900},
            user_agent=(
                'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                'AppleWebKit/537.36 (KHTML, like Gecko) '
                'Chrome/123.0.0.0 Safari/537.36'
            ),
            locale='th-TH',
            timezone_id='Asia/Bangkok',
            ignore_https_errors=True,
        )
        await context.add_init_script(
            """
            Object.defineProperty(navigator, 'webdriver', {
                get: () => undefined,
            });
            """
        )
        return context

    async def close(self):
        if self.page:
            await self.page.close()
        if self.context:
            await self.context.close()
        if self.browser:
            await self.browser.close()
        if self.playwright:
            await self.playwright.stop()
        self.page = None
        self.context = None
        self.browser = None
        self.playwright = None
        
class POSScraper(BaseScraper):   
    ENDING_MOCKUP_BRANCHES = {
        '7': 'http://zeed-terminal21.dynns.com',
        '6': 'http://zeed-mercury.dynns.com',
        '3': 'http://zeed-rama9.dynns.com',
        '5': 'http://zeed-allseason.dynns.com',
        '10': 'http://zeed-r3.dynns.com',
        '11': 'http://zeed-silom.dynns.com',
        '12': 'http://zeed-sdc.dynns.com',
        '13': 'http://zeed-icon.dynns.com',
        '14': 'http://zeed-one.dynns.com',
    }

    def __init__(self, headless: bool = False, import_location: str = 'backoffice', fast_mode: bool = True):
        super().__init__(headless=headless)
        # Add any POSScraper-specific initialization here if needed
        self.import_location = import_location
        self.backoffice_login_url = 'http://203.150.199.46/promisesystem7'
        self.inventory_login_url = 'http://203.150.199.46/promiseinventory7'
        self.fast_mode = fast_mode
        self._network_optimized = False
        self.tran_repo = TransactionRepository()
        
    async def _route_for_speed(self, route, request):
        if request.resource_type in {'image', 'font', 'media'}:
            await route.abort()
            return
        await route.continue_()

    async def _enable_fast_mode(self):
        if self.fast_mode and self.context and not self._network_optimized:
            await self.context.route('**/*', self._route_for_speed)
            self._network_optimized = True
    
    async def dump_debug_artifacts(self, label: str, page=None):
        target_page = page or self.page
        if not target_page or target_page.is_closed():
            return

        debug_dir = root_dir / 'logs' / 'playwright-debug'
        debug_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
        safe_label = re.sub(r'[^a-zA-Z0-9_-]+', '_', label)

        screenshot_path = debug_dir / f'{timestamp}_{safe_label}.png'
        html_path = debug_dir / f'{timestamp}_{safe_label}.html'

        try:
            await target_page.screenshot(path=str(screenshot_path), full_page=True)
            logger.info("Debug screenshot saved label=%s path=%s", safe_label, screenshot_path)
        except Exception:
            logger.warning("Debug screenshot failed label=%s", safe_label, exc_info=True)

        try:
            html_content = await target_page.content()
            html_path.write_text(html_content, encoding='utf-8')
            logger.info("Debug HTML saved label=%s path=%s", safe_label, html_path)
        except Exception:
            logger.warning("Debug HTML failed label=%s", safe_label, exc_info=True)
        
    #Use For logging into the POS system depending on the import location (backoffice or inventory)
    async def login(self, login_url: str | None = None):
        logger.info("POS login started location=%s headless=%s", self.import_location, self.headless)
        await self.init_browser()
        await self._enable_fast_mode()

        if login_url:
            await self._login_page(self.page, login_url, ending_mockup=True)
        else:
            default_url = self.backoffice_login_url if self.import_location == 'backoffice' else self.inventory_login_url
            await self._login_page(self.page, default_url)
        logger.info("POS login completed location=%s", self.import_location)
        return self.page

    async def _login_page(self, page: Page, login_url: str, *, ending_mockup: bool = False):
        username = os.getenv('POS_USERNAME')
        password = os.getenv('POS_PASSWORD')
        missing = [name for name, value in (
            ('POS_USERNAME', username),
            ('POS_PASSWORD', password),
        ) if not value]
        if missing:
            raise ValueError(f"Missing POS credentials: {', '.join(missing)}. Set them in {env_path} or as environment variables.")

        await page.goto(login_url)
        await page.wait_for_load_state('networkidle')
        
        await page.fill('input[name="txtUsr"], input[id="txtUsr"]', username)
        await page.fill('input[name="txtPwd"], input[id="txtPwd"]', password)
        await page.click('input[type="submit"]')
        
        try:
            if ending_mockup:
                ready = page.locator('button#btnCountStockHistory')
            elif self.import_location == 'backoffice':
                ready = page.frame_locator('[name="Menu"]').locator('#Text_LogoutParam')
            else:
                ready = page.locator('#menu_hlLogOut')
            await ready.wait_for(state='visible', timeout=15000)
        except PlaywrightTimeoutError as exc:
            raise RuntimeError('ไม่พบหน้าหลัง login ภายใน 15 วินาที') from exc
    
    async def import_update_sales(self, month: int = None, year: int = None, max_concurrency: int = 5,
                                  force: bool = False) -> pd.DataFrame:
        """force=True re-scrapes every day of the month, ignoring complete/final statuses."""
        run_id = uuid4().hex[:12]
        run_started = perf_counter()

        async def sales_import(
            day: int = None,
            month: int = None,
            year: int = None,
            branchkey: str = None,
            sem: asyncio.Semaphore = None
        ) -> pd.DataFrame:
            
            def _extract_sales_table(target_page):
                return target_page.evaluate(r'''() => {
                    function getDuration(openbill, closebill) {
                        if (!openbill || !closebill) return null;
                        
                        const toMinutes = (time) => {
                            const [hours, minutes] = time.split(':').map(Number);
                            return hours * 60 + minutes;
                        };
                        
                        const opened = toMinutes(openbill);
                        let closed = toMinutes(closebill);

                        // กรณีปิดบิลหลังเที่ยงคืน
                        if (closed < opened) {
                            closed += 24 * 60;
                        }

                        return closed - opened;
                    }
                    
                    const dataTable = document.querySelector('span#MyTable span#startTable table');
                    if (!dataTable) return null;
    
                    const headerRows = [...dataTable.querySelectorAll('tr[bgcolor="#ebebeb"]')];
                    return headerRows.map(headerTr => {
                        // A header with smallRedText marks a voided bill; only its ID is kept so it can be removed.
                        if (headerTr.querySelector('.smallRedText')) {
                            return {
                                voided: true,
                                bill_id: headerTr.innerText.trim().match(/เลขที่บิล\s+([^\s:]+)/)?.[1] ?? null,
                            };
                        }
                        const rows = [];
                        const billDetails = new Object();
                        const timeArray = new Array();
                        let collecting = false;
                        const paymentMethods = new Array();
                        
                        
                        let current = headerTr.nextElementSibling;
                        let billCode =  headerTr.innerText.trim().match(/เลขที่บิล\s+([^\s:]+)/)?.[1];
                        
                        let infoTr = headerTr.nextElementSibling;
                        if (!infoTr) {
                            throw new Error(`ไม่พบข้อมูลรายละเอียดของบิล ${billCode}`);
                        }
                        let dateTdText = [...infoTr.querySelectorAll('td')]
                            .find(td => td.innerText.includes('วันที่ทำรายการ'))
                            ?.innerText.trim();
                        if (!dateTdText) {
                            throw new Error(`ไม่พบวันที่ทำรายการของบิล ${billCode}`);
                        }
                            
                        billDetails.bill_id = billCode;
                        billDetails.closebill = dateTdText.match(/\d{2}:\d{2}/)?.[0] ?? '';
                        billDetails.table_no = dateTdText.match(/Table:\s+(\d+)/)?.[1] ?? '';
                        billDetails.billtype = dateTdText.match(/\[([^\]]+)\]/)?.[1] ?? '';
                        billDetails.customers = Number(dateTdText.match(/ลูกค้า\s+(\d+)/)?.[1] ?? '0');
                        billDetails.discount = [];
                        billDetails.payment = [];
                        
                        while (current && !current.matches('tr[bgcolor="#ebebeb"]')) {
                            const cells = [...current.querySelectorAll(':scope > td')];
                            const detailTds = cells.filter(td => td.matches('[colspan="5"]'));
                            const rowTds = current.querySelectorAll(':scope > td');
                            const isDiscount = cells.length === 7 &&
                                cells.filter(td => td.innerText.trim() !== '').length === 5;
                            const hasLabel = (label) => [...rowTds].some(td => td.innerText.trim() === label);
                            
                            if (hasLabel('จำนวนที่คิดภาษี')) {
                                collecting = false;
                            } else if (hasLabel('ราคาสุทธิ')) {
                                collecting = true;
                            } else if (collecting) {
                                const paymentCells = cells.filter(td => td.innerText.trim() !== '');
                                if (paymentCells.length) {
                                    const label = paymentCells[0].innerText.trim();
                                    const amountText = paymentCells[1]?.innerText.trim().replace(/,/g, '');
                                    const amount = Number(amountText);
                                    if (!amountText || !Number.isFinite(amount)) {
                                        throw new Error(`ยอดชำระเงินไม่ถูกต้องในบิล ${billCode}`);
                                    }
                                    let paymentType = label;
                                    let paymentSubtype = null;
                                    if (/^(?:Credit\s+Card|บัตรเครดิต)(?=\s|:|\(|$)/i.test(label)) {
                                        paymentType = 'Credit';
                                        paymentSubtype = label.match(/\(\s*([^;()]+)\s*;/)?.[1].trim() || 'NA';
                                    } else if (/^(?:Cash|เงินสด)$/i.test(label)) {
                                        paymentType = 'Cash';
                                        paymentSubtype = 'Cash';
                                    } else if (/^Lineman-Epayment$/i.test(label)) {
                                        paymentType = 'lineman';
                                        paymentSubtype = 'epayment';
                                    }
                                    paymentMethods.push({
                                        payment_type: paymentType,
                                        payment_subtype: paymentSubtype,
                                        amount,
                                    });
                                }
                                current = current.nextElementSibling;
                                continue;
                            }

                            for (const td of detailTds) {
                                const key = td.innerText.trim();
                                const valueTd = td.nextElementSibling;

                                if (!valueTd || !valueTd.matches('td')) {
                                    throw new Error(`ไม่พบช่องข้อมูลของ ${key}`);
                                }

                                const text = valueTd.innerText.trim().replace(/,/g, '');
                                const value = Number(text);

                                if (text === '' || !Number.isFinite(value)) {
                                    throw new Error(`ข้อมูลของ ${key} ไม่ใช่ตัวเลข: ${text}`);
                                }

                                if (isDiscount && td === detailTds[0]) {
                                    billDetails.discount.push({discount_name: key, value});
                                } else {
                                    if (key === 'ราคาสุทธิ') {
                                        billDetails.net_sales = value;
                                    } else if (key === 'Service Charge') {
                                        billDetails.service_charge = value;
                                    } else if (key === 'ยอดก่อนภาษี') {
                                        billDetails.sales_no_vat = value;
                                    } else if (key === 'ภาษีขาย 7.00 %') {
                                        billDetails.tax = value;
                                    }
                                }
                            }

                            // smallRedText marks an item voided in POS; it is not a sale.
                            if (!current.querySelector('td[colspan]') && !current.querySelector('td.smallRedText')) {
                                const cells = [...current.querySelectorAll('td')]
                                    .map(td => td.innerText.trim());

                                const removeIndex = [0, 6, 7, 8, 9];
                                removeIndex.reverse().forEach(i => cells.splice(i, 1));

                                if (cells.length !== 6) {
                                    throw new Error(`จำนวนช่องสินค้าไม่ถูกต้องในบิล ${billCode}: ${cells.length}`);
                                }

                                rows.push(cells.map((value, index) => {
                                    if (index === 1) {
                                        return value.replace(/^\d+\s*[xX]\s*/, '').trim();
                                    }
                                    if (index < 2 || index > 4) {
                                        return value;
                                    }
                                    const num = Number(value.replace(/,/g, ''));
                                    if (value === '' || !Number.isFinite(num)) {
                                        throw new Error(`ข้อมูลไม่ใช่ตัวเลข: ${value}`);
                                    }
                                    return num;
                                }));
                                
                                timeArray.push(cells[cells.length - 1]);
                            }
                            
                            if (
                                rowTds.length === 8 &&
                                rowTds[0].getAttribute('colspan') === '4'
                            ) {
                                // element ที่ 3 มี index เป็น 2
                                const text = rowTds[2].innerText.trim().replace(/,/g, '');
                                const totalSales = Number(text);

                                if (text === '' || !Number.isFinite(totalSales)) {
                                    throw new Error(`ยอดขายไม่ถูกต้อง: ${text}`);
                                }

                                billDetails.total_sales = totalSales;
                            }
                            
                            current = current.nextElementSibling;
                        }

                        billDetails.payment = paymentMethods;
                        billDetails.openbill = timeArray.length
                            ? timeArray.reduce((min, time) => time < min ? time : min)
                            : null;
                            
                        billDetails.duration_minutes = getDuration(billDetails.openbill, billDetails.closebill);

                        return {
                            billDetails: billDetails,
                            product: rows,
                        };
                    });
                }''')
            
            sales_report_url = 'http://203.150.199.46/promisesystem7/Reports/report_sale_new_hq.aspx?ID=642&Order=10&GroupID=8'

            async with sem:
                report_date = date(year, month, day)
                context = f"run_id={run_id} branch={branchkey} date={report_date.isoformat()}"
                day_started = perf_counter()
                logger.info("Sales day started %s", context)
                page = await self.context.new_page()
                try:
                    await page.goto(sales_report_url, wait_until='domcontentloaded', timeout=60000)
                    # เพิ่มการรอให้ element ที่ต้องการปรากฏบนหน้าเว็บ
                    
                    try:
                        await page.wait_for_selector('tr#ShowShop', timeout=15000)
                    except PlaywrightTimeoutError:
                        raise RuntimeError('ไม่พบตารางรายงานยอดขายภายใน 15 วินาที')

                    branch_dropdown = page.locator('select#cboShopInfo')
                    date_input = page.locator('div#DailyDate_DateText')
                    expand_data_checkbox = page.locator('input#chkExpandReceipt, input[name="chkExpandReceipt"]')
                    submit_button = page.locator('input#SubmitForm, input[name="SubmitForm"]')
                    
                    await branch_dropdown.select_option(branchkey, timeout=15000)
                    await date_input.locator('select[name="DocDaily_Day"]').select_option(str(day), timeout=15000)
                    await date_input.locator('select[name="DocDaily_Month"]').select_option(str(month), timeout=15000)
                    await date_input.locator('select[name="DocDaily_Year"]').select_option(str(year), timeout=15000)
                    await expand_data_checkbox.check(timeout=15000)
                    await submit_button.click(timeout=15000)
                        
                    try:
                        await page.wait_for_selector(
                            'span#MyTable span#startTable table',
                            timeout=30000,
                        )
                    except PlaywrightTimeoutError as exc:
                        logger.error("Sales report table timed out %s", context)
                        raise RuntimeError(
                            f'ไม่พบตารางรายละเอียดสินค้า: branch={branchkey}, '
                            f'date={day}/{month}/{year}'
                        ) from exc
                        
                    extraction_started = perf_counter()
                    payload = await _extract_sales_table(page)

                    if payload is None:
                        raise RuntimeError('ไม่พบตารางรายละเอียดสินค้า')
                    voided_ids = sorted({item['bill_id'] for item in payload if item.get('voided') and item['bill_id']})
                    payload = [item for item in payload if not item.get('voided')]
                    logger.info(
                        "Sales extracted %s bills=%d voided_bills=%d products=%d discounts=%d payments=%d "
                        "elapsed_seconds=%.3f",
                        context, len(payload), len(voided_ids), sum(len(item['product']) for item in payload),
                        sum(len(item['billDetails'].get('discount', [])) for item in payload),
                        sum(len(item['billDetails'].get('payment', [])) for item in payload),
                        perf_counter() - extraction_started,
                    )
                    if not payload:
                        logger.info("Sales day has no bills %s", context)
                    
                    #insert data to database
                    for record in payload:
                        record['billDetails']['branch_key'] = branchkey
                        record['billDetails']['bill_date'] = report_date
                    await asyncio.to_thread(self.tran_repo.run_daily_sales_import, payload, run_id=run_id)
                    if voided_ids:
                        await asyncio.to_thread(
                            self.tran_repo.delete_voided_bills, branchkey, report_date, voided_ids, run_id=run_id,
                        )

                    # async with input_lock:
                    #     await asyncio.to_thread(input, "Press Enter after the sales report page has loaded...")
                    logger.info("Sales day completed %s bills=%d elapsed_seconds=%.3f", context, len(payload), perf_counter() - day_started)
                finally:
                    await page.close()
            
            return pd.DataFrame()
        
        current_dt = datetime.now(ZoneInfo("Asia/Bangkok")).date() - pd.Timedelta(days=1)  #ใช้วันก่อนหน้าเพื่อให้แน่ใจว่าเดือนและปีถูกต้อง
        overall_start_time = datetime.now()
        month = month if month is not None else current_dt.month
        year = year if year is not None else current_dt.year
        requested_month = (year, month)
        current_month = (current_dt.year, current_dt.month)
        if requested_month < current_month:
            current_day = calendar.monthrange(year, month)[1]
        elif requested_month == current_month:
            current_day = current_dt.day
        else:
            current_day = 0
        logger.info("Sales import started run_id=%s month=%02d year=%d concurrency=%d force=%s",
                    run_id, month, year, max_concurrency, force)
        
        branches = self.tran_repo.execute_custom_query(
            query='SELECT * from shopinfo WHERE branchkey <> "1"', to_df=True).to_dict(orient='records')
        rules = CompletenessRules.from_env()
        status_repo = SalesImportStatusRepository()
        today = datetime.now(ZoneInfo("Asia/Bangkok")).date()
        month_dates = [date(year, month, day) for day in range(1, current_day + 1)]
        # Suspect days of the previous month are still retried at the start of a new month.
        carried = await asyncio.to_thread(
            status_repo.suspect_days, date(year, month, 1), date(year, month, 1) - timedelta(days=31),
        ) if requested_month == current_month else {}
        logger.info("Sales import loaded branches run_id=%s branches=%d carried_suspects=%d rules=%s",
                    run_id, len(branches), sum(map(len, carried.values())), rules)

        logged_in = False
        failed_days = 0
        finalized: list[dict] = []
        for branch_dict in branches:
            branch_key = str(branch_dict['branchkey'])
            dates = sorted({*month_dates, *carried.get(branch_key, [])})
            opening = pd.to_datetime(branch_dict.get('opening_date'), errors='coerce')
            if not pd.isna(opening):
                dates = [day for day in dates if day >= opening.date()]
            if not dates:
                continue
            history_start = dates[0] - timedelta(days=rules.history_days)
            statuses = await asyncio.to_thread(status_repo.statuses, branch_key, dates[0], dates[-1])
            counts = await asyncio.to_thread(status_repo.bill_counts, branch_key, history_start, dates[-1])
            to_scrape, checked = plan_sales_days(
                branch_key, dates, statuses, counts, today, datetime.now(ZoneInfo("Asia/Bangkok")).replace(tzinfo=None),
                rules, force=force,
            )
            await asyncio.to_thread(status_repo.save, checked)

            if not to_scrape:
                logger.info("Sales branch skipped run_id=%s branch=%s reason=complete_or_final", run_id, branch_key)
                continue
            if not logged_in:
                self.page = await self.login()
                logged_in = True
            logger.info(
                "Sales branch planned run_id=%s branch=%s dates=%s suspect_retries=%s",
                run_id, branch_key, [day.isoformat() for day in to_scrape],
                [day.isoformat() for day in to_scrape if day in statuses or counts.get(day)],
            )

            sem = asyncio.Semaphore(max_concurrency)
            async def _run_sales_for_day(sale_date: date, branch_key: str = branch_key):
                # Each attempt owns a new report page; sales_import closes it on exit.
                for attempt in range(1, 7):
                    try:
                        result = await sales_import(
                            day=sale_date.day, month=sale_date.month, year=sale_date.year, branchkey=branch_key, sem=sem,
                        )
                        return sale_date, result, None
                    except Exception as exc:
                        if attempt == 6:
                            logger.exception(
                                "Sales day skipped after retries run_id=%s branch=%s date=%s attempts=%d",
                                run_id, branch_key, sale_date, attempt,
                                extra={'failed_sales_day': True},
                            )
                            return sale_date, None, exc
                        logger.warning(
                            "Sales day retry scheduled run_id=%s branch=%s date=%s attempt=%d max_attempts=6 error_type=%s",
                            run_id, branch_key, sale_date, attempt, type(exc).__name__,
                            exc_info=True,
                        )
                        await asyncio.sleep(2)

            results = await asyncio.gather(*(_run_sales_for_day(day) for day in to_scrape), return_exceptions=False)
            scraped = [day for day, _, error in results if error is None]
            if scraped:
                counts = await asyncio.to_thread(status_repo.bill_counts, branch_key, history_start, dates[-1])
                now = datetime.now(ZoneInfo("Asia/Bangkok")).replace(tzinfo=None)
                rows = [next_status(branch_key, day, counts, statuses.get(day), today, now, rules) for day in scraped]
                await asyncio.to_thread(status_repo.save, rows)
                for row in rows:
                    if row['status'] not in (SUSPECT_STATUS, FINAL_STATUS):
                        continue
                    logger.warning(
                        "Sales day %s run_id=%s branch=%s date=%s bills=%d expected=%s attempts=%d",
                        "final low" if row['status'] == FINAL_STATUS
                        else "suspect, bill count still changing past retry window" if row['overdue'] else "suspect",
                        run_id, branch_key, row['sale_date'], row['bill_count'], row['expected_count'], row['attempts'],
                    )
                    if row['status'] == FINAL_STATUS:
                        finalized.append(row)
            logger.info(
                "Sales branch finished run_id=%s branch=%s successful_days=%d failed_days=%d",
                run_id, branch_key, len(scraped), len(results) - len(scraped),
            )
            failed_days += len(results) - len(scraped)
        if finalized:
            names = {str(b['branchkey']): b.get('short_pos_branch') or b.get('branch') or str(b['branchkey'])
                     for b in branches}
            subject, body = final_low_email(finalized, names, rules)
            try:
                await asyncio.to_thread(
                    EmailSender(recipients_from_env("SYSTEM_ERROR_REPORT_TO")).send_email, subject, body,
                )
            except Exception:
                logger.exception("Sales final-low email delivery failed run_id=%s days=%d", run_id, len(finalized))
        if failed_days:
            logger.warning(
                "Sales import completed with skipped days run_id=%s failed_days=%d elapsed_seconds=%.3f",
                run_id, failed_days, perf_counter() - run_started,
            )
        else:
            logger.info("Sales import completed run_id=%s failed_days=0 elapsed_seconds=%.3f", run_id, perf_counter() - run_started)

    async def import_product_info(self) -> dict:
        current_dt = datetime.now(ZoneInfo("Asia/Bangkok")).date()
        product_info_url = (
            'http://203.150.199.46/promisesystem7/Inventory/'
            'Export_ProductData.aspx?ID=160&Order=35&GroupID=3'
        )
        logger.info(
            'Import product info from Synature date: %s',
            current_dt.isoformat(),
        )

        self.page = await self.login()
        page = await self.context.new_page()
        started = perf_counter()
        try:
            response = await page.goto(
                product_info_url,
                wait_until='domcontentloaded',
                timeout=60000,
            )
            if response is None or not response.ok:
                status = response.status if response is not None else 'no response'
                raise RuntimeError(
                    f'Failed to load product info page, status: {status}'
                )

            try:
                await page.wait_for_selector(
                    'input#cmdSubmitViewProduct',
                    timeout=15000,
                )
            except PlaywrightTimeoutError as exc:
                raise RuntimeError(
                    'ไม่พบปุ่มแสดงข้อมูลสินค้า ภายใน 15 วินาที'
                ) from exc

            async with page.expect_navigation(
                wait_until='domcontentloaded',
                timeout=60000,
            ):
                await page.locator('input#cmdSubmitViewProduct').click(
                    timeout=60000,
                )
            await page.wait_for_function(
                """() => Array.from(document.querySelectorAll('table')).some(
                    table => {
                        const rows = Array.from(table.querySelectorAll('tr'));
                        const headerCells = rows[0]?.cells;
                        return headerCells &&
                            Array.from(headerCells).some(
                                cell => cell.textContent.trim() === 'Shop Name'
                            ) &&
                            rows.slice(1).some(row => row.cells.length === 15);
                    }
                )""",
                timeout=60000,
            )

            extracted = await page.evaluate(
                """() => {
                    const shopSelect = document.querySelector('#cboShopData');
                    const table = Array.from(document.querySelectorAll('table'))
                        .find(table => {
                            const cells = table.querySelector('tr')?.cells;
                            return cells && Array.from(cells).some(
                                cell => cell.textContent.trim() === 'Shop Name'
                            );
                        });
                    if (!table) {
                        throw new Error('Product result table not found');
                    }

                    const tableRows = Array.from(table.querySelectorAll('tr'));
                    const headers = Array.from(tableRows[0].cells)
                        .map(cell => cell.textContent.trim());
                    const rows = tableRows.slice(1)
                        .filter(row => row.cells.length === headers.length)
                        .map(row => Array.from(row.cells).map(
                            cell => cell.textContent.trim()
                        ));
                    return {
                        productInfoKey: shopSelect?.selectedOptions[0]
                            ?.textContent.trim() || '',
                        headers,
                        rows,
                    };
                }"""
            )
            headers = extracted.get('headers', [])
            rows = extracted.get('rows', [])
            if not headers:
                raise RuntimeError('Product result table has no headers')
            if len(set(headers)) != len(headers):
                raise RuntimeError('Product result table has duplicate headers')
            expected_columns = {
                '#', 'Shop Name', 'Group Code', 'Group Name',
                'Dept Code', 'Dept Name', 'Product Code', 'Product Name',
                'Eat In', 'Price-Eat In', 'Take Away', 'Price-Take Away',
                'Type', 'VAT', 'SC',
            }
            if set(headers) != expected_columns:
                raise RuntimeError(
                    'Product result table has unexpected columns: '
                    f'{headers}'
                )

            def parse_decimal(value: str):
                if not value or value in {'-', 'N/A'}:
                    return None
                normalized = value.replace(',', '')
                try:
                    return float(normalized)
                except ValueError as exc:
                    raise RuntimeError(
                        f'Invalid product price: {value}'
                    ) from exc

            def parse_flag(value: str):
                normalized = value.strip().upper()
                if normalized == 'Y':
                    return True
                if normalized == 'N':
                    return False
                if not normalized or normalized == '-':
                    return None
                raise RuntimeError(f'Invalid product flag: {value}')

            details = []
            for values in rows:
                if len(values) != len(headers):
                    raise RuntimeError(
                        f'Invalid product row length: expected {len(headers)}, '
                        f'got {len(values)}'
                    )
                source = dict(zip(headers, values))
                try:
                    row_number = int(source['#'].rstrip('.'))
                except ValueError as exc:
                    raise RuntimeError(
                        f'Invalid product row number: {source["#"]}'
                    ) from exc
                details.append({
                    'row_number': row_number,
                    'shop_name': source['Shop Name'],
                    'group_code': source['Group Code'],
                    'group_name': source['Group Name'],
                    'department_code': source['Dept Code'],
                    'department_name': source['Dept Name'],
                    'product_code': source['Product Code'],
                    'product_name': source['Product Name'],
                    'eat_in': parse_flag(source['Eat In']),
                    'price_eat_in': parse_decimal(source['Price-Eat In']),
                    'take_away': parse_flag(source['Take Away']),
                    'price_take_away': parse_decimal(source['Price-Take Away']),
                    'product_type': source['Type'],
                    'vat': source['VAT'] or None,
                    'service_charge': source['SC'] or None,
                })

            product_info_key = extracted.get('productInfoKey', '').strip()
            if not product_info_key:
                raise RuntimeError('Product info key was not found')

            snapshot = {
                'product_info_key': product_info_key,
                'year': current_dt.year,
                'month': current_dt.month,
                'details': details,
            }
            logger.info(
                'Product info import completed products=%d elapsed_seconds=%.3f',
                len(details),
                perf_counter() - started,
            )
            return snapshot
        except Exception:
            logger.exception(
                'Product info import failed elapsed_seconds=%.3f',
                perf_counter() - started,
            )
            await self.dump_debug_artifacts('product_info_failed', page)
            raise
        finally:
            await page.close()
            
    async def import_documents_transactions(self, month: int = None, year: int = None, max_concurrency: int = 5) -> None:
        """Fetch every document group before atomically replacing the selected month."""
        run_id = uuid4().hex[:12]
        run_started = perf_counter()
        
        async def transaction_import(doc_number: str, sem: asyncio.Semaphore):
            def _extract_transaction_table(target_page):
                return target_page.evaluate(r'''() => {
                    const docNumber = document.querySelector(
                        'select[name="DocumentTypeGroupID"]'
                    ).value;

                    const dataTable = document.querySelector(
                        'span#MyTable span#startTable table'
                    );

                    if (!dataTable) return null;

                    let header = Array.from(
                        dataTable.querySelectorAll('tr:first-child td')
                    ).map(td => td.innerText.trim());

                    let dataRows = Array.from(dataTable.querySelectorAll('tr'))
                        .slice(1)
                        .map(tr =>
                            Array.from(tr.querySelectorAll('td'))
                                .map(td => td.innerText.trim())
                        )
                        .filter(row => row.length > 7);

                    // Group 2 rows repeat To Inv. in an extra cell that has no header.
                    if (docNumber === '2') {
                        dataRows = dataRows.map(row =>
                            row.length === header.length + 1 && row[14] === row[13]
                                ? row.filter((_, index) => index !== 14)
                                : row
                        );
                    }

                    if (docNumber === '3') {
                        header = header.filter((_, index) => index !== 14);
                        dataRows = dataRows
                            .map(row => {
                                const newRow = row.filter((_, index) => index !== 14);
                                if (newRow.length === header.length - 1) {
                                    newRow.push(null);
                                }
                                return newRow;
                            });
                    }
                    
                    dataRows = dataRows.map(row =>
                        row.map(cell =>
                            cell === '-- Central Kitchen --'
                                ? cell.replace(/--/g, '').trim()
                                : cell
                        )
                    );

                    return {
                        header,
                        dataRows
                    };
                }
            ''')
            
            transactions_url = 'http://203.150.199.46/promisesystem7/Reports/report_docbytypegroup.aspx?ID=178&Order=10&GroupID=17'
            
            async with sem:
                context = f"run_id={run_id} doc_number={doc_number} month={month} year={year}"
                day_started = perf_counter()
                logger.info("Document transactions started %s", context)
                page = await self.context.new_page()
                report_requests = {}

                def record_request(request):
                    if request.resource_type in {'document', 'xhr', 'fetch'}:
                        report_requests[request] = [request.method, request.resource_type, 'pending']

                def record_response(response):
                    if response.request in report_requests:
                        report_requests[response.request][2] = response.status

                def record_request_failure(request):
                    if request in report_requests:
                        report_requests[request][2] = f"failed: {request.failure}"
                        logger.error("Document transactions request failed %s error=%s", context, request.failure)

                async def record_dialog(dialog):
                    logger.error("Document transactions dialog %s type=%s message=%s", context, dialog.type, dialog.message)
                    await dialog.dismiss()

                page.on(
                    'pageerror',
                    lambda error: logger.error("Document transactions page error %s error=%s", context, error),
                )
                page.on('dialog', record_dialog)
                page.on('request', record_request)
                page.on('response', record_response)
                page.on('requestfailed', record_request_failure)
                try:
                    await page.goto(transactions_url, wait_until='domcontentloaded', timeout=60000)
                    # เพิ่มการรอให้ element ที่ต้องการปรากฏบนหน้าเว็บ
                    
                    try:
                        await page.wait_for_selector('tr#ShowDocGroup', timeout=15000)
                    except PlaywrightTimeoutError:
                        raise RuntimeError('ไม่พบตารางข้อมูลเอกสารภายใน 15 วินาที')
                    
                    show_doc_group = page.locator('tr#ShowDocGroup')
                    
                    # branch_dropdown = show_doc_group.locator('span#ShopText')
                    document_dropdown = show_doc_group.locator('span#DocGroupText')
                    date_input = show_doc_group.locator('div#MonthYearDate_DateText')
                    month_checkbox = show_doc_group.locator('input#optViewByMonth')
                    expand_data_checkbox = show_doc_group.locator('input#chkDisplayDocDetail, input[name="chkDisplayDocDetail"]')
                    submit_button = show_doc_group.locator('input#SubmitForm, input[name="SubmitForm"]')
                    
                    # await branch_dropdown.locator('select[name="ShopID"]').select_option(branchkey, timeout=15000)
                    await document_dropdown.locator('select[name="DocumentTypeGroupID"]').select_option(doc_number, timeout=15000)
                    await date_input.locator('select[name="MonthYearDate_Month"]').select_option(str(month), timeout=15000)
                    await date_input.locator('select[name="MonthYearDate_Year"]').select_option(str(year), timeout=15000)
                    await month_checkbox.check(timeout=15000)
                    await expand_data_checkbox.check(timeout=15000)
                    logger.info("Document transactions submitting %s", context)
                    async with page.expect_navigation(wait_until='domcontentloaded', timeout=60000):
                        await submit_button.dispatch_event('click', timeout=60000)
                    logger.info("Document transactions submitted; waiting for report table %s", context)
                    
                    try:
                        await page.wait_for_selector(
                            'span#MyTable span#startTable table',
                            timeout=30000,
                        )
                    except PlaywrightTimeoutError as exc:
                        logger.error(
                            "Document transactions report table timed out %s url=%s requests=%s",
                            context, page.url, list(report_requests.values()),
                        )
                        await self.dump_debug_artifacts('document_transactions_timeout', page)
                        raise RuntimeError(
                            f'ไม่พบตารางรายละเอียดสินค้า: doc_number={doc_number}, '
                            f'date={month}/{year}'
                        ) from exc

                    extraction_started = perf_counter()
                    payload = await _extract_transaction_table(page)
                    
                    #transform header
                    if payload and 'header' in payload:
                        swither = {
                            'Document No.': 'document_no',
                            'InvoiceRef': 'invoice_ref',
                            'Group': 'document_group',
                            'Unit': 'material_unit',
                            'Cost': 'material_cost',
                            'Inventory': 'branch',
                            'From Inv.': 'from_branch',
                            'To Inv.': 'branch'
                        }
                        new_header = []
                        for col in payload['header']:
                            col = re.sub(r'\s+', ' ', col).strip()
                            if col in swither:
                                if doc_number == '3' and col == 'Inventory':
                                    new_header.append('from_branch')
                                else:
                                    new_header.append(swither[col])
                            else:
                                new_header.append(
                                    col.lower().replace(' ', '_')
                                )
                        payload['header'] = new_header
                    
                    if payload is None:
                        raise RuntimeError('ไม่พบตารางรายละเอียดสินค้า')
                    logger.info(
                        "Document transactions extracted %s rows=%d elapsed_seconds=%.3f",
                        context, len(payload['dataRows']),
                        perf_counter() - extraction_started,
                    )
                    
                    if not payload['dataRows']:
                        logger.info("Document transactions report is empty %s", context)
                    
                    logger.info("Document transactions group completed %s rows=%d elapsed_seconds=%.3f", context, len(payload['dataRows']), perf_counter() - day_started)
                finally:
                    await page.close()
            
            return payload
        
        current_dt = datetime.now(ZoneInfo("Asia/Bangkok")).date()
        month = current_dt.month if month is None else month
        year = current_dt.year if year is None else year
        if type(month) is not int or not 1 <= month <= 12:
            logger.error("Invalid document transactions month run_id=%s month=%s", run_id, month)
            raise ValueError("month must be an integer between 1 and 12")
        if type(year) is not int or not 1 <= year <= 9999:
            logger.error("Invalid document transactions year run_id=%s year=%s", run_id, year)
            raise ValueError("year must be a Gregorian year between 1 and 9999")
        if type(max_concurrency) is not int or max_concurrency < 1:
            logger.error("Invalid document transactions concurrency run_id=%s concurrency=%s", run_id, max_concurrency)
            raise ValueError("max_concurrency must be a positive integer")
        
        logger.info("Importing document transactions started run_id=%s month=%02d year=%d concurrency=%d", run_id, month, year, max_concurrency)

        self.page = await self.login()
        
        sem = asyncio.Semaphore(max_concurrency)
        
        async def _run_for_doc(doc_number: int):
            for attempt in range(1, 7):
                try:
                    result = await transaction_import(doc_number=str(doc_number), sem=sem)
                    return doc_number, result, None
                except Exception as exc:
                    if attempt == 6:
                        logger.exception(
                            "Document transactions group failed after retries run_id=%s doc_number=%s attempts=%d",
                            run_id, doc_number, attempt,
                        )
                        
                        return doc_number, None, exc
                    
                    logger.warning(
                        "transaction doc retry scheduled run_id=%s doc_number=%s attempt=%d max_attempts=6 error_type=%s",
                        run_id, doc_number, attempt, type(exc).__name__,
                        exc_info=True,
                    )
                    await asyncio.sleep(2)

        tasks = [_run_for_doc(doc_number) for doc_number in [0, 1, 8, 2, 3, 22]]
        results = await asyncio.gather(*tasks, return_exceptions=False)
        failures = [(number, error) for number, _, error in results if error is not None]
        if failures:
            logger.error(
                "Document transactions import aborted; database unchanged run_id=%s failed_groups=%s",
                run_id, [number for number, _ in failures],
            )
            raise RuntimeError("Document transactions reports failed; database unchanged") from failures[0][1]
        try:
            await asyncio.to_thread(
                self.tran_repo.run_document_transactions_import,
                [payload for _, payload, _ in results], month=month, year=year, run_id=run_id,
            )
        except Exception:
            logger.exception("Document transactions import failed run_id=%s", run_id)
            raise
        logger.info(
            "Document transactions import completed run_id=%s month=%02d year=%d groups=%d rows=%d elapsed_seconds=%.3f",
            run_id, month, year, len(results),
            sum(len(payload['dataRows']) for _, payload, _ in results),
            perf_counter() - run_started,
        )
        
    DOCUMENT_GROUPS_V2 = ('0', '1', '8', '2', '3', '22')

    async def import_documents_transactions_V2(
        self, month: int = None, year: int = None, max_concurrency: int = 10,
        max_attempts: int = 3, progress_every: int = 100,
    ) -> None:
        """Open every document of every group, then atomically replace the selected month.

        Any document that still fails after max_attempts (plus a sequential deferred pass per group)
        aborts the run; the database is unchanged. Detail pages are fetched over HTTP with the login
        cookies (max_concurrency at once) and parsed in a single offline page.
        """
        
        run_id = uuid4().hex[:12]
        run_started = perf_counter()
        transactions_url = 'http://203.150.199.46/promisesystem7/Reports/report_docbytypegroup.aspx?ID=178&Order=10&GroupID=17'

        async def extract_table_data(target_page):
            await target_page.wait_for_selector('table#myTable', state='attached', timeout=30000)
            return await target_page.evaluate('''() => {
                const detail_table = document.querySelector('table#tblHeader');
                const data_table = document.querySelector('table#myTable');

                if (!data_table || !detail_table) return null;

                const text = (selector) => detail_table.querySelector(selector)?.innerText.trim() || '';
                const clean = (value) => value.replaceAll('--', '').trim();

                const data_object = {
                    'document_no': text('span#DocNoText'),
                    'document_type': text('span#DocTypeText'),
                    'document_date': text('span#DocDateText'),
                    'branch': clean(text('span#ToInventoryText') || text('span#InventoryText')),
                    'from_branch': clean(
                        text('span#FromInventoryText')
                        || (detail_table.querySelector('span#ToInventoryText') ? text('span#InventoryText') : '')
                    ),
                    'document_ref': text('span#DocRefText'),
                    'invoice_ref': text('span#spInvoiceRef'),
                    'remark': text('span#RemarkText'),
                    'dataTable': []
                };

                const tbody = data_table.querySelector('tbody');
                if (!tbody) return data_object;

                // Item rows start with their line number; the header and footer rows do not.
                data_object.dataTable = [...tbody.children]
                    .map(row => Array.from(row.querySelectorAll('td, th')).map(cell => cell.innerText.trim()))
                    .filter(cells => cells.length >= 8 && /^\\d+$/.test(cells[0]))
                    .map(cells => cells.slice(1, 8));

                return data_object;
            }''')

        async def extract_popup_targets(page):
            return await page.evaluate('''() => {
                const anchors = [...document.querySelectorAll('span#MyTable a')];

                const decodeCandidate = (value) => {
                    if (!value) return '';
                    return value
                        .replace(/&amp;/g, '&')
                        .replace(/\\u0026/g, '&')
                        .trim();
                };

                const resolveTarget = (rawHref, rawOnclick) => {
                    const href = decodeCandidate(rawHref);
                    const onclick = decodeCandidate(rawOnclick);

                    if (href && !href.toLowerCase().startsWith('javascript:') && href !== '#') {
                        try {
                            return new URL(href, location.href).href;
                        } catch {
                            return '';
                        }
                    }

                    const jsExpr = href.toLowerCase().startsWith('javascript:')
                        ? href.slice('javascript:'.length)
                        : onclick;

                    if (!jsExpr) return '';

                    const urlInQuotes = jsExpr.match(/["']((?:https?:\\/\\/|\\/)?[^"']*\\.aspx[^"']*)["']/i);
                    if (urlInQuotes && urlInQuotes[1]) {
                        try {
                            return new URL(decodeCandidate(urlInQuotes[1]), location.href).href;
                        } catch {
                            return '';
                        }
                    }

                    const postbackDoc = jsExpr.match(/DocumentID(?:=|%3D)(\\d+)/i);
                    const postbackShop = jsExpr.match(/ShopID(?:=|%3D)(\\d+)/i);
                    const postbackLevel = jsExpr.match(/ProductLevelID(?:=|%3D)(\\d+)/i);

                    if (postbackDoc) {
                        const params = new URLSearchParams();
                        params.set('DocumentID', postbackDoc[1]);
                        if (postbackShop) params.set('ShopID', postbackShop[1]);
                        if (postbackLevel) params.set('ProductLevelID', postbackLevel[1]);
                        return `${location.origin}/promisesystem7/Reports/report_documentdetail.aspx?${params.toString()}`;
                    }

                    return '';
                };

                return anchors.map((anchor, idx) => {
                    const href = anchor.getAttribute('href') || '';
                    const onclick = anchor.getAttribute('onclick') || '';
                    const target = resolveTarget(href, onclick);

                    return {
                        index: idx + 1,
                        text: (anchor.textContent || '').trim(),
                        href,
                        onclick,
                        target
                    };
                });
            }''')

        def check_document(table_data, expected_no: str, context: str) -> int:
            if not table_data:
                raise RuntimeError(f'ไม่พบตารางเอกสาร {context}')
            if not table_data.get('document_no'):
                raise RuntimeError(f'ไม่พบเลขที่เอกสาร {context}')
            if expected_no and table_data['document_no'] != expected_no:
                raise RuntimeError(
                    f"เลขที่เอกสารไม่ตรงกับลิงก์ expected={expected_no} "
                    f"actual={table_data['document_no']} {context}"
                )
            return len(table_data.get('dataTable') or [])

        parser_page = None
        parser_lock = asyncio.Lock()

        def page_summary(body: str) -> str:
            title = re.search(r'<title[^>]*>(.*?)</title>', body, re.I | re.S)
            text = re.sub(r'<script.*?</script>|<style.*?</style>|<[^>]+>', ' ', body, flags=re.I | re.S)
            text = re.sub(r'\s+', ' ', html_lib.unescape(text)).strip()
            return f"title={(title.group(1).strip() if title else '-')!r} text={text[:200]!r}"

        async def fetch_detail(item: dict, context: str, timeout_ms: int) -> dict:
            # The detail table is server-rendered, so a plain HTTP GET (sharing the login
            # cookies) is enough; no tab, CSS or rendering per document.
            response = await self.context.request.get(item['target'], timeout=timeout_ms)
            body = await response.text()
            if not response.ok:
                raise RuntimeError(f"HTTP {response.status} {page_summary(body)}")
            if 'myTable' not in body or 'tblHeader' not in body:
                raise RuntimeError(f"Document tables missing from response {page_summary(body)}")
            async with parser_lock:
                await parser_page.set_content(body, wait_until='domcontentloaded', timeout=30000)
                table_data = await extract_table_data(parser_page)
            check_document(table_data, item.get('text'), context)
            return table_data

        async def scrape_target_url(
            item: dict, group_context: str, detail_sem: asyncio.Semaphore,
            attempts: int = max_attempts, timeout_ms: int = 60000, final: bool = True,
            first_timeout_ms: int = 15000, stats: dict | None = None,
        ):
            target_url, index = item['target'], item['index']
            context = f"{group_context} index={index} document={item.get('text') or '-'}"
            for attempt in range(1, attempts + 1):
                # Normal responses take < 1s; the server occasionally drops a request, so fail
                # fast first (15s, 30s, ...) and only wait the full timeout_ms on later attempts.
                attempt_timeout = min(timeout_ms, first_timeout_ms * 2 ** (attempt - 1))
                try:
                    async with detail_sem:
                        started = perf_counter()
                        table_data = await fetch_detail(item, context, attempt_timeout)
                    logger.debug(
                        "Document detail scraped %s rows=%d attempt=%d elapsed_seconds=%.3f",
                        context, len(table_data.get('dataTable') or []), attempt, perf_counter() - started,
                    )
                    return {'index': index, 'url': target_url, 'data': table_data}
                except Exception as exc:
                    if attempt == attempts:
                        if final:
                            logger.error(
                                "Document detail failed after retries %s url=%s attempts=%d",
                                context, target_url, attempt, exc_info=True,
                            )
                        raise RuntimeError(f'ดึงรายละเอียดเอกสารไม่สำเร็จ {context}') from exc
                    if stats is not None:
                        stats['retries'] = stats.get('retries', 0) + 1
                    # A single dropped request is routine on this server; only repeated failures warn.
                    logger.log(
                        logging.DEBUG if attempt == 1 else logging.WARNING,
                        "Document detail retry scheduled %s attempt=%d max_attempts=%d error_type=%s error=%s",
                        context, attempt, attempts, type(exc).__name__, str(exc).splitlines()[0],
                    )
                # Exponential backoff with jitter so retries don't hit the server in lockstep.
                await asyncio.sleep(min(30, 2 ** attempt) + random.uniform(0, 1))

        async def click_popup_and_scrape(item: dict, page, link, group_context: str):
            """Fallback for links whose URL cannot be decoded: click -> popup or same tab -> scrape."""
            context = f"{group_context} index={item['index']} document={item.get('text') or '-'}"
            popup_page = None
            try:
                previous_url = page.url
                try:
                    async with page.expect_popup(timeout=8000) as popup_info:
                        await link.click()
                    popup_page = await popup_info.value
                    await popup_page.wait_for_load_state('domcontentloaded')
                except PlaywrightTimeoutError:
                    if page.url == previous_url:
                        raise
                    table_data = await extract_table_data(page)
                    row_count = check_document(table_data, item.get('text'), context)
                    logger.debug("Document detail scraped same tab %s rows=%d", context, row_count)
                    await page.go_back(wait_until='domcontentloaded')
                    await page.wait_for_selector('span#MyTable a', timeout=15000)
                    return {'index': item['index'], 'url': previous_url, 'data': table_data}

                table_data = await extract_table_data(popup_page)
                row_count = check_document(table_data, item.get('text'), context)
                logger.debug("Document detail scraped popup %s url=%s rows=%d", context, popup_page.url, row_count)
                return {'index': item['index'], 'url': popup_page.url, 'data': table_data}
            except Exception as exc:
                logger.error("Document detail click fallback failed %s", context, exc_info=True)
                raise RuntimeError(f'คลิกเปิดเอกสารไม่สำเร็จ {context}') from exc
            finally:
                if popup_page is not None and not popup_page.is_closed():
                    await popup_page.close()

        async def open_report(page, doc_number: str, context: str, report_requests: dict):
            await page.goto(transactions_url, wait_until='domcontentloaded', timeout=60000)
            try:
                await page.wait_for_selector('tr#ShowDocGroup', timeout=15000)
            except PlaywrightTimeoutError as exc:
                raise RuntimeError('ไม่พบตารางข้อมูลเอกสารภายใน 15 วินาที') from exc

            show_doc_group = page.locator('tr#ShowDocGroup')
            document_dropdown = show_doc_group.locator('span#DocGroupText')
            date_input = show_doc_group.locator('div#MonthYearDate_DateText')
            month_checkbox = show_doc_group.locator('input#optViewByMonth')
            submit_button = show_doc_group.locator('input#SubmitForm, input[name="SubmitForm"]')

            await document_dropdown.locator('select[name="DocumentTypeGroupID"]').select_option(doc_number, timeout=15000)
            await date_input.locator('select[name="MonthYearDate_Month"]').select_option(str(month), timeout=15000)
            await date_input.locator('select[name="MonthYearDate_Year"]').select_option(str(year), timeout=15000)
            await month_checkbox.check(timeout=15000)

            logger.debug("Document report submitting %s", context)
            async with page.expect_navigation(wait_until='domcontentloaded', timeout=60000):
                await submit_button.dispatch_event('click', timeout=60000)

            try:
                await page.wait_for_selector('span#MyTable span#startTable table', timeout=30000)
            except PlaywrightTimeoutError as exc:
                logger.error(
                    "Document report table timed out %s url=%s requests=%s",
                    context, page.url, list(report_requests.values()),
                )
                await self.dump_debug_artifacts('document_transactions_timeout', page)
                raise RuntimeError(
                    f'ไม่พบตารางรายงานเอกสาร: doc_number={doc_number}, date={month}/{year}'
                ) from exc

        async def import_group(doc_number: str, detail_sem: asyncio.Semaphore) -> list[dict]:
            context = f"run_id={run_id} doc_number={doc_number} month={month} year={year}"
            group_started = perf_counter()
            logger.info("Document group started %s", context)
            page = await self.context.new_page()
            report_requests = {}

            def record_request(request):
                if request.resource_type in {'document', 'xhr', 'fetch'}:
                    report_requests[request] = [request.method, request.resource_type, 'pending']

            def record_response(response):
                if response.request in report_requests:
                    report_requests[response.request][2] = response.status

            def record_request_failure(request):
                if request in report_requests:
                    report_requests[request][2] = f"failed: {request.failure}"
                    logger.warning("Document report request failed %s error=%s", context, request.failure)

            async def record_dialog(dialog):
                logger.error("Document report dialog %s type=%s message=%s", context, dialog.type, dialog.message)
                await dialog.dismiss()

            page.on('pageerror', lambda error: logger.warning("Document report page error %s error=%s", context, error))
            page.on('dialog', record_dialog)
            page.on('request', record_request)
            page.on('response', record_response)
            page.on('requestfailed', record_request_failure)
            try:
                await open_report(page, doc_number, context, report_requests)
                anchor_locator = page.locator('span#MyTable a')
                popup_targets = await extract_popup_targets(page)
                direct_targets = [item for item in popup_targets if item.get('target')]
                unresolved_targets = [item for item in popup_targets if not item.get('target')]
                logger.info(
                    "Document group links found %s total=%d direct=%d unresolved=%d",
                    context, len(popup_targets), len(direct_targets), len(unresolved_targets),
                )
                if not popup_targets:
                    logger.warning("Document group has no documents %s", context)

                completed = 0

                async def scrape_with_progress(item):
                    nonlocal completed
                    try:
                        result = await scrape_target_url(item, context, detail_sem, final=False, stats=stats)
                    except Exception as exc:
                        deferred.append((item, exc))
                        return None
                    completed += 1
                    if completed % progress_every == 0 or completed == len(popup_targets):
                        logger.info(
                            "Document group progress %s documents=%d/%d elapsed_seconds=%.3f",
                            context, completed, len(popup_targets), perf_counter() - group_started,
                        )
                    return result

                deferred = []
                stats = {}
                tasks = [asyncio.create_task(scrape_with_progress(item)) for item in direct_targets]
                try:
                    results = [result for result in await asyncio.gather(*tasks) if result is not None]
                except BaseException:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    raise

                if deferred:
                    # Server hiccups usually pass; retry the leftovers one at a time with a longer timeout.
                    logger.warning(
                        "Document group deferred retry %s count=%d documents=%s",
                        context, len(deferred), [item.get('text') for item, _ in deferred],
                    )
                    await asyncio.sleep(10)
                    for item, _ in sorted(deferred, key=lambda entry: entry[0]['index']):
                        results.append(await scrape_target_url(
                            item, f"{context} pass=deferred", asyncio.Semaphore(1),
                            timeout_ms=120000, first_timeout_ms=60000, stats=stats,
                        ))
                        completed += 1
                    logger.info("Document group deferred retry succeeded %s count=%d", context, len(deferred))

                if unresolved_targets:
                    logger.warning(
                        "Document group click fallback %s count=%d", context, len(unresolved_targets),
                    )
                    for item in unresolved_targets:
                        link = anchor_locator.nth(item['index'] - 1)
                        results.append(await click_popup_and_scrape(item, page, link, context))
                        completed += 1

                results.sort(key=lambda result: result['index'])
                logger.info(
                    "Document group completed %s documents=%d rows=%d retries=%d elapsed_seconds=%.3f",
                    context, len(results),
                    sum(len(result['data'].get('dataTable') or []) for result in results),
                    stats.get('retries', 0),
                    perf_counter() - group_started,
                )
                return results
            finally:
                await page.close()

        async def run_group(doc_number: str, detail_sem: asyncio.Semaphore):
            for attempt in range(1, max_attempts + 1):
                try:
                    return doc_number, await import_group(doc_number, detail_sem), None
                except Exception as exc:
                    if attempt == max_attempts:
                        logger.error(
                            "Document group failed after retries run_id=%s doc_number=%s attempts=%d",
                            run_id, doc_number, attempt, exc_info=True,
                        )
                        return doc_number, None, exc
                    logger.warning(
                        "Document group retry scheduled run_id=%s doc_number=%s attempt=%d "
                        "max_attempts=%d error_type=%s error=%s",
                        run_id, doc_number, attempt, max_attempts, type(exc).__name__, exc,
                    )
                    await asyncio.sleep(5 * attempt)

        current_dt = datetime.now(ZoneInfo("Asia/Bangkok")).date()
        month = current_dt.month if month is None else month
        year = current_dt.year if year is None else year
        for name, value, valid in (
            ('month', month, type(month) is int and 1 <= month <= 12),
            ('year', year, type(year) is int and 1 <= year <= 9999),
            ('max_concurrency', max_concurrency, type(max_concurrency) is int and max_concurrency >= 1),
            ('max_attempts', max_attempts, type(max_attempts) is int and max_attempts >= 1),
            ('progress_every', progress_every, type(progress_every) is int and progress_every >= 1),
        ):
            if not valid:
                logger.error("Invalid document transactions argument run_id=%s %s=%r", run_id, name, value)
                raise ValueError(f"Invalid {name}: {value!r}")

        logger.info(
            "Document transactions V2 started run_id=%s month=%02d year=%d groups=%s concurrency=%d max_attempts=%d",
            run_id, month, year, list(self.DOCUMENT_GROUPS_V2), max_concurrency, max_attempts,
        )
        self.page = await self.login()
        parser_page = await self.context.new_page()
        # The parser only renders fetched HTML; never let it load CSS/images/scripts from the network.
        await parser_page.route('**/*', lambda route: route.abort())

        # Groups run one at a time: the POS server serializes requests per session,
        # so concurrent report pages queue behind detail pages and time out.
        detail_sem = asyncio.Semaphore(max_concurrency)
        results = []
        try:
            for number in self.DOCUMENT_GROUPS_V2:
                result = await run_group(number, detail_sem)
                if result[2] is not None:
                    logger.error(
                        "Document transactions V2 aborted; database unchanged run_id=%s failed_group=%s",
                        run_id, number,
                    )
                    raise RuntimeError("Document transactions reports failed; database unchanged") from result[2]
                results.append(result)
        finally:
            await parser_page.close()

        documents, seen_urls, duplicates = [], set(), 0
        for _, group_documents, _ in results:
            for document in group_documents:
                if document['url'] in seen_urls:
                    duplicates += 1
                    continue
                seen_urls.add(document['url'])
                documents.append(document)
        if duplicates:
            logger.warning("Document transactions V2 duplicate links skipped run_id=%s count=%d", run_id, duplicates)
        scrape_seconds = perf_counter() - run_started
        logger.info(
            "Document transactions V2 scraped run_id=%s documents=%d rows=%d elapsed_seconds=%.3f",
            run_id, len(documents), sum(len(d['data'].get('dataTable') or []) for d in documents), scrape_seconds,
        )
        unit_overrides = apply_document_unit_overrides(documents)
        if unit_overrides:
            logger.info(
                "Document transactions V2 units overridden run_id=%s rows=%d codes=%s",
                run_id, sum(unit_overrides.values()), unit_overrides,
            )

        await asyncio.to_thread(
            self.tran_repo.run_document_transactions_import_v2,
            documents, month=month, year=year, run_id=run_id,
        )
        logger.info(
            "Document transactions V2 completed run_id=%s month=%02d year=%d documents=%d elapsed_seconds=%.3f",
            run_id, month, year, len(documents), perf_counter() - run_started,
        )

    async def import_weekly_orders(self, run_id: str, year: int, max_concurrency: int = 5, max_attempts: int = 3,
                                current_date: date | None = None,
                                skipped_branches: set[str] | frozenset[str] = frozenset()) -> dict:
        """Scrape this week's PO documents and import them only when none has an error.

        Returns {'documents': int, 'imported': bool, 'failures': [...], 'missing_branches': [...] | None}
        and never sends email; the scheduled job decides who to notify. An empty document list counts
        as a failure, and so does each shopinfo branch (except Central Kitchen and skipped_branches,
        which an admin confirmed as not ordering) without a document this week. missing_branches lists
        branches without a document that are not skipped (None when no document was found at all).
        """
        async def weekly_order_import(href: str, sem: asyncio.Semaphore):
            item_code = [
                'DSTD01010',
                'FGCK01030',
                'FGCK01031',
                'FGCK01029',
                'FFVF01024',
                'FFRC01014',
                'FFVF02016',
                'DSTD01004',
                'FGCK01181',
                'DSIC01004',
                'FFIG01028'
            ]
            
            async def _extract_order_data(target_page):
                await target_page.wait_for_selector('div#responseText table tbody', state='attached', timeout=30000)
                return await target_page.evaluate('''() => {
                    const rows = Array.from(document.querySelectorAll('div#responseText table tbody tr'));
                    if (!rows || rows.length === 0) return null;
                    const orderData = [];
                    
                    for (const row of rows) {
                        if (row.getAttribute('id')) break;
                        const cells = row.querySelectorAll('td');
                        
                        if (!cells || cells.length === 0) continue;
                        const rowData = Array.from(cells).map(cell => cell.innerText.trim()).filter(text => text !== '');
                        
                        orderData.push(rowData.slice(0, 5));
                    }
                    return orderData;
                }''')
            
            logger.info("Starting weekly order import for href=%s", href)
            
            # The POS returns relative links; page.goto() needs an absolute URL.
            order_url = urljoin(self.page.url, href)
            
            async with sem:
                context = f"run_id={run_id} href={href} year={year}"
                logger.info("Order import started %s", context)
                page = await self.context.new_page()
                
                try:
                    await page.goto(order_url, wait_until='domcontentloaded', timeout=60000)
                    # เพิ่มการรอให้ element ที่ต้องการปรากฏบนหน้าเว็บ
                    
                    #ตรวจสอบว่าสาขานั้นๆ วันที่จัดส่งถูกต้องตามรอบรถหรือไม่
                    order_branch = await page.locator('select#ddlInv').inner_text()
                    document_no = await page.locator('span#lbDocumentNumber').inner_text()
                    
                    order_day = int(await page.locator('select#RdoDocs_DdlDay').input_value())
                    order_month = int(await page.locator('select#RdoDocs_DdlMonth').input_value())
                    order_year = int(await page.locator('select#RdoDocs_DdlYear').input_value())
                    order_date = date(order_year, order_month, order_day)
                    
                    delivery_day = int(await page.locator('select#RdoDues_DdlDay').input_value())
                    delivery_month = int(await page.locator('select#RdoDues_DdlMonth').input_value())
                    delivery_year = int(await page.locator('select#RdoDues_DdlYear').input_value())
                    delivery_date = date(delivery_year, delivery_month, delivery_day)
                    
                    if delivery_date not in getAllWeek(order_date, 'next'):
                        logger.error("วันที่จัดส่งไม่อยู่ในสัปดาห์ถัดไปสำหรับสาขา %s", order_branch)
                        return {
                            'status': 'error',
                            'order_branch': order_branch,
                            'document_no': document_no,
                            'order_date': order_date,
                            'delivery_date': delivery_date,
                            'error_message': "วันที่จัดส่งไม่อยู่ในสัปดาห์ถัดไป"
                        }
                    
                    if not deli_day(delivery_date, order_branch):
                        logger.error("วันที่จัดส่งไม่ตรงกับรอบรถสำหรับสาขา %s", order_branch)
                        return {
                            'status': 'error',
                            'order_branch': order_branch,
                            'document_no': document_no,
                            'order_date': order_date,
                            'delivery_date': delivery_date,
                            'error_message': "วันที่จัดส่งไม่ตรงกับรอบรถ"
                        }
                    
                    payload = await _extract_order_data(page)
                    
                    return {
                        'status': 'success',
                        'order_branch': order_branch,
                        'document_no': document_no,
                        'order_date': order_date,
                        'delivery_date': delivery_date,
                        'payload': [item for item in payload if item[1] in item_code]
                    }
                    
                finally:
                    await page.close()
        
        def deli_day(date, branch):
            if branch in ['Mercury Ville', 'All Season', 'Siam Discovery', 'One Bangkok']:
                new_branch = 'Zone1'
            elif branch in ['Terminal21 Rama3', 'Silom']:
                new_branch = 'Zone2'
            else:
                new_branch = branch

            branch_deli = {
                'Terminal 21': ['Monday', 'Tuesday','Wednesday', 'Thursday', 'Friday', 'Saturday'],
                'Central Rama 9': ['Monday', 'Tuesday', 'Thursday', 'Saturday'],
                'Icon Siam': ['Monday', 'Tuesday', 'Thursday', 'Friday', 'Saturday'],
                'Zone1': ['Monday', 'Wednesday', 'Friday'],
                'Zone2': ['Tuesday', 'Thursday', 'Saturday']
            }

            return date.strftime('%A') in branch_deli[new_branch]
        
        def getAllWeek(date, how= 'present'):
            '''
                getAllWeek(date: datetime, how: str) -> list
                This Function use for get exactly date in week by condition
                parameter how:
                    - how = present:
                        get all date of week calculate by input date parameter start from Sunday to Satureday
                    - how = next:
                        get all date of next week calculate by input date parameter start from Sunday to Satureday
                    - how = last:
                        get all date of last week calculate by input date parameter start from Sunday to Satureday
            '''
            day_since_sunday = (date.weekday() + 1) % 7
            if how == 'present':
                start = date - timedelta(days= day_since_sunday)
            elif how == 'next':
                start = date + timedelta(days= 7 - day_since_sunday) 
            else:
                start = date - timedelta(days= 7 + day_since_sunday)

            timePeriod = [start + timedelta(days= day) for day in range(0, 7)]
            return timePeriod
        
        run_started = perf_counter()
        logger.info(
            "Weekly orders started run_id=%s year=%d concurrency=%d max_attempts=%d",
            run_id, year, max_concurrency, max_attempts,
        )
        
        self.page = await self.login()
        po_documents = self.page.locator('div#PODocument table tbody tr')
        
        data_rows = []
        if current_date is None:
            current_date = datetime.now(ZoneInfo("Asia/Bangkok")).date()
        
        for order in await po_documents.all():
            row_date = date.strftime(datetime.strptime(await order.locator('td').nth(3).text_content(), "%d/%m/%Y"), "%Y-%m-%d")
            if datetime.strptime(row_date, "%Y-%m-%d").date() in getAllWeek(current_date, 'present'):
                data_rows.append(order.locator('td').nth(1).locator('a'))
        
        sem = asyncio.Semaphore(max_concurrency)
        
        async def _run_for_doc(href: str):
            for attempt in range(1, 7):
                try:
                    result = await weekly_order_import(href=href, sem=sem)
                    return href, result, None
                except Exception as exc:
                    if attempt == 6:
                        logger.exception(
                            "Document transactions group failed after retries run_id=%s href=%s attempts=%d",
                            run_id, href, attempt,
                        )
                        
                        return href, None, exc
                    
                    logger.warning(
                        "transaction doc retry scheduled run_id=%s href=%s attempt=%d max_attempts=6 error_type=%s",
                        run_id, href, attempt, type(exc).__name__,
                        exc_info=True,
                    )
                    await asyncio.sleep(2)

        hrefs = [await a.get_attribute('href') for a in data_rows]
        tasks = [_run_for_doc(href) for href in hrefs if href]
        results = await asyncio.gather(*tasks, return_exceptions=False)

        successes, failures = [], []
        missing_branches = None
        for href, result, exc in results:
            if exc is not None:
                failures.append({
                    'href': href, 'document_no': None, 'order_branch': None,
                    'order_date': None, 'delivery_date': None,
                    'error_message': f"เปิดเอกสารไม่สำเร็จ: {type(exc).__name__}: {exc}",
                })
            elif result.get('status') == 'success':
                successes.append(result)
            else:
                failures.append(dict(result, href=href))
        if not results:
            failures.append({
                'href': None, 'document_no': None, 'order_branch': None,
                'order_date': None, 'delivery_date': None,
                'error_message': f"ไม่พบเอกสารสั่งซื้อของสัปดาห์ที่มีวันที่ {current_date:%d/%m/%Y} ใน POS",
            })
        else:
            # Every shopinfo branch except the kitchen must have ordered; otherwise the week is incomplete.
            shopinfo = await asyncio.to_thread(
                self.tran_repo.execute_custom_query,
                "SELECT branch FROM shopinfo WHERE branch IS NOT NULL AND branch <> '' AND branch <> %s",
                (EXCLUDED_REPORT_BRANCH,), False,
            )
            expected = {str(row['branch']).strip() for row in shopinfo}
            ordered = {
                str(r['order_branch']).strip() for r in successes + failures if r.get('order_branch')
            }
            skipped = (expected & set(skipped_branches)) - ordered
            if skipped:
                logger.info("Weekly orders branches skipped by admin run_id=%s branches=%s", run_id, sorted(skipped))
            missing_branches = sorted(expected - ordered - skipped)
            for branch in missing_branches:
                failures.append({
                    'href': None, 'document_no': None, 'order_branch': branch,
                    'order_date': None, 'delivery_date': None, 'reason': 'missing_branch',
                    'error_message': (f"ไม่พบเอกสารสั่งซื้อของสาขานี้ในสัปดาห์ที่มีวันที่ {current_date:%d/%m/%Y} "
                                    f"(ต้องครบ {len(expected)} สาขา ไม่รวม {EXCLUDED_REPORT_BRANCH})"),
                })

        logger.info(
            "Weekly orders scraped run_id=%s documents=%d success=%d errors=%d elapsed_seconds=%.3f",
            run_id, len(results), len(successes), len(failures), perf_counter() - run_started,
        )

        # All or nothing: a partially imported week must not be reported as complete.
        if failures:
            logger.warning(
                "Weekly orders import skipped run_id=%s errors=%d documents=%s",
                run_id, len(failures), [failure['document_no'] or failure['href'] for failure in failures],
            )
        else:
            await asyncio.to_thread(self.tran_repo.run_weekly_orders_import, successes, run_id=run_id)

        logger.info(
            "Weekly orders completed run_id=%s imported=%s errors=%d elapsed_seconds=%.3f",
            run_id, not failures, len(failures), perf_counter() - run_started,
        )
        return {
            'documents': len(results), 'imported': not failures,
            'failures': failures, 'base_url': self.page.url, 'missing_branches': missing_branches,
        }

    @staticmethod
    def _weekly_order_error_email(failures: list, base_url: str,
                                note: str = "กรุณาแก้ไขเอกสารใน POS แล้วรันการนำเข้าอีกครั้ง",
                                respond_url: str | None = None) -> tuple[str, str, str]:
        """respond_url (portal page for missing branches) adds wait/skip buttons for admins."""
        def fmt(value):
            return value.strftime('%d/%m/%Y') if isinstance(value, date) else (value or '-')

        subject = f"[Weekly Orders] พบเอกสารสั่งซื้อที่ต้องแก้ไข {len(failures)} รายการ"
        lines = ["พบเอกสารสั่งซื้อที่ต้องแก้ไข ดังนี้", ""]
        html_rows = []
        for no, failure in enumerate(failures, 1):
            url = urljoin(base_url, failure['href']) if failure.get('href') else ''
            cells = [
                str(no), fmt(failure.get('document_no')), fmt(failure.get('order_branch')),
                fmt(failure.get('order_date')), fmt(failure.get('delivery_date')),
                failure.get('error_message') or '-',
            ]
            lines.append(
                f"{cells[0]}. เลขที่เอกสาร: {cells[1]} | สาขา: {cells[2]} | วันที่สั่ง: {cells[3]} "
                f"| วันที่จัดส่ง: {cells[4]} | ปัญหา: {cells[5]}"
            )
            if url:
                lines.append(f"   ลิงก์: {url}")
            link = f'<a href="{html_lib.escape(url)}">เปิดเอกสาร</a>' if url else '-'
            html_rows.append(
                "<tr>" + "".join(f"<td>{html_lib.escape(cell)}</td>" for cell in cells) + f"<td>{link}</td></tr>"
            )
        lines += ["", note]
        headers = ['#', 'เลขที่เอกสาร', 'สาขา', 'วันที่สั่ง', 'วันที่จัดส่ง', 'ปัญหา', 'ลิงก์']
        respond_html = ""
        if respond_url and any(f.get('reason') == 'missing_branch' for f in failures):
            separator = '&' if '?' in respond_url else '?'
            wait_url, skip_url = f"{respond_url}{separator}action=wait", f"{respond_url}{separator}action=skip"
            lines += [
                "", "กรณีสาขาไม่ได้สั่ง (เฉพาะผู้ดูแลระบบ เข้าสู่ระบบ Portal):",
                f"- รอสาขาสั่ง: {wait_url}",
                f"- ยืนยันว่าสาขาไม่สั่งจริง แล้วดึงข้อมูลในรอบถัดไป: {skip_url}",
            ]
            button = ("display:inline-block;padding:10px 18px;margin:4px 8px 4px 0;border-radius:6px;"
                      "color:#fff;text-decoration:none;font-weight:bold;background:")
            respond_html = (
                "<p><b>กรณีสาขาไม่ได้สั่ง</b> (เฉพาะผู้ดูแลระบบ ต้องเข้าสู่ระบบ Portal และกดยืนยันอีกครั้ง)</p><p>"
                f'<a href="{html_lib.escape(wait_url)}" style="{button}#6b7280">รอสาขาสั่ง</a>'
                f'<a href="{html_lib.escape(skip_url)}" style="{button}#16a34a">ยืนยันสาขาไม่สั่ง</a></p>'
                "<p>ยืนยันแล้วระบบจะข้ามสาขาที่เลือกและดึงข้อมูลในรอบถัดไป (ภายในประมาณ 2 ชั่วโมง)</p>"
            )
        html_body = (
            "<p>พบเอกสารสั่งซื้อที่ต้องแก้ไข ดังนี้</p>"
            '<table border="1" cellpadding="6" cellspacing="0" style="border-collapse:collapse">'
            "<tr>" + "".join(f"<th>{header}</th>" for header in headers) + "</tr>"
            + "".join(html_rows) + "</table>"
            f"<p>{html_lib.escape(note)}</p>" + respond_html
        )
        return subject, "\n".join(lines), html_body

    async def update_ending(self, max_concurrency, max_attempts,
                            run_date: date | None = None, sql_only: bool = False):
        """Import only after all POS templates are verified; email the outcome either way.

        run_date (default: today in Asia/Bangkok) sets the source range and template_date,
        so past months can be backfilled. sql_only skips the POS update and only
        re-imports ending_template; POS keeps a single current template, so backfilling
        it would overwrite today's selection.
        """
        def _notify(subject, body):
            EmailSender(recipients_from_env("SYSTEM_ERROR_REPORT_TO")).send_email(subject, body)

        self.current_date = run_date or datetime.now(ZoneInfo("Asia/Bangkok")).date()
        mode = "SQL only" if sql_only else "POS + SQL"
        logger.info("Updated Ending run_date=%s mode=%s", self.current_date, mode)
        try:
            if not sql_only:
                await self._update_ending(max_concurrency, max_attempts, run_date=self.current_date)
            result = await asyncio.to_thread(import_ending_template, self.current_date)
        except Exception as exc:
            logger.exception("Updated Ending failed; ending_template import not completed")
            try:
                await asyncio.to_thread(
                    _notify,
                    "[Updated Ending] Update/import failed",
                    f"Ending template update/import failed.\n"
                    f"Run date: {self.current_date} ({mode})\n"
                    f"No ending_template data was committed by this run.\n"
                    f"Previously saved POS changes may remain.\n"
                    f"Error: {type(exc).__name__}: {exc}",
                )
            except Exception:
                logger.exception("Updated Ending error email delivery failed")
            raise
        logger.info("Updated Ending completed; ending_template import committed")
        try:
            await asyncio.to_thread(
                _notify,
                "[Updated Ending] Update/import completed",
                (
                    "Ending template import completed (POS not updated: SQL only).\n"
                    if sql_only else
                    "Ending template update on POS and import to ending_template completed.\n"
                )
                + f"Template date: {result['template_date']}\n"
                f"Existing rows replaced (same month): {result['replaced']}\n"
                f"Rows imported (CK): {result['inserted_ck']}\n"
                f"Rows imported (Branch): {result['inserted_branch']}\n"
                f"Product details updated: {result['details_updated']}",
            )
        except Exception:
            # Data is already committed; a notification failure must not fail the job.
            logger.exception("Updated Ending success email delivery failed")

    async def _select_ending_ingredients(self, data_table, ingredient_codes):
        """Select exactly the supplied material codes in one browser evaluation."""
        return await data_table.evaluate(
            """
            (table, ingredientCodes) => {
                const codes = new Set(ingredientCodes.map(code => String(code).trim()));
                const checkboxes = [];
                const pageCodes = new Set();
                let changed = 0;
                for (const row of table.querySelectorAll('tbody tr')) {
                    const codeCell = row.cells[1];
                    const checkbox = row.querySelector('input[type="checkbox"]');
                    if (!codeCell || !checkbox) continue;
                    pageCodes.add(codeCell.textContent.trim());
                    const shouldCheck = codes.has(codeCell.textContent.trim());
                    if (checkbox.checked !== shouldCheck) {
                        checkbox.click();
                        changed++;
                    }
                    if (checkbox.checked !== shouldCheck) {
                        throw new Error(`Cannot update ending checkbox: ${codeCell.textContent.trim()}`);
                    }
                    checkboxes.push(checkbox);
                }
                const selected = checkboxes.filter(checkbox => checkbox.checked).length;
                const selectAll = table.querySelector('thead input#chkSelectAll');
                if (selectAll) {
                    selectAll.checked = checkboxes.length > 0 && selected === checkboxes.length;
                }
                const missing = [...codes].filter(code => !pageCodes.has(code));
                return {rows: checkboxes.length, selected, changed, missing};
            }
            """,
            ingredient_codes,
        )

    async def _save_ending_template(self, page, expected_codes):
        """Click save, wait for the postback reload, then confirm the saved ticks match."""
        async with page.expect_navigation():
            await page.locator('button#btnSave').click()
        await page.wait_for_load_state('networkidle')

        saved_codes = set(await page.locator('div#responseText').evaluate(
            """
            table => Array.from(table.querySelectorAll('tbody tr'))
                .filter(row => row.cells[1] && row.querySelector('input[type="checkbox"]')?.checked)
                .map(row => row.cells[1].textContent.trim())
            """
        ))
        expected_codes = {str(code).strip() for code in expected_codes}
        not_saved = sorted(expected_codes - saved_codes)
        unexpected = sorted(saved_codes - expected_codes)
        if not_saved or unexpected:
            raise RuntimeError(
                f"Ending template save mismatch not_saved={not_saved[:10]} "
                f"unexpected={unexpected[:10]} (counts {len(not_saved)}/{len(unexpected)})"
            )
        return {'checked': len(saved_codes)}

    async def _update_ending(self, max_concurrency, max_attempts, run_date: date | None = None):
        tran_repo = TransactionRepository()

        async def checking_template_loaded(sem, branchkey: str):
            ending_template_url = 'http://203.150.199.46/promiseinventory7/Inventory/CountStockConfig.aspx?ID=15067&Order=10&GroupID=25&LangID=2&StaffID=23&StaffRoleID=2&InvenID=1'

            async with sem:
                context = f"run_id={run_id} branch={branchkey}"
                logger.info("Ending template check %s", context)
                page = await self.context.new_page()
                
                try:
                    await page.goto(ending_template_url)
                    branch_dropdown = page.locator('select#cboInventoryName')
                    # Changing the dropdown triggers a full ASP.NET postback; wait for the reloaded page.
                    if await branch_dropdown.input_value() != branchkey:
                        async with page.expect_navigation():
                            await branch_dropdown.select_option(branchkey)
                    await page.wait_for_load_state('networkidle')
                    selected_branch = await branch_dropdown.input_value()
                    if selected_branch != branchkey:
                        raise RuntimeError(f"Ending template loaded branch {selected_branch}, expected {branchkey}")
                    
                    dataTable = page.locator('div#responseText')
                    
                    ingredient_codes = ck_ingredient_code if branchkey == '1' else branch_rows
                    selection = await self._select_ending_ingredients(dataTable, ingredient_codes)
                    logger.info(
                        "Ending template selected %s rows=%d selected=%d changed=%d missing=%s",
                        context, selection['rows'], selection['selected'], selection['changed'],
                        selection.get('missing', []),
                    )
                    if selection.get('missing'):
                        raise RuntimeError(
                            f"Ending template missing materials {context}: {selection['missing']}"
                        )
                    
                    expected_codes = set(ingredient_codes)
                    saved = await self._save_ending_template(page, expected_codes)
                    logger.info(
                        "Ending template saved %s saved_checked=%d",
                        context, saved['checked'],
                    )
                    
                except Exception:
                    logger.exception("Ending template selection failed %s", context)
                    raise
                finally:
                    await page.close()
                    
            return
            
        run_started = perf_counter()
        self.current_date = run_date or datetime.now(ZoneInfo("Asia/Bangkok")).date()
        start_date = self.current_date.replace(day=1, month=self.current_date.month - 1 if self.current_date.month > 1 else 12, year=self.current_date.year if self.current_date.month > 1 else self.current_date.year - 1)
        
        run_id = uuid4().hex[:12]
        
        shopinfo = tran_repo.execute_custom_query('SELECT branchkey, branch FROM shopinfo')
        branch_names = {
            str(branchkey).strip(): str(branch).strip()
            for branchkey, branch in zip(shopinfo['branchkey'], shopinfo['branch'])
        }
        branchkeys = list(branch_names)
        if not branchkeys:
            raise RuntimeError("No branches found for ending template update")
        
        ck_query = '''
            SELECT DISTINCT material_code, material_name
            FROM document_transactions
            WHERE 
                ((document_type = "ใบรับสินค้าตรง" AND branch = "Central Kitchen")
                OR (document_type = "เอกสารโอนย้ายสินค้า" AND from_branch = "Central Kitchen"))
                AND document_date BETWEEN %s AND %s
            '''
        branch_query = '''
            SELECT DISTINCT material_code, material_name
            FROM document_transactions
            WHERE 
                ((document_type in ("ใบรับสินค้าตรง", "ใบรับสินค้าจากสั่งซื้อ") AND branch != "Central Kitchen")
                OR (document_type = "ใบรับสินค้าจากโอนถ่าย" AND from_branch = "Central Kitchen"))
                AND document_date BETWEEN %s AND %s
            '''
        
        ck_ingredient_df = tran_repo.execute_custom_query(ck_query, (start_date, self.current_date))
        branch_df = tran_repo.execute_custom_query(branch_query, (start_date, self.current_date))
        branch_df = branch_df.drop_duplicates(subset=['material_code'])
        branch_df = branch_df.reset_index(drop=True)
        branch_df = branch_df[~branch_df['material_code'].isin(except_count_branches)]
        
        ck_ingredient_code = sorted(ck_ingredient_df['material_code'].to_list())
        branch_rows = sorted(branch_df['material_code'].to_list())
        
        logger.info("Branch rows: %s", len(branch_rows))
        logger.info("CK ingredient codes: %s", len(ck_ingredient_code))
        
        logger.info(
            "Updated Ending started run_id=%s year=%d concurrency=%d max_attempts=%d",
            run_id, self.current_date.year, max_concurrency, max_attempts,
        )
        
        sem = asyncio.Semaphore(max_concurrency)
    
        self.page = await self.login()
        
        async def _open_ending_template(branchkey: str):
            result = await checking_template_loaded(sem= sem, branchkey=branchkey)
            return result

        tasks = [_open_ending_template(str(branchkey).strip()) for branchkey in branchkeys]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        for result in results:
            if isinstance(result, asyncio.CancelledError):
                raise result
        failures = [
            f"branch={branchkey} ({branch_names[branchkey]}): {result}"
            for branchkey, result in zip(branchkeys, results)
            if isinstance(result, Exception)
        ]
        if failures:
            raise RuntimeError("Ending template update failed:\n" + "\n".join(failures))

    async def _extract_stockonly_data(self, page):
        await page.wait_for_selector('span#MyTable', state='visible', timeout=150000)
        await page.wait_for_selector('span#startTable tbody', state='attached', timeout=30000)
        rows = await page.evaluate('''() => {
            const body = document.querySelector('span#startTable tbody');
            return Array.from(body.rows, row => {
                const cells = Array.from(row.cells);
                const declaredColor = row.getAttribute('bgcolor')
                    || cells.find(cell => cell.hasAttribute('bgcolor'))?.getAttribute('bgcolor');
                const style = document.createElement('span').style;
                if (declaredColor) style.backgroundColor = declaredColor;
                const colors = [
                    style.backgroundColor,
                    ...[cells[0], row].filter(Boolean)
                        .map(element => getComputedStyle(element).backgroundColor),
                ];
                const background = colors
                    .map(color => color.match(/rgba?\\(\\s*(\\d+),\\s*(\\d+),\\s*(\\d+)(?:,\\s*([\\d.]+))?\\s*\\)/))
                    .find(color => color && (color[4] === undefined || Number(color[4]) > 0));
                return {
                    color: background ? background.slice(1, 4).map(Number) : [255, 255, 255],
                    colspan: cells[0]?.colSpan || 0,
                    cells: cells.map(cell => cell.innerText.trim()),
                };
            });
        }''')
        return _parse_stockonly_rows(rows)

    async def import_stockonly(self, year: int, month: int, max_concurrency: int, max_attempts: int):
        """Import missing branch-days through yesterday in Bangkok time.

        Existing stock_only rows and completed empty days are skipped. Past months
        include every day; future months are ignored. Returns newly saved rows by branch.
        Empty reports are logged at INFO (app.jobs.pos_stockonly_job writes logs/pos-stockonly.log).
        """
        start = date(year, month, 1)
        if max_concurrency < 1 or max_attempts < 1:
            raise ValueError("max_concurrency and max_attempts must be at least 1")
        yesterday = datetime.now(ZoneInfo("Asia/Bangkok")).date() - timedelta(days=1)
        end = min(date(year, month, calendar.monthrange(year, month)[1]), yesterday)
        if start > end:
            return {}

        run_id = uuid4().hex[:12]
        stock_only_url = 'http://203.150.199.46/promisesystem7/Reports/report_sale_stockonly.aspx?ID=520&Order=130&GroupID=8'
        
        logger.info("Starting stock-only import for %s year=%d month=%d", run_id, year, month)
        
        branches = self.tran_repo.execute_custom_query("SELECT branchkey FROM shopinfo WHERE branchkey <> '1'")
        if branches.empty:
            raise RuntimeError("No branches found for stock-only import")
        branchkeys = [str(branchkey).strip() for branchkey in branches['branchkey']]
        repository = StockOnlyRepository()
        await asyncio.to_thread(repository.ensure_table)
        pending = []
        for branchkey in branchkeys:
            existing = await asyncio.to_thread(repository.imported_dates, branchkey, start, end)
            pending.extend(
                (branchkey, start + timedelta(days=offset))
                for offset in range((end - start).days + 1)
                if start + timedelta(days=offset) not in existing
            )
        if not pending:
            return {}
        
        sem = asyncio.Semaphore(max_concurrency)
        self.page = await self.login()
        
        async def stockonly_import(branchkey: str, report_date: date):
            logger.info("Importing stock-only branch=%s date=%s", branchkey, report_date)

            async with sem:
                for attempt in range(1, max_attempts + 1):
                    page = None
                    try:
                        page = await self.context.new_page()
                        await page.goto(stock_only_url, timeout=60000)
                        await page.locator('input#optViewByDate').click()
                        monthyear_box = page.locator('div#DailyDate_DateText')
                        await monthyear_box.locator('select[name="DocDaily_Day"]').select_option(str(report_date.day))
                        await monthyear_box.locator('select[name="DocDaily_Month"]').select_option(str(report_date.month))
                        await monthyear_box.locator('select[name="DocDaily_Year"]').select_option(str(report_date.year))

                        await page.locator('select#cboShopInfo').select_option(branchkey)
                        await page.locator('input#SubmitForm').dispatch_event("click")
                        await page.wait_for_load_state("networkidle")

                        payload = await self._extract_stockonly_data(page)
                        saved = await asyncio.to_thread(repository.save_day, branchkey, report_date, payload)
                        if not payload:
                            logger.info(
                                "Stock-only ไม่มีข้อมูล run_id=%s branch=%s date=%s rows=0 saved=%s",
                                run_id, branchkey, report_date.isoformat(), saved,
                            )
                            return []
                        logger.info(
                            "Stock-only day completed branch=%s date=%s rows=%d saved=%s",
                            branchkey, report_date, len(payload), saved,
                        )
                        return payload if saved else []

                    except Exception:
                        logger.exception(
                            "Stock-only request failed run_id=%s branch=%s date=%s attempt=%d/%d",
                            run_id, branchkey, report_date, attempt, max_attempts,
                        )
                        if attempt == max_attempts:
                            raise
                    finally:
                        if page is not None:
                            await page.close()

        results = await asyncio.gather(
            *(stockonly_import(branchkey, report_date) for branchkey, report_date in pending),
            return_exceptions=True,
        )
        failures = []
        imported = {}
        for (branchkey, report_date), result in zip(pending, results):
            if isinstance(result, asyncio.CancelledError):
                raise result
            if isinstance(result, Exception):
                failures.append(f"branch={branchkey}: {result} date={report_date}")
            else:
                imported.setdefault(branchkey, []).extend(result)
        if failures:
            raise RuntimeError("Stock-only request failed:\n" + "\n".join(failures))
        return imported
    
    async def import_ending_mockup(
        self, max_concurrency: int = 5, *, ending_date: date | None = None, branch_keys: set[str] | None = None,
    ) -> tuple[dict[str, list[list[str | int]]], dict[str, str]]:
        """Return (rows by branch, errors by branch) without writing to the database.

        Branches use ENDING_MOCKUP_PORT; Rama 9 uses ENDING_MOCKUP_R9_PORT
        (a port or its full POS origin). Each branch logs in in an isolated context.
        Branches with only a history header are logged and return an empty list.
        History is filtered from the period end through the end of the following month.
        """
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be at least 1")

        if ending_date is None:
            today = datetime.now(ZoneInfo("Asia/Bangkok")).date()
            ending_date = today.replace(day=1) - timedelta(days=1)
        following_month = ending_date + timedelta(days=1)
        if following_month.day != 1:
            raise ValueError("ending_date must be the last day of the month")
        last_day = calendar.monthrange(following_month.year, following_month.month)[1]
        if branch_keys is not None and (unknown := branch_keys - self.ENDING_MOCKUP_BRANCHES.keys()):
            raise ValueError(f"Unknown ending mockup branches: {', '.join(sorted(unknown))}")
        branch_webs = {key: url for key, url in self.ENDING_MOCKUP_BRANCHES.items()
                       if branch_keys is None or key in branch_keys}
        if not branch_webs:
            return {}, {}
        sem = asyncio.Semaphore(max_concurrency)

        async def import_data(browser: Browser, branch_key: str, branch_url: str) -> list[list[str | int]]:
            async with sem:
                port_setting = 'ENDING_MOCKUP_R9_PORT' if branch_key == '3' else 'ENDING_MOCKUP_PORT'
                port = os.getenv(port_setting, '').strip()
                if branch_key == '3' and port.startswith(('http://', 'https://')):
                    origin = port.rstrip('/')
                elif port.isascii() and port.isdecimal() and 0 < int(port) <= 65535:
                    origin = f'{branch_url}:{port}'
                else:
                    raise ValueError(f'Missing or invalid {port_setting}')
                template_url = f'{origin}/promiseinventory7/Inventory/MonthlyStock.aspx'

                context = await self._new_context(browser)
                try:
                    if self.fast_mode:
                        await context.route('**/*', self._route_for_speed)
                    page = await context.new_page()
                    await self._login_page(page, template_url, ending_mockup=True)

                    await page.locator('button#btnCountStockHistory').click()
                    date_table = page.locator('table.admintable')
                    await date_table.locator('select#ddlYearFrom').select_option(str(ending_date.year))
                    await date_table.locator('select#ddlMonthFrom').select_option(str(ending_date.month))
                    await date_table.locator('select#ddlDateFrom').select_option(str(ending_date.day))
                    await date_table.locator('select#ddlYearTo').select_option(str(following_month.year))
                    await date_table.locator('select#ddlMonthTo').select_option(str(following_month.month))
                    await date_table.locator('select#ddlDateTo').select_option(str(last_day))

                    history_rows = page.locator('table#historyTable tbody tr')
                    await history_rows.first.wait_for(state='attached')
                    if await history_rows.count() == 1:
                        logger.info("Ending mockup no history records branch=%s ending_date=%s", branch_key, ending_date)
                        return []

                    await history_rows.last.dblclick()
                    await page.wait_for_selector('table#theGrid', timeout=10000)
                    payload: list[list[str | int]] = await page.evaluate(r"""() => {
                        const rows = Array.from(document.querySelectorAll('table#theGrid tbody tr'));
                        return rows.slice(1).map(row => {
                            const cells = row.querySelectorAll('td');
                            return [1, 2, 6, 9].filter(i => i < cells.length).map(i => {
                                const text = cells[i].innerText;
                                return text === '\u00a0' ? 0 : text;
                            });
                        });
                    }""")
                    return payload
                finally:
                    await context.close()

        async with async_playwright() as playwright:
            browser = await self._launch_browser(playwright)
            try:
                results = await asyncio.gather(
                    *(import_data(browser, key, url) for key, url in branch_webs.items()),
                    return_exceptions=True,
                )
            finally:
                await browser.close()

        imported, failures = {}, {}
        for branch_key, result in zip(branch_webs, results):
            if isinstance(result, Exception):
                logger.error("Ending mockup failed branch=%s", branch_key, exc_info=result)
                failures[branch_key] = f"{type(result).__name__}: {result}"
            elif isinstance(result, BaseException):
                raise result
            else:
                imported[branch_key] = result
                logger.info("Ending mockup completed branch=%s rows=%d", branch_key, len(result))
        return imported, failures

    async def import_order_template(self, max_concurrency: int = 4, template_types: list[str] | None = None
                                    ) -> tuple[dict[str, list[dict]], dict[str, str]]:
        """Scrape the POS order templates (all, or only `template_types`).

        Returns ({orderfrom: [{material_code, material_name, material_unit, pos_document_id, line_no}]},
        {orderfrom: error}) so templates that loaded can be saved even if another one failed.
        """
        current_dt = datetime.now(ZoneInfo("Asia/Bangkok")).date()
        
        ORDER_TEMPLATE_MAPPING = {
            'ck': {
                'document_type_id': 17,
                'normal': 12,
                'beverage': 31
            },
            'store': {
                'document_type_id': 17,
                'document_id': 17
            },
            'market': {
                'document_type_id': 39,
                'document_id': 13
            },
            'weekly': {
                'document_type_id': 1,
                'document_id': 26
            }
        }
        
        template_url = "http://203.150.199.46/promiseinventory7/Inventory/DocumentTemplate.aspx?&Action=2&LangID=2&StaffID=23&StaffRoleID=2&InvenID=1&headHQOrBranch=0&DocumentTypeID={}&DocumentID={}&DocumentShopID=1"
        
        sem = asyncio.Semaphore(max_concurrency)
        async def import_template(template_type, sem):
            async with sem:
                mapping = ORDER_TEMPLATE_MAPPING.get(template_type)
                if not mapping:
                    raise ValueError(f"Invalid template type: {template_type}")

                document_id_list = ([mapping[key] for key in ['normal', 'beverage']] if template_type == 'ck'
                                    else [mapping['document_id']])
                items = []
                page = await self.context.new_page()
                try:
                    for document_id in document_id_list:
                        await page.goto(template_url.format(mapping['document_type_id'], document_id))
                        rows = await page.evaluate("""() => {
                        const documentNumber = document.querySelector('input#txtTemplateCode').value;
                        const content = document.querySelector('div#responseText table tbody');
                        if (!content) return null;
                        
                        if (documentNumber === 'CK00010' || documentNumber === 'MK00001') {
                            indexArray = [2, 3, 6];
                        } else {
                            indexArray = [2, 3, 5];
                        }
                        const dataRows = Array.from(content.querySelectorAll('tr:not([id])')).map(row => {
                            return Array.from(row.querySelectorAll('td'))
                                .filter((cell, index) => indexArray.includes(index))
                                .map(cell => cell.innerText.trim())
                        });
                        return dataRows;
                    }""")
                        if rows is None:
                            raise RuntimeError(f"template table not found document_id={document_id}")
                        # Cells 2, 3, 5 are material code, name and unit.
                        start = len(items)
                        items.extend(
                            {'material_code': row[0], 'material_name': row[1], 'material_unit': row[2],
                            'pos_document_id': document_id, 'line_no': start + index + 1}
                            for index, row in enumerate(r for r in rows if len(r) >= 3 and r[0])
                        )
                finally:
                    await page.close()
                logger.info('Order template %s rows=%s documents=%s', template_type, len(items), document_id_list)
                return items
        
        logger.info(
            'Import Ordertemplate info from Synature date: %s',
            current_dt.isoformat(),
        )
        
        unknown = sorted(set(template_types or []) - ORDER_TEMPLATE_MAPPING.keys())
        if unknown:
            raise ValueError(f"Invalid template type: {', '.join(unknown)}")
        
        self.page = await self.login()
        
        template_types = [t for t in ORDER_TEMPLATE_MAPPING if not template_types or t in template_types]
        results = await asyncio.gather(
            *(import_template(template_type, sem) for template_type in template_types),
            return_exceptions=True,
        )
        
        templates, failures = {}, {}
        for template_type, result in zip(template_types, results):
            if isinstance(result, asyncio.CancelledError):
                raise result
            if isinstance(result, Exception):
                failures[template_type] = f"{type(result).__name__}: {result}"
            else:
                templates[template_type] = result
        return templates, failures

if __name__ == "__main__":
    imported, failures = asyncio.run(POSScraper().import_ending_mockup())
    for branch_key, rows in imported.items():
        for row in rows:
            print(branch_key, row)
    if failures:
        sys.exit(1)