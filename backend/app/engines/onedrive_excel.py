import requests as req
import pandas as pd
from dotenv import load_dotenv

load_dotenv()

import io
import logging
import xlrd
import os
import re
import sys
import dropbox
import requests
from typing import Optional, List
from contextlib import contextmanager
from msal import ConfidentialClientApplication
from datetime import datetime, timedelta, date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from openpyxl import load_workbook

# Support both app.* and repositories.* imports when this module is run directly.
for path in (Path(__file__).resolve().parents[1], Path(__file__).resolve().parents[2]):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from repositories.transaction_repository import TransactionRepository

EXCEL_EXTENSIONS = (".xls", ".xlsx")
PETTY_CASH_ROOT = "Operation/Operation/Have a Zeed/Documents/PettyCash"
PETTY_CASH_AREAS = (1, 2)
# OneDrive folder names are English; strftime("%B") would follow the server locale.
MONTH_FOLDERS = ("January", "February", "March", "April", "May", "June", "July",
                 "August", "September", "October", "November", "December")
logger = logging.getLogger(__name__)

EQUIPMENT_CATEGORIES = ("อุปกรณ์สำนักงาน", "อุปกรณ์บาร์น้ำ", "อุปกรณ์ครัว")
DELIVERY_KEYWORDS = ("foodpanda", "panda", "grab", "lineman", "line man", "wongnai", "วงใน")
INTERNET_KEYWORDS = ("อินเทอร์เน็ต", "อินเตอร์เน็ต", "เน็ต", "internet")


def expense_cost_group(item, category) -> str | None:
    """P&L group of a Dropbox expense row: a keyword group from the item, else the sheet category.

    Keywords are specific on purpose: 'เครดิต' alone also matches ธนาคารไทยเครดิต loan payments,
    'Line' matches LINE Official ads and 'โทรศัพท์' matches phone purchases."""
    item = "" if pd.isna(item) else str(item)
    category = "" if pd.isna(category) else str(category).strip()
    text = item.casefold()

    if "บัตรเครดิต" in item or "alipay" in text or "wechat" in text:
        return "บัตรเครดิต"
    if "แมลง" in item:
        return "ค่าบริการกำจัดแมลง"
    if "ค่าโฆษณา" in item or "ช็อคโก้" in item or "choco" in text:
        return "ค่าการตลาด"
    if any(equipment in category for equipment in EQUIPMENT_CATEGORIES):
        return "ค่าใช้จ่ายเบ็ดเตล็ด"
    if any(keyword in text for keyword in DELIVERY_KEYWORDS):
        return "Delivery"
    if any(keyword in text for keyword in INTERNET_KEYWORDS) or (
        category == "ค่าบริการ" and "โทรศัพท์" in item
    ):
        return "Internet"
    return category or None


def _xls_rows(sheet, datemode):
    def cell_value(cell):
        if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
            return None
        if cell.ctype == xlrd.XL_CELL_DATE:
            return xlrd.xldate_as_datetime(cell.value, datemode)
        if cell.ctype == xlrd.XL_CELL_BOOLEAN:
            return bool(cell.value)
        return cell.value

    return (tuple(cell_value(cell) for cell in row) for row in sheet.get_rows())


