import requests as req
import pandas as pd
from dotenv import load_dotenv
from sqlalchemy import case

load_dotenv()

import io
import xlrd
import os
import re
import dropbox
from msal import ConfidentialClientApplication
from datetime import datetime, timedelta
from openpyxl import load_workbook
from app.repositories.transaction_repository import TransactionRepository


class DropBoxClient:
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
    
    def get_expense_folder_file(self):
        all_files = []
        for file_name in self.expense_folder_name.keys():
            files = self.dbx.files_list_folder(f"{self.expense_folder_path}/{file_name}").entries
            all_files.extend([f for f in files if str(self.year) in f.name and 'Financial' in f.name])
            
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
        parent_xlsx_files = []
        target_folder = []
        
        for entry in self.list_entries(self.withholding_folder_path):
            if (
                isinstance(entry, dropbox.files.FolderMetadata)
                and (entry.name.casefold() == target_folder_name.casefold() or 'สรุปใบหัก' in entry.name.casefold())):
                target_folder.append(entry)
            elif (
                isinstance(entry, dropbox.files.FileMetadata)
                and entry.name.lower().endswith(".xlsx") and 'สรุปใบหัก' in entry.name.lower()
            ):
                parent_xlsx_files.append(entry)
        
        if target_folder:
            # พบโฟลเดอร์: ใช้ไฟล์ .xlsx ในโฟลเดอร์นั้นและโฟลเดอร์ย่อย
            selected_files = []
            for folder in target_folder:
                selected_files.extend(
                    entry for entry in self.list_entries(folder.path_lower, recursive=True)
                    if isinstance(entry, dropbox.files.FileMetadata)
                    and entry.name.lower().endswith(".xlsx") and 'สรุปใบหัก' in entry.name.lower()
                    and str(self.year+543)[-2] in entry.name and self.month_text in entry.name
                )
        else:
            # ไม่พบโฟลเดอร์: ใช้ไฟล์ .xlsx ในโฟลเดอร์แม่
            selected_files = parent_xlsx_files
            
        return selected_files
    
    def get_rental_folder_file(self):
        target_folder_name = str(self.year+543)
        parent_xlsx_files = []
        target_folder = None
        
        for entry in self.list_entries(self.rental_folder_path):
            if (
                isinstance(entry, dropbox.files.FolderMetadata)
                and entry.name.casefold() == target_folder_name.casefold()
                ):
                target_folder = entry
            elif (
                isinstance(entry, dropbox.files.FileMetadata)
                and entry.name.lower().endswith(".xlsx") and 'สรุปค่าเช่าร้าน' in entry.name.lower()
            ):
                parent_xlsx_files.append(entry)
        
        if target_folder:
            # พบโฟลเดอร์: ใช้ไฟล์ .xlsx ในโฟลเดอร์นั้นและโฟลเดอร์ย่อย
            selected_files = (
                entry for entry in self.list_entries(target_folder.path_lower, recursive=True)
                if isinstance(entry, dropbox.files.FileMetadata)
                and entry.name.lower().endswith(".xlsx") and 'สรุปค่าเช่าร้าน' in entry.name.lower()
                and str(self.year+543) in entry.name
            )
        else:
            # ไม่พบโฟลเดอร์: ใช้ไฟล์ .xlsx ในโฟลเดอร์แม่
            selected_files = iter(parent_xlsx_files)
            
        return selected_files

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
        
        datas = {file.name: [] for file in self.get_expense_folder_file()}
        central_rows = []
        
        for file in self.get_expense_folder_file():
            # ใช้ชื่อโฟลเดอร์แม่หา branchkey เพราะชื่อไฟล์อาจไม่ตรงกับคีย์ (เช่น โฟลเดอร์ One BKK แต่ไฟล์ชื่อ One Bangkok)
            branch_folder = file.path_lower.rsplit('/', 2)[-2]
            branch_keys = [
                value for key, value in self.expense_folder_name.items()
                if key.lower() == branch_folder
            ]
            _, response = self.dbx.files_download(file.path_lower)
            with response as f:
                xls_data = f.content
                workbook = xlrd.open_workbook(file_contents=xls_data)
                branches_rows = []
                for sheet in workbook.sheets():
                    if self.month_text in sheet.name:
                        for row_idx in range(sheet.nrows):
                            if sheet.row_len(row_idx) <= 13: # ข้ามแถวที่มีคอลัมน์ไม่ครบ 14 คอลัมน์
                                continue
                            
                            #แยกก่อนว่าเป้นของครัวกลางหรือสาขา
                            cell_value = sheet.cell_value(row_idx, 2) # ตรวจสอบค่าในคอลัมน์ L (ครัวกลาง)
                            if cell_value is None or (isinstance(cell_value, str) and not cell_value.strip()):
                                continue
                            
                            cells_value = sheet.row_values(row_idx)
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
                                
                            cell_value = sheet.cell_value(row_idx, 13) # ตรวจสอบค่าในคอลัมน์ N (ค่าใช้จ่าย)
                            if cell_value is None or (isinstance(cell_value, str) and not cell_value.strip()):
                                continue
                            if isinstance(cell_value, (int, float)) and cell_value == 0:
                                continue
                            
                            cell_value = sheet.cell_value(row_idx, 1) #เอาแถวที่มีค่าเช่าออก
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
        
        branch_result_df['Date'] = pd.to_datetime(
            branch_result_df['Date'],
            unit= 'D',
            origin = '1899-12-30'
        )
        
        central_result_df['Date'] = pd.to_datetime(
            central_result_df['Date'],
            unit= 'D',
            origin = '1899-12-30'
        )
        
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
        merged_df['branchkey'] = '0'
        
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
    
    def gathering_rental_datas(self):
        return
    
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
            _, response = self.dbx.files_download(file.path_lower)
            file_name = 'คิทเช่น' if  'คิทเช่น' in file.name else 'คูซีน'
            with response as f:
                xlsx_data = f.content
                workbook = load_workbook(io.BytesIO(xlsx_data), read_only=True, data_only=True)
                try:
                    # normalize: ตัด space หัว-ท้าย, ยุบ space ซ้ำ, ไม่สน case
                    normalize = lambda name: " ".join(name.split()).casefold()
                    actual_name = next(
                        (n for n in workbook.sheetnames if normalize(n) == normalize(sheet_name)),
                        None,
                    )
                    if actual_name is None:
                        continue

                    sheet = workbook[actual_name]
                    header = []
                    data_rows = []
                    for row in sheet.iter_rows(values_only=True):
                        if row[3] is None:
                            continue
                        
                        if not header and 'ผู้ถูกหักภาษี ณ ที่จ่าย' in [cell for cell in row]:
                            header = [cell for cell in row if cell is not None]
                            continue
                        
                        row = [cell for cell in row if cell is not None]
                        row = row if len(row) <= 6 else row[:-1]
                        if len(row) != 6:
                            row.insert(0, None)
                            row.insert(1, None)
                        data_rows.append(row if len(row) == 6 else row[:-1])
                    
                    #pandas datas reshaping
                    df = pd.DataFrame(data_rows, columns= ['no', 'description', 'payment_type', 'date', 'amount', 'wht'])
                    
                    df = df[df['no'] != 'เลขที่ใบหัก ณ ที่จ่าย']
                    df.reset_index(drop=True, inplace=True)
                    
                    mask = df['no'].isna()
                    df.loc[mask, ['no', 'description']] =df[['no', 'description']].ffill()
                    df['branchkey'] = df['no'].apply(lambda x: branch_code_generator(file_name, str(x[:3])))
                    
                    pd_dict.append((file_name, df))
                finally:
                    workbook.close()
        result_df = pd.concat([df for _, df in pd_dict], ignore_index=True)
        
        return result_df
    
    def complete_expense_data(self, expense_files: pd.DataFrame, withholding_files: pd.DataFrame):
        # Implement the logic to complete expense data using withholding files
        # This is a placeholder implementation and should be replaced with actual logic
        
        def convent_date_to_gregorian(date_value):
            date_value_str = str(date_value)
            if not date_value:
                return date_value
            try:
                year = int(date_value_str[:4])
                if year > 2500:
                    date_value = f'{year-543}{date_value_str[4:]}'
            except Exception as e:
                print(f"Error converting date {date_value}: {e}")
            return pd.to_datetime(date_value)
        
        if withholding_files.empty or expense_files.empty:
            return pd.DataFrame()
        
        # Convert All Date to gregorian datetime
        withholding_files['date'] = withholding_files['date'].apply(convent_date_to_gregorian)
        
        grab_datas = withholding_files[withholding_files['description'].str.contains('Grab', na=False)]
        withholding_date = sorted(withholding_files['date'].unique())
        
        for d in withholding_date:
            index_list = []
            df_withholding = withholding_files[withholding_files['date'] == d]
            df_expenses = expense_files[expense_files['Date'] == d]
            
            for idx, value in df_expenses['Items'].items():
                if any(keyword in str(value) for keyword in df_withholding['description']):
                    index_list.append({'index': idx, 'value': value})
                    
            print(f"Date: {d}, Matching Indexes: {index_list}")
            
        return pd.DataFrame()
    
class OneDriveClient:
    def __init__(self, year: int = None):
        self.year = year or datetime.now().year
        self.app = ConfidentialClientApplication(
            client_id=os.getenv("ONEDRIVE_CLIENT_ID"),
            client_credential=os.getenv("ONEDRIVE_CLIENT_SECRET"),
            authority=f"https://login.microsoftonline.com/{os.getenv('ONEDRIVE_TENANT_ID')}"
            )

    def get_client(self):
        return self.app
    
if __name__ == "__main__":
    dbx_client = DropBoxClient(month=10)
    onedrive_client = OneDriveClient().get_client()
    # rental_files = dbx_client.get_rental_folder_file()
    completed_expense_data = dbx_client.complete_expense_data(
        dbx_client.gathering_expenses_datas(), 
        dbx_client.gathering_withholding_datas()
    )
    
    # for file_name, data in expense_files.items():
    #     print(f"File: {file_name}")
    #     df = pd.DataFrame(data[1:], columns=data[0][:-2] + ['branchkey', 'cal_category'])
    #     df.to_excel(f"{file_name}.xlsx", index=False)
    
    # print("Rental Folder Files:", rental_files)
    # print("Expense Files:", expense_files)