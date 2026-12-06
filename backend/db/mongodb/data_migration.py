import os
import json
from dotenv import load_dotenv

load_dotenv()

from pymongo import MongoClient
from db.mongodb.migrate_legacy import migrate

DATABASE_NAME = "haveazeed"
APP_USER = "haveazeed_app"

with open('have_price_datas.json', 'r', encoding='utf-8') as f:
    legacy_data = json.load(f)
    
legacy_data = json.loads(legacy_data)
    
print(type(legacy_data))

# ใส่ list[dict] ที่ดึงจาก MongoDB เดิม

# legacy_data = [
#     {
#         "_id": "695762df2e9af28b5d83058d",
#         "MatName": "เบียร์ไฮเนเก้น (24ขวด : ลัง)",
#         "unit": {"ขวด": 1, "ลัง": "24"},
#         "price": {
#             "Jan": {"ลัง": 1006.54},
#             "Feb": {"ลัง": 1006.54},
#             "Mar": {"ลัง": 1006.54},
#             "Apr": 0,
#             "May": {"ลัง": 1006.54},
#             "Jun": {"ลัง": 1006.54},
#             "Jul": 0,
#             "Aug": {"ลัง": 1006.54},
#             "Sep": {"ลัง": 1006.54},
#             "Oct": 0,
#             "Nov": 0,
#             "Dec": 0,
#         },
#         "yield": 1.0,
#         "หมวดสินค้า": "เบียร์(Beer)",
#         "ประเภทต้นทุน": "เครื่องดื่ม",
#         "year": 2026,
#         "_code": "BVAL01002",
#         "หมวดทางบัญชี": "เครื่องดื่ม",
#         "กลุ่มวัตถุดิบ": "Beverage(เครื่องดื่ม)",
#     }
# ]

with MongoClient(
    host=os.environ["MONGO_HOST"],
    port=28017,
    username=APP_USER,
    password=os.environ["MONGO_APP_PASSWORD"],
    authSource=DATABASE_NAME,
    tz_aware=True,
) as client:
    db = client[DATABASE_NAME]

    # ตรวจสอบก่อน โดยยังไม่บันทึกข้อมูล
    results = migrate(legacy_data, db, dry_run=False)

    for result in results:
        print(result)