class DropBoxClient:
    """Download and read Dropbox reports in .xls and .xlsx formats."""

    def __init__(self, year: int = None, month: int = None):
        self.year = year or datetime.now().year
        self.month = month or datetime.now().month
        self.month_text = datetime(self.year, self.month, 1).strftime("%b")
        self.last_day_of_month = (datetime(self.year, self.month + 1, 1) - timedelta(days=1)).day if self.month != 12 else 31
        self.branchkey = TransactionRepository().execute_custom_query(
            "SELECT * FROM shopinfo WHERE opening_date <= '{}-{}-{}'".format(self.year, self.month, self.last_day_of_month), to_df=True)['branchkey']
        
        self.dbx = dropbox.Dropbox(
            oauth2_refresh_token=os.getenv("REFRESH_TOKEN"),
            app_key=os.getenv("APP_KEY"),
            app_secret=os.getenv("APP_SECRET"),
        )
        
        self.expense_folder_path = '/Have a Zeed/Zeed Finance'
        self.rental_folder_path = '/Have a Zeed/Zeed Finance/Z_MonLee/ส่งสำนักงานบัญชี/สรุปค่าเช่า/สรุปค่าเช่า'
        self.withholding_folder_path = '/Have a Zeed/Zeed Finance/Z_MonLee/ส่งสำนักงานบัญชี/รายงานWHT'
        
        self.expense_folder_name = {
            'CK': 1 ,
            'Icon Siam': 13,
            'Mercury': 6,
            'One BKK': 14,
            'Rama 9': 3,
            'Siam Discovery': 12,
            'Silom Complex': 11,
            'T21 R3': 10,
            'Terminal 21': 7,
            'All Seasons': 5
        }
        
        branchkeys = set(self.branchkey.dropna().astype(str))
        self.expense_folder_name_excluded = {
            branch: key
            for branch, key in self.expense_folder_name.items()
            if str(key) not in branchkeys and str(key) != '1'
        }
        self.expense_item_exclusion_conditions = ['One', 'วัน แบงค็อก']
        
        self.expense_folder_name = {
            branch: key
            for branch, key in self.expense_folder_name.items()
            if str(key) in branchkeys or str(key) == '1'
        }

        self.branches_dict = {
            'คิทเช่น': {
                '000': '1',
                '001': '7',
                '002': '6',
                '004': '3',
                '005': '5',
            },
            'คูซีน': {
                '000': '1',
                '001': '10',
                '002': '11',
                '003': '12',
                '004': '13',
                '005': '14'
            }
        }
    
    def list_entries(self, path, recursive=False):
        result = self.dbx.files_list_folder(path, recursive=recursive)
        while True:
            yield from result.entries
            if not result.has_more:
                break
            result = self.dbx.files_list_folder_continue(result.cursor)

    @contextmanager
    def _excel_sheets(self, file):
        extension = Path(file.name).suffix.lower()
        if extension not in EXCEL_EXTENSIONS:
            raise ValueError(f"Unsupported Excel extension: {file.name}")

        _, response = self.dbx.files_download(file.path_lower)
        with response as downloaded:
            content = downloaded.content

        if extension == ".xls":
            with xlrd.open_workbook(file_contents=content) as workbook:
                yield ((sheet.name, _xls_rows(sheet, workbook.datemode)) for sheet in workbook.sheets())
        else:
            workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
            try:
                yield ((sheet.title, sheet.iter_rows(values_only=True)) for sheet in workbook.worksheets)
            finally:
                workbook.close()
    
    def get_expense_folder_file(self):
        all_files = []
        for file_name in self.expense_folder_name.keys():
            files = self.dbx.files_list_folder(f"{self.expense_folder_path}/{file_name}").entries
            all_files.extend(
                f for f in files
                if isinstance(f, dropbox.files.FileMetadata)
                and f.name.lower().endswith(EXCEL_EXTENSIONS)
                and str(self.year) in f.name and 'Financial' in f.name
            )
            
        return all_files

    @staticmethod
    def _filter_column_by_conditions(dataframe, column, conditions):
        normalized_conditions = {
            re.sub(r"\s+", "", str(condition)).casefold()
            for condition in conditions
            if str(condition).strip()
        }
        if not normalized_conditions:
            return dataframe.copy()

        pattern = "|".join(
            re.escape(condition)
            for condition in sorted(normalized_conditions, key=len, reverse=True)
        )
        normalized_items = (
            dataframe[column]
            .astype("string")
            .fillna("")
            .str.replace(r"\s+", "", regex=True)
            .str.casefold()
        )
        matches = normalized_items.str.contains(pattern, na=False, regex=True)
        return dataframe.loc[~matches].copy()
    
    def get_withholding_folder_file(self, month: int = None):
        if month:
            self.month = month
            self.month_text = datetime(self.year, self.month, 1).strftime("%b")
        target_folder_name = str(self.year+543)
        parent_excel_files = []
        target_folder = []
        
        for entry in self.list_entries(self.withholding_folder_path):
            if (
                isinstance(entry, dropbox.files.FolderMetadata)
                and (entry.name.casefold() == target_folder_name.casefold() or 'สรุปใบหัก' in entry.name.casefold())):
                target_folder.append(entry)
            elif (
                isinstance(entry, dropbox.files.FileMetadata)
                and entry.name.lower().endswith(EXCEL_EXTENSIONS) and 'สรุปใบหัก' in entry.name.lower()
            ):
                parent_excel_files.append(entry)
        
        if target_folder:
            # พบโฟลเดอร์: ใช้ไฟล์ Excel ในโฟลเดอร์นั้นและโฟลเดอร์ย่อย
            selected_files = []
            for folder in target_folder:
                selected_files.extend(
                    entry for entry in self.list_entries(folder.path_lower, recursive=True)
                    if isinstance(entry, dropbox.files.FileMetadata)
                    and entry.name.lower().endswith(EXCEL_EXTENSIONS) and 'สรุปใบหัก' in entry.name.lower()
                    and str(self.year+543)[-2:] in entry.name and self.month_text in entry.name
                )
        else:
            # ไม่พบโฟลเดอร์: ใช้ไฟล์ Excel ในโฟลเดอร์แม่
            selected_files = parent_excel_files
            
        return selected_files
    
    def get_rental_folder_file(self):
        target_folder_name = str(self.year + 543)
        parent_excel_files = []
        target_folder = None

        def is_rental_file(entry):
            return (
                isinstance(entry, dropbox.files.FileMetadata)
                and entry.name.lower().endswith(".xlsx")
                and 'สรุปค่าเช่าร้าน' in entry.name
                and re.search(rf"(?<!\d){target_folder_name}(?!\d)", entry.name)
                and any(company in entry.name for company in ('คิทเช่น', 'คูซีน'))
            )

        for entry in self.list_entries(self.rental_folder_path):
            if (
                isinstance(entry, dropbox.files.FolderMetadata)
                and entry.name == target_folder_name
            ):
                target_folder = entry
            elif is_rental_file(entry):
                parent_excel_files.append(entry)

        if target_folder:
            return (
                entry for entry in self.list_entries(target_folder.path_lower, recursive=True)
                if is_rental_file(entry)
            )
        return iter(parent_excel_files)

    def gathering_expenses_datas(self, export: bool = True):
        files = self.get_expense_folder_file()
        datas = {file.name: [] for file in files}
        central_rows = []
        
        for file in files:
            # ใช้ชื่อโฟลเดอร์แม่หา branchkey เพราะชื่อไฟล์อาจไม่ตรงกับคีย์ (เช่น โฟลเดอร์ One BKK แต่ไฟล์ชื่อ One Bangkok)
            branch_folder = file.path_lower.rsplit('/', 2)[-2]
            branch_keys = [
                value for key, value in self.expense_folder_name.items()
                if key.lower() == branch_folder
            ]
            with self._excel_sheets(file) as sheets:
                branches_rows = []
                for sheet_name, rows in sheets:
                    if self.month_text in sheet_name:
                        for row in rows:
                            if len(row) <= 13: # ข้ามแถวที่มีคอลัมน์ไม่ครบ 14 คอลัมน์
                                continue
                            cells_value = tuple("" if cell is None else cell for cell in row)
                            if len(cells_value) == 14:
                                cells_value += ("",)
                                
                            if any(word in str(cells_value[1]) for word in ("ปะปา", "ประปา")):
                                continue
                            
                            #แยกก่อนว่าเป้นของครัวกลางหรือสาขา
                            cell_value = cells_value[2] # ตรวจสอบค่าในคอลัมน์ L (ครัวกลาง)
                            if cell_value is None or (isinstance(cell_value, str) and not cell_value.strip()):
                                continue
                            
                            if any(keyword in cells_value for keyword in ['วัตถุดิบอาหาร', 'วัตถุดิบเครื่องดื่ม', 'วัตถุดิบขนมหวาน', 'อุปกรณ์บาร์น้ำ', 'วัสดุสิ้นเปลือง', 'หัก ณ ที่จ่าย']) and cells_value[1] != 'น้ำแข็ง':
                                continue
                            
                            if cells_value[11] is not None and cells_value[11] != '':
                                if cells_value[13] is None or (isinstance(cells_value[13], str) and not cells_value[13].strip()):
                                    data = [cells_value[i] for i in [0, 1, 2, 11, 14]]
                                    central_rows.append(data)
                                    continue
                            
                            if cells_value[12] is not None and cells_value[12] != '':
                                if cells_value[13] is None or (isinstance(cells_value[13], str) and not cells_value[13].strip()):
                                    data = [cells_value[i] for i in [0, 1, 2, 12, 14]]
                                    central_rows.append(data)
                                    continue
                                
                            cell_value = cells_value[13] # ตรวจสอบค่าในคอลัมน์ N (ค่าใช้จ่าย)
                            if cell_value is None or (isinstance(cell_value, str) and not cell_value.strip()):
                                continue
                            if isinstance(cell_value, (int, float)) and cell_value == 0:
                                continue
                            
                            cell_value = cells_value[1] #เอาแถวที่มีค่าเช่าออกและค่าน้ำปะปาออก
                            if cell_value is None or 'ค่าเช่า' in cell_value:
                                continue
                            
                            if any(keyword in cells_value[2] for keyword in ['วัตถุดิบอาหาร', 'วัตถุดิบเครื่องดื่ม', 'วัตถุดิบขนมหวาน', 'อุปกรณ์บาร์น้ำ', 'วัสดุสิ้นเปลือง']) and cells_value[1] != 'น้ำแข็ง':
                                continue
                            
                            #  0 is Date
                            #  1 is Item
                            #  2 is Category
                            #  13 is Expense
                            #  14 is VAT
                            
                            d = [cells_value[i] for i in [0, 1, 2, 13, 14]] + branch_keys
                            branches_rows.append(d)
                            
                        datas[file.name] = branches_rows[:-1] #ไม่เอาแถวสุดท้าย
                        
        #pandas dataframe
        # A month without a file or sheet yet (e.g. early in the month) gives no rows instead of an error.
        branch_frames = [
            pd.DataFrame(data=value[1:], columns=value[0][:-1] + ['branchkey']) for value in datas.values() if value
        ]
        branch_result_df = pd.concat(branch_frames, ignore_index=True) if branch_frames else pd.DataFrame(
            columns=['Date', 'Items', 'Category', 'Expenses', 'Vat', 'branchkey'])
        central_result_df = pd.DataFrame(central_rows, columns= ['Date', 'Items', 'Category', 'Expenses', 'Vat'])
        
        for dataframe in (branch_result_df, central_result_df):
            dataframe['Date'] = pd.to_datetime(dataframe['Date'].map(
                lambda value: pd.to_datetime(value, unit='D', origin='1899-12-30')
                if isinstance(value, (int, float)) else value
            ))
        
        branch_result_df.astype(
            {
                'Items': 'string',
                'Category': 'string',
                'Expenses': 'float',
                'Vat': 'string',
                'branchkey': 'string',
            }
        )
        
        central_result_df.astype(
            {
                'Items': 'string',
                'Category': 'string',
                'Expenses': 'float',
                'Vat': 'string'
            }
        )
        
        if datetime(self.year, self.month, self.last_day_of_month) < datetime(2026, 11, 7):
            #เอาข้อมูลของสาขาที่ไม่ควรมีออกจาก branch_result_df
            exclusion_conditions = [
                *self.expense_folder_name_excluded,
                *self.expense_item_exclusion_conditions,
            ]
            branch_result_df = self._filter_column_by_conditions(
                branch_result_df, "Items", exclusion_conditions
            )
            central_result_df = self._filter_column_by_conditions(
                central_result_df, "Items", exclusion_conditions
            )
        
        category_exclusion_conditions = [
            'ตกแต่งร้าน',
            'เงินเดือน ค่าจ้าง',
            'ค่าเช่า',
            'เงินกู้ธนาคาร',
        ]
        
        central_result_df = central_result_df[central_result_df['Vat'] != '']
        central_result_df['Expenses'] = central_result_df['Expenses'].apply(lambda x: abs(x))
        
        branch_result_df = branch_result_df[
            (branch_result_df['Expenses'] > 0) & 
            (~branch_result_df['Items'].str.contains('Grab', na=False))
        ]
        
        #Merge branch and central result dataframes to find duplicates datas
        merged_df = pd.merge(
            branch_result_df,
            central_result_df,
            on=['Date', 'Expenses'],
            how='right',
            indicator=True
        )
        
        merged_df = merged_df[merged_df['_merge'] == 'right_only']
        merged_df = merged_df.loc[:, ['Date', 'Items_y', 'Category_y', 'Expenses', 'Vat_y']]
        merged_df.rename(columns={'Items_y': 'Items', 'Category_y': 'Category', 'Vat_y': 'Vat'}, inplace=True)
        merged_df['branchkey'] = self.expense_folder_name['CK']
        
        result_df = pd.concat([branch_result_df, merged_df])
        result_df = self._filter_column_by_conditions(
            result_df, "Category", category_exclusion_conditions
        )
        
        result_df.drop_duplicates(subset=['Date', 'Items', 'Category', 'Expenses', 'Vat'], inplace=True)
        result_df['cost_group'] = [
            expense_cost_group(item, category)
            for item, category in zip(result_df['Items'], result_df['Category'])
        ]
        
        if export:
            result_df.to_excel(f'result_{self.year}_{self.month}.xlsx', index=False)
        
        return result_df
    
    def gathering_rental_datas(self) -> dict[str, pd.DataFrame]:
        """Return non-null rental values in long format, keyed by worksheet name."""
        item_to_group = {
            'ค่าเช่า': 'ค่าเช่า',
            'ค่าบริการส่วนกลาง': 'ค่าเช่า',
            'ค่าบริการสาธารณูปโภค': 'ค่าเช่า',
            'ค่าน้ำประปา': 'ค่าน้ำ',
            'ค่าไฟฟ้า': 'ค่าไฟ',
            'ค่าแก๊ส': 'ค่าแก๊ส',
            'ค่าบริการล้างระบบปรับอากาศ': 'ค่าเช่า',
            'ค่าซ่อมแซมบำรุงรักษา': 'ค่าซ่อมแซมบำรุง',
            'ค่าเบี้ยประกันภัย': 'ค่าเช่า',
            'อากรแสตมป์': 'ค่าเช่า',
            'ภาษีที่ดิน': 'ค่าเช่า',
            'ค่าบริการดูดควัน': 'ค่าเช่า',
            'ค่าปรับจ่ายเกินกำหนด': 'ค่าเช่า',
            'ค่าเบี้ยประกัน': 'ค่าเช่า',
            'ภาษีที่ดินและสิ่งปลูกสร้าง': 'ค่าเช่า',
            'ค่าประกันภัย': 'ค่าเช่า',
            'เงินประกันค่าบริการ': 'ค่าเช่า',
            'เงินประกันค่าเช่าสำนักงาน': 'ค่าเช่า',
            'ค่าปรับ': 'ค่าเช่า',
            'ค่าเบี้ยปรับล่าช้า': 'ค่าเช่า',
            'ค่าใช้จ่ายเบ็ดเตล็ด': 'ค่าเช่า',
            'ค่าบริการน้ำเย็น': 'ค่าเช่า',
            'ค่าเช่าเครื่องล้างจาน': 'ค่าเช่าเครื่องล้างจาน',
            'ส่วนลดค่าเช่า': 'ค่าเช่า',
            'ส่วนลดค่าบริการสาธารณูปโภค': 'ค่าเช่า',
            'ส่วนลดค่าบริการส่วนกลาง': 'ค่าเช่า',
            'ส่วนลดค่าสาธารณูปโภค': 'ค่าเช่า',
            'ส่วนลดค่าน้ำประปา': 'ค่าน้ำ',
            'ส่วนลดค่าไฟฟ้า': 'ค่าไฟ',
            'ส่วนลดค่าแก๊ส': 'ค่าแก๊ส',
            'ส่วนลดค่าบริการล้างระบบปรับอากาศ': 'ค่าเช่า',
            'ส่วนลดค่าซ่อมแซมบำรุงรักษา': 'ค่าซ่อมแซมบำรุง',
            'ส่วนลดค่าเบี้ยประกันภัย': 'ค่าเช่า',
            'ส่วนลดอากรแสตมป์': 'ค่าเช่า',
            'ส่วนลดภาษีที่ดิน': 'ค่าเช่า',
            'ส่วนลดค่าบริการดูดควัน': 'ค่าเช่า',
            'ส่วนลดค่าปรับจ่ายเกินกำหนด': 'ค่าเช่า',
            'ส่วนลดค่าเบี้ยประกัน': 'ค่าเช่า',
            'ส่วนลดภาษีที่ดินและสิ่งปลูกสร้าง': 'ค่าเช่า',
            'ส่วนลดค่าประกันภัย': 'ค่าเช่า',
            'ส่วนลดเงินประกันค่าบริการ': 'ค่าเช่า',
            'ส่วนลดเงินประกันค่าเช่าสำนักงาน': 'ค่าเช่า',
            'ส่วนลดค่าปรับ': 'ค่าเช่า',
            'ส่วนลดค่าเบี้ยปรับล่าช้า': 'ค่าเช่า',
            'ส่วนลดค่าใช้จ่ายเบ็ดเตล็ด': 'ค่าเช่า',
            'ส่วนลดค่าบริการน้ำเย็น': 'ค่าเช่า',
            'ส่วนลดค่าเช่าเครื่องล้างจาน': 'ค่าเช่าเครื่องล้างจาน',
        }
        
        def label(value):
            return value.strip() if isinstance(value, str) else value

        reports = []
        for file in self.get_rental_folder_file():
            with self._excel_sheets(file) as sheets:
                for sheet_name, rows in sheets:
                    source = f"{file.name} / {sheet_name}"
                    for _ in range(3):
                        next(rows, None)
                    header = tuple(map(label, next(rows, ())))
                    try:
                        end = header.index("รวมเป็นเงิน", 2)
                    except ValueError as exc:
                        raise ValueError(f"{source}: ไม่พบหัวคอลัมน์ 'รวมเป็นเงิน' ในแถวที่ 4 หลังคอลัมน์ B") from exc

                    data = []
                    for row in rows:
                        if row and label(row[0]) == "รวมทั้งปี":
                            break
                        data.append(row[:end])
                    else:
                        raise ValueError(f"{source}: ไม่พบแถว 'รวมทั้งปี' ในคอลัมน์ A")

                    table = pd.DataFrame(data, columns=["Date", *header[1:end]])
                    table["Date"] = table["Date"].ffill()
                    table["Branch"] = sheet_name
                    cleaned = table.melt(
                        id_vars=["Date", "Branch"], var_name="Items", value_name="Values"
                    ).dropna(subset=["Values"])
                    reports.append(cleaned.query("Values != '-' & Values != 0"))

        if not reports:
            logger.warning("No rental .xlsx reports found for Buddhist year %s", self.year + 543)
        
        output = pd.concat(reports, ignore_index=True) if reports else pd.DataFrame(
            columns=["Date", "Branch", "Items", "Values"]
        )
        
        #grouping cost group and found some cost that dont have a date so I seperate it as a different df
        output['group'] = output['Items'].map(lambda item: item_to_group.get(item, item))
        no_date = output[output['Date'].isna()].copy()
        output = output[output['Date'].notna()].copy()
        
        return output
    
    def gathering_withholding_datas(self, month: int = None):
        def branch_code_generator(file_name, prefix):
            branch_datas = self.branches_dict[file_name]
            for key, value in branch_datas.items():
                if key == (prefix):
                    return value
            return None
            
        if month:
            self.month = month
            self.month_text = datetime(self.year, self.month, 1).strftime("%b")
        files = self.get_withholding_folder_file(month=self.month)
        sheet_name = f'{self.month_text} {str(self.year+543)[-2:]}'
        pd_dict = []
        for file in files:
            file_name = 'คิทเช่น' if  'คิทเช่น' in file.name else 'คูซีน'
            with self._excel_sheets(file) as sheets:
                # normalize: ตัด space หัว-ท้าย, ยุบ space ซ้ำ, ไม่สน case
                normalize = lambda name: " ".join(name.split()).casefold()
                rows = next(
                    (rows for name, rows in sheets if normalize(name) == normalize(sheet_name)),
                    None,
                )
                if rows is None:
                    continue

                header = []
                data_rows = []
                for row in rows:
                    if len(row) <= 3 or row[3] is None:
                        continue

                    if not header and 'ผู้ถูกหักภาษี ณ ที่จ่าย' in row:
                        header = [cell for cell in row if cell is not None]
                        continue

                    values = [cell for cell in row if cell is not None]
                    values = values if len(values) <= 6 else values[:-1]
                    if len(values) != 6:
                        values.insert(0, None)
                        values.insert(1, None)
                    data_rows.append(values if len(values) == 6 else values[:-1])

            df = pd.DataFrame(data_rows, columns= ['no', 'description', 'payment_type', 'date', 'amount', 'wht'])
            df = df[df['no'] != 'เลขที่ใบหัก ณ ที่จ่าย']
            df.reset_index(drop=True, inplace=True)

            mask = df['no'].isna()
            df.loc[mask, ['no', 'description']] =df[['no', 'description']].ffill()
            df['branchkey'] = df['no'].apply(lambda x: branch_code_generator(file_name, str(x[:3])))

            pd_dict.append((file_name, df))
        if not pd_dict:
            return pd.DataFrame(columns=['no', 'description', 'payment_type', 'date', 'amount', 'wht', 'branchkey'])
        result_df = pd.concat([df for _, df in pd_dict], ignore_index=True)
        
        return result_df
    
    def complete_expense_data(self, expense_files: pd.DataFrame, withholding_files: pd.DataFrame):
        """Adjust Expenses for a unique withholding match on date, branch and item text."""
        def gregorian_day(value):
            if pd.isna(value):
                return pd.NaT
            text = str(value).strip()
            if re.match(r"^\d{4}[-/]", text) and int(text[:4]) > 2500:
                text = f"{int(text[:4]) - 543}{text[4:]}"
            return pd.Timestamp(text).normalize()

        def branch_keys(frame):
            return frame['branchkey'].astype('string').str.strip().str.replace(
                r"^(\d+)\.0+$", r"\1", regex=True
            )

        result = expense_files.copy()
        if withholding_files.empty or expense_files.empty:
            return result

        withholding = withholding_files.copy()
        withholding['date'] = withholding['date'].map(gregorian_day)
        groups = withholding.groupby([withholding['date'], branch_keys(withholding)])
        amounts = result['Expenses'].tolist()

        for position, (day, branch, item) in enumerate(zip(
            result['Date'].map(gregorian_day), branch_keys(result), result['Items']
        )):
            if pd.isna(day) or pd.isna(branch) or not branch or not isinstance(item, str):
                continue
            key = (day, branch)
            if key not in groups.indices:
                continue

            candidates = groups.get_group(key)
            matches = [
                wht for description, wht in zip(candidates['description'], candidates['wht'])
                if isinstance(description, str) and description.strip() and description.strip() in item
            ]
            if len(matches) > 1:
                logger.warning(
                    "Multiple withholding matches for expense row %s (date=%s, branchkey=%s); amount unchanged",
                    position + 1, day.date(), branch,
                )
                continue
            if not matches:
                continue

            try:
                wht = Decimal(str(matches[0]))
                expense = Decimal(str(amounts[position]))
            except InvalidOperation as exc:
                raise ValueError(f"Invalid expense or withholding amount for expense row {position + 1}") from exc
            if not wht.is_finite() or not expense.is_finite():
                raise ValueError(f"Invalid expense or withholding amount for expense row {position + 1}")
            coupon = Decimal("3") if "cashcoupon" in item.casefold() or "fooddeal" in item.casefold() else Decimal("0")
            net = expense - coupon - wht * Decimal("1.07") + wht + coupon
            amounts[position] = float(net.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

        result['Expenses'] = amounts #result คือ ไฟล์สุดท้ายหลังดึงแล้วครับ
        return result
    
class OneDriveClient:
    def __init__(self, year: int = None):
        self.year = year or datetime.now().year
        self.app = ConfidentialClientApplication(
            client_id=os.getenv("ONEDRIVE_CLIENT_ID"),
            client_credential=os.getenv("ONEDRIVE_CLIENT_SECRET"),
            authority=f"https://login.microsoftonline.com/{os.getenv('ONEDRIVE_TENANT_ID')}"
            )
        
    def get_token(self):
        return self.app.acquire_token_for_client(
            scopes=["https://graph.microsoft.com/.default"]
        )
        
    def _download_excel_from_root_path(self, drive_path: str) -> Optional[bytes]:
        response = requests.get(
            f'https://graph.microsoft.com/v1.0/users/{os.getenv("ONEDRIVE_USER_ID")}/drive/root:/{drive_path}:/content',
            headers={"Authorization": f"Bearer {self.get_token()['access_token']}"},
            timeout=120,
        )

        if response.status_code != 200:
            print(f"Error downloading file from OneDrive: {response.status_code}")
            return None

        content_type = response.headers.get('Content-Type', '')
        if 'html' in content_type.lower() or 'json' in content_type.lower():
            print(f"Invalid file content type from OneDrive: {content_type}")
            return None

        if not response.content.startswith(b'PK'):
            print('Invalid Excel file payload (not a valid .xlsx/zip stream).')
            return None

        return response.content
    
    def _list_files_from_root_path(self, drive_path: str) -> list[str]:
        response = requests.get(
            f'https://graph.microsoft.com/v1.0/users/{os.getenv("ONEDRIVE_USER_ID")}/drive/root:/{drive_path}:/children',
            headers={"Authorization": f"Bearer {self.get_token()['access_token']}"}
        )
        if response.status_code != 200:
            print(f"Error listing files from OneDrive: {response.status_code}")
            return []
        return [
            item["name"]
            for item in response.json().get("value", [])
            if item.get("file") is not None
        ]
    
    def gathering_salary_datas(self) -> Optional[pd.DataFrame]:
        """Return salary, annual bonus, and SV deduction rows by branch."""
        month_numbers = {datetime(2000, month, 1).strftime("%b"): month for month in range(1, 13)}
        columns = ["branch", "year", "month", "service", "values", "type"]

        def _monthly_rows(df: pd.DataFrame, row_type: str) -> list[dict]:
            rows = []
            month_columns = {}
            for values in df.itertuples(index=False, name=None):
                labels = [str(value).strip() if pd.notna(value) else "" for value in values]
                header_months = {
                    month_numbers[label]: position
                    for position, label in enumerate(labels)
                    if label in month_numbers
                }
                if header_months:
                    month_columns = {
                        month: (position, labels.index(f"{label}_SV") if f"{label}_SV" in labels else None)
                        for label, month in month_numbers.items()
                        if (position := header_months.get(month)) is not None
                    }
                    continue
                if not month_columns or not labels[0]:
                    continue

                for month, (salary_column, service_column) in month_columns.items():
                    rows.append({
                        "branch": labels[0],
                        "year": self.year,
                        "month": month,
                        "service": values[service_column] if service_column is not None else None,
                        "values": values[salary_column],
                        "type": row_type,
                    })
            return rows

        def _bonus_rows(df: pd.DataFrame) -> list[dict]:
            return [
                {"branch": str(branch).strip(), "year": self.year, "month": None,
                "service": None, "values": amount, "type": "bonus"}
                for branch, amount in df.itertuples(index=False, name=None)
                if pd.notna(branch) and str(branch).strip()
            ]

        def _cleaning_data(df: pd.DataFrame) -> pd.DataFrame:
            rows = [
                *_monthly_rows(df.iloc[:, 0:13], "salary"),
                *(_bonus_rows(df.iloc[:, 14:16]) if df.shape[1] > 15 else []),
                *_monthly_rows(df.iloc[:, 17:30], "other"),
            ]
            result = pd.DataFrame(rows, columns=columns)
            result[["service", "values"]] = result[["service", "values"]].apply(pd.to_numeric, errors="coerce")
            result["month"] = result["month"].astype("Int64")
            return result.dropna(subset=["service", "values"], how="all").reset_index(drop=True)
        
        file_path = f"Human Resource/ตารางข้อมูลเงินเดือนรวม.xlsx"
        content = self._download_excel_from_root_path(file_path)
        if content is None:
            logging.error("Failed to download salary data from OneDrive.")
            return None

        else:
            sheets = pd.read_excel(io.BytesIO(content), sheet_name=None, header=None)
            sheet_name = str(self.year)
            if sheet_name not in sheets:
                if len(sheets) != 1:
                    raise ValueError(
                        f"Salary workbook must contain sheet '{sheet_name}' or exactly one sheet; found {list(sheets)}"
                    )
                sheet_name = next(iter(sheets))
            return _cleaning_data(sheets[sheet_name])
    
    def gathering_branch_expense_datas(self) -> Optional[pd.DataFrame]:
        """Return branch expenses as rows of (branch, year, month, type, values).

        Up to 2026 the workbook has one sheet per month named like 'Jan26'; each sheet has a header row of
        branch codes and one row per expense type (column A). From 2027 sheets are named 'Jan'... and are
        transposed: a header row of expense types and one row per branch. Other sheets (e.g. 'Sheet1') are skipped."""
        month_numbers = {datetime(2000, month, 1).strftime("%b").casefold(): month for month in range(1, 13)}
        columns = ["branch", "year", "month", "type", "values"]

        def _sheet_rows(sheet_df: pd.DataFrame, month: int) -> list[dict]:
            header_index = next((index for index, row in sheet_df.iterrows() if row.iloc[1:].notna().any()), None)
            if header_index is None:
                return []
            branches = {
                position: str(value).strip()
                for position, value in enumerate(sheet_df.loc[header_index])
                if position > 0 and pd.notna(value) and str(value).strip()
            }
            rows = []
            for values in sheet_df.loc[header_index + 1:].itertuples(index=False, name=None):
                if pd.isna(values[0]) or not str(values[0]).strip():
                    continue
                for position, branch in branches.items():
                    rows.append({"branch": branch, "year": self.year, "month": month,
                                 "type": str(values[0]).strip(), "values": values[position]})
            return rows

        def _cleaning_data(sheets: dict[str, pd.DataFrame]) -> pd.DataFrame:
            rows = []
            for sheet_name, sheet_df in sheets.items():
                month = month_numbers.get(str(sheet_name).strip()[:3].casefold())
                if month is None:
                    logging.info("Skipping non-month sheet %r in branch expense workbook", sheet_name)
                    continue
                if self.year > 2026:
                    # From 2027 branches are rows (column A) and expense types are columns, the reverse of before.
                    sheet_df = sheet_df.T.reset_index(drop=True)
                    sheet_df.columns = range(sheet_df.shape[1])
                rows.extend(_sheet_rows(sheet_df, month))
            result = pd.DataFrame(rows, columns=columns)
            result["values"] = pd.to_numeric(
                result["values"].map(lambda value: value.replace(",", "").strip() if isinstance(value, str) else value),
                errors="coerce")
            result["month"] = result["month"].astype("Int64")
            return result.dropna(subset=["values"]).reset_index(drop=True)

        file_path = f"Operation/Operation/Have a Zeed/Documents/Branch/ค่าใช้จ่ายประจำเดือนของสาขา_{self.year}.xlsx"
        content = self._download_excel_from_root_path(file_path)
        if content is None:
            logging.error("Failed to download branch expense data from OneDrive.")
            return None

        return _cleaning_data(pd.read_excel(io.BytesIO(content), sheet_name=None, header=None))

    @staticmethod
    def _petty_cash_date(value, period: Optional[tuple[int, int]] = None) -> Optional[date]:
        """Normalize a hand-entered petty cash date, or return None if it cannot be trusted.

        Accepts Excel dates and 'd/m/y' text with Buddhist (2569), two-digit (69 or 26) years, including
        Excel's reading of a typed two-digit Buddhist year as 19xx. With period=(year, month) the date must
        fall between the first day of the previous month and the end of that month; a date outside it is
        accepted with day and month swapped when that lands inside it."""
        if isinstance(value, datetime):
            day, month, year = value.day, value.month, value.year
        elif isinstance(value, date):
            day, month, year = value.day, value.month, value.year
        elif isinstance(value, str) and (
            match := re.fullmatch(r"\s*(\d{1,2})\s*/\s*(\d{1,2})\s*/\s*(\d{2}|\d{4})\s*", value)
        ):
            day, month, year = map(int, match.groups())
        else:
            return None

        if year < 100:
            year += 2500 if year >= 60 else 2000
        elif 1960 <= year < 2000:
            year += 600
        if year >= 2400:
            year -= 543

        def build(day: int, month: int) -> Optional[date]:
            try:
                return date(year, month, day)
            except ValueError:
                return None

        result = build(day, month)
        if period is None:
            return result
        start = (pd.Timestamp(*period, 1) - pd.offsets.MonthBegin(1)).date()
        end = (pd.Timestamp(*period, 1) + pd.offsets.MonthEnd(0)).date()
        for candidate in (result, build(month, day)):
            if candidate is not None and start <= candidate <= end:
                return candidate
        return None

    @staticmethod
    def petty_cash_branch(file_name: str) -> str:
        return re.sub(r"^PettyCash_", "", Path(file_name).stem, flags=re.IGNORECASE)

    @staticmethod
    def _clean_petty_cash(content: bytes, file_name: str, period: Optional[tuple[int, int]] = None,
                          issues: Optional[list] = None, include_source: bool = False) -> pd.DataFrame:
        """Return one net amount per petty cash item and Thai expense category.

        Each sheet repeats a form whose Thai header row starts with 'วันที่' and whose items end at the
        'ยอดใช้จ่ายทั้งหมด' row (or the signature line when that row is missing). A blank date means the
        same date as the previous item on that form; an untrustworthy date also uses it and is logged.
        A discount on a row with several categories is split in proportion to their amounts, and a
        discount without any category amount is kept as a negative 'ส่วนลด' row.

        issues, when given, receives dicts (severity 'error' or 'notice', sheet, row, value, reason):
        errors are rows that cannot be trusted; notices are dates whose day and month were swapped.
        include_source adds the sheet and row number of every item."""
        categories = ["อาหาร", "เครื่องดื่ม", "ขนมหวาน", "ค่ารถ", "อื่น"]
        branch = OneDriveClient.petty_cash_branch(file_name)

        def amount(value) -> Decimal:
            if pd.isna(value) or (isinstance(value, str) and not value.strip()):
                return Decimal("0")
            return Decimal(str(value).replace(",", "").strip())

        def report(severity: str, sheet_name, row_number: int, value, reason: str) -> None:
            if issues is not None:
                issues.append({"severity": severity, "sheet": str(sheet_name), "row": row_number,
                               "value": "" if value is None else str(value), "reason": reason})

        rows = []
        for sheet_name, sheet in pd.read_excel(io.BytesIO(content), sheet_name=None, header=None).items():
            columns = None
            for row_number, values in enumerate(sheet.itertuples(index=False, name=None), start=1):
                first = str(values[0]).strip() if pd.notna(values[0]) else ""
                if first == "วันที่":
                    labels = [str(value).strip() if pd.notna(value) else "" for value in values]
                    missing = [label for label in ["รายละเอียด", *categories, "ส่วนลด", "รวม"] if label not in labels]
                    if missing:
                        raise ValueError(f"{file_name} sheet {sheet_name} row {row_number}: missing columns {missing}")
                    columns = {
                        label: labels.index(label)
                        for label in ["วันที่", "รายละเอียด", *categories, "ส่วนลด", "รวม"]
                    }
                    current_date = None
                    continue
                if columns is None or first == "Date":
                    continue
                # Some forms omit the 'ยอดใช้จ่ายทั้งหมด' label; their subtotal row has no date, item or row total.
                is_unlabelled_total = all(
                    pd.isna(values[columns[label]]) for label in ("วันที่", "รายละเอียด", "รวม")
                ) and any(not pd.isna(values[columns[category]]) for category in categories)
                if first.startswith(("ยอดใช้จ่ายทั้งหมด", "ข้าพเจ้า")) or is_unlabelled_total:
                    columns = None
                    continue

                raw_date = values[columns["วันที่"]]
                date_reported = False
                if pd.notna(raw_date) and not (isinstance(raw_date, str) and not raw_date.strip()):
                    parsed = OneDriveClient._petty_cash_date(raw_date, period)
                    if parsed is None:
                        logger.warning(
                            "%s sheet %s row %s: invalid date %r; using previous date %s",
                            file_name, sheet_name, row_number, raw_date, current_date,
                        )
                        report("error", sheet_name, row_number, raw_date, "วันที่ไม่ถูกต้อง")
                        date_reported = True
                    else:
                        if parsed != OneDriveClient._petty_cash_date(raw_date):
                            report("notice", sheet_name, row_number, raw_date,
                                   f"สลับวัน/เดือนเป็น {parsed:%d/%m/%Y}")
                        current_date = pd.Timestamp(parsed)
                try:
                    amounts = {category: amount(values[columns[category]]) for category in categories}
                    discount = amount(values[columns["ส่วนลด"]])
                except InvalidOperation:
                    logger.warning("%s sheet %s row %s: invalid amount; row skipped", file_name, sheet_name, row_number)
                    bad = [values[columns[label]] for label in [*categories, "ส่วนลด"]
                           if isinstance(values[columns[label]], str) and values[columns[label]].strip()]
                    report("error", sheet_name, row_number, ", ".join(map(str, bad)), "ยอดเงินไม่ใช่ตัวเลข")
                    continue
                used = [category for category, value in amounts.items() if value]
                if not used and not discount:
                    continue
                gross = sum((amounts[category] for category in used), Decimal("0"))
                total_cell = values[columns["รวม"]]
                try:
                    row_total = None if pd.isna(total_cell) or str(total_cell).strip() == "" else amount(total_cell)
                except InvalidOperation:
                    row_total = None
                if row_total is not None and abs(gross - discount - row_total) > Decimal("0.01"):
                    report("error", sheet_name, row_number, total_cell,
                           f"ช่องรวมไม่ตรงกับยอดหมวดหักส่วนลด ({gross - discount})")
                if current_date is None and not date_reported:
                    report("error", sheet_name, row_number, None, "ไม่มีวันที่")
                if discount and not gross:
                    used = ["ส่วนลด"]
                    amounts = {"ส่วนลด": -discount}
                elif discount:
                    # Split the discount by each category's share; the last one absorbs rounding.
                    remaining = discount
                    for category in used[:-1]:
                        share = (discount * amounts[category] / gross).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                        amounts[category] -= share
                        remaining -= share
                    amounts[used[-1]] -= remaining

                item = values[columns["รายละเอียด"]]
                for category in used:
                    row = {
                        "branch": branch,
                        "date": current_date,
                        "items": str(item).strip() if pd.notna(item) else None,
                        "type": category,
                        "values": float(amounts[category].quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
                    }
                    if include_source:
                        row.update(sheet=str(sheet_name), row=row_number)
                    rows.append(row)
        columns_out = ["branch", "date", "items", "type", "values"] + (["sheet", "row"] if include_source else [])
        return pd.DataFrame(rows, columns=columns_out)

    def gathering_petty_cash_datas(self) -> Optional[pd.DataFrame]:
        """Return petty cash rows as (branch, date, items, type, values)."""
        frames = []
        for month_number in range(1, 13):
            for file in self.list_petty_cash_files(self.year, month_number):
                content = self._download_excel_from_root_path(file["path"])
                if content is None:
                    continue
                frames.append(self._clean_petty_cash(content, file["name"], (self.year, month_number)))
        if not frames:
            return pd.DataFrame(columns=["branch", "date", "items", "type", "values"])
        return pd.concat(frames, ignore_index=True)

    def list_petty_cash_files(self, year: int, month: int) -> list[dict]:
        """Petty cash workbooks of one month folder: dicts with area, name, path.

        Searches the PettyCash/{year}/{Month} layout used from 2027 and the older
        PettyCash/Area{n}/{year}/{Month} layout (area None for the new one). The month folder may be
        'January' or '01-January'. A missing folder means no files; any other Graph error raises so
        callers never mistake it for an empty month."""
        month_names = (MONTH_FOLDERS[month - 1], f"{month:02d}-{MONTH_FOLDERS[month - 1]}")
        folders = [
            (area, f"{PETTY_CASH_ROOT}/{'' if area is None else f'Area{area}/'}{year}/{month_name}")
            for area in (None, *PETTY_CASH_AREAS)
            for month_name in month_names
        ]
        files = []
        for area, folder in folders:
            response = requests.get(
                f'https://graph.microsoft.com/v1.0/users/{os.getenv("ONEDRIVE_USER_ID")}/drive/root:/{folder}:/children',
                headers={"Authorization": f"Bearer {self.get_token()['access_token']}"},
                timeout=60,
            )
            if response.status_code == 404:
                continue
            response.raise_for_status()
            files.extend(
                {"area": area, "name": item["name"], "path": f"{folder}/{item['name']}"}
                for item in response.json().get("value", [])
                if item.get("file") is not None and item["name"].lower().endswith((".xlsx", ".xlsm"))
            )
        return files
    
if __name__ == "__main__":
    dbx_client = DropBoxClient(month=10)
    onedrive_client = OneDriveClient(year=2026)
    # onedrive_client.gathering_petty_cash_datas().to_excel("petty_cash.xlsx", index=False)
    dbx_client.gathering_expenses_datas(export=True)
    # salary_reports = onedrive_client.gathering_salary_datas()
    # rental_reports = dbx_client.gathering_rental_datas()
    # # rental_reports.to_excel("rental_reports.xlsx", index=False)

    # completed_expense_data = dbx_client.complete_expense_data(
    #     dbx_client.gathering_expenses_datas(),
    #     dbx_client.gathering_withholding_datas()
    # )
    
    # for file_name, data in expense_files.items():
    #     print(f"File: {file_name}")
    #     df = pd.DataFrame(data[1:], columns=data[0][:-2] + ['branchkey', 'cal_category'])
    #     df.to_excel(f"{file_name}.xlsx", index=False)
    
    # print("Rental Folder Files:", rental_files)
    # print("Expense Files:", expense_files)