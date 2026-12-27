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
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from openpyxl import load_workbook

# Support both app.* and repositories.* imports when this module is run directly.
for path in (Path(__file__).resolve().parents[1], Path(__file__).resolve().parents[2]):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from repositories.transaction_repository import TransactionRepository

EXCEL_EXTENSIONS = (".xls", ".xlsx")
logger = logging.getLogger(__name__)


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
                    and str(self.year+543)[-2] in entry.name and self.month_text in entry.name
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

    def gathering_expenses_datas(self):
        def generate_cal_category(row: pd.Series):
            item = row.Items
            category = str(row.Category)
            if any(keyword in item for keyword in ['เครดิต', 'Alipay']):
                return 'บัตรเครดิต'
            elif any(keyword in item for keyword in ['แมลง']):
                return 'ค่าบริการกำจัดแมลง'
            elif any(keyword in item for keyword in ['เน็ต', 'โทรศัพท์']):
                return 'Internet'
            elif any(keyword in item for keyword in ['ค่าโฆษณา', 'ช็อคโก้']):
                return 'ค่าการตลาด'
            elif any(keyword in item for keyword in ['Panda', 'Grab', 'วงใน', 'Wongnai', 'Line']):
                return 'Delivery'
            elif any(keyword in category for keyword in ['อุปกรณ์สำนักงาน', 'อุปกรณ์บาร์น้ำ', 'อุปกรณ์ครัว']):
                return 'ค่าใช้จ่ายเบ็ดเตล็ด'
            else:
                return category
        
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
        branch_result_df = pd.concat([pd.DataFrame(data= value[1:], columns=value[0][:-1] + ['branchkey']) for value in datas.values()], ignore_index=True)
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
        
        cal_category = []
        for row in result_df.itertuples():
            cal_category.append(generate_cal_category(row))
            
        result_df.drop_duplicates(subset=['Date', 'Items', 'Category', 'Expenses', 'Vat'], inplace=True)
        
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
            headers={"Authorization": f"Bearer {self.get_token()['access_token']}"}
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
    
if __name__ == "__main__":
    dbx_client = DropBoxClient(month=10)
    onedrive_client = OneDriveClient()
    salary_reports = onedrive_client.gathering_salary_datas()
    salary_reports.to_excel("salary_reports2.xlsx", index=False)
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