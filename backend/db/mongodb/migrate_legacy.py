from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal, DecimalException
from zoneinfo import ZoneInfo

from bson.decimal128 import Decimal128
from pymongo import ASCENDING, MongoClient


THAI_TZ = ZoneInfo("Asia/Bangkok")

MONTHS = {
    "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4,
    "May": 5, "Jun": 6, "Jul": 7, "Aug": 8,
    "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12,
}

OPTIONAL_FIELDS = {
    "หมวดสินค้า": "category",
    "ประเภทต้นทุน": "costType",
    "หมวดทางบัญชี": "accountingCategory",
    "กลุ่มวัตถุดิบ": "materialGroup",
}


def decimal_value(value, field, *, allow_zero=False):
    if isinstance(value, bool):
        raise ValueError(f"{field}: ไม่รับค่า boolean")

    try:
        number = Decimal(str(value))
        if not number.is_finite():
            raise ValueError(f"{field}: ต้องเป็นตัวเลขที่มีค่าจำกัด")
        if number < 0 or (number == 0 and not allow_zero):
            raise ValueError(f"{field}: ค่าต้องมากกว่า 0")
        return Decimal128(number)
    except (DecimalException, TypeError, ValueError) as exc:
        raise ValueError(f"{field}: ค่าไม่ถูกต้อง {value!r}") from exc


def required_text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field}: ต้องเป็นข้อความที่ไม่ว่าง")
    return value.strip()


def convert_ingredient(row):
    code = required_text(row.get("_code"), "_code")
    name = required_text(row.get("MatName"), "MatName")

    source_units = row.get("unit")
    if not isinstance(source_units, dict) or not source_units:
        raise ValueError("unit: ต้องเป็น dict ที่มีหน่วยอย่างน้อย 1 รายการ")

    units = []
    factors = {}

    for raw_name, raw_factor in source_units.items():
        unit_name = required_text(raw_name, "ชื่อหน่วย")

        if unit_name in factors:
            raise ValueError(f"พบชื่อหน่วยซ้ำหลังตัดช่องว่าง: {unit_name}")

        factor = decimal_value(raw_factor, f"unit.{unit_name}")
        factors[unit_name] = factor

        # ใช้ชื่อหน่วยเดิมเป็น code ชั่วคราว
        units.append({
            "code": unit_name,
            "name": unit_name,
            "factorToBase": factor,
        })

    base_unit = units[0]["code"]
    if units[0]["factorToBase"].to_decimal() != Decimal("1"):
        raise ValueError("หน่วยแรกต้องมี factor เท่ากับ 1")

    ingredient = {
        "code": code,
        "name": name,
        "baseUnit": base_unit,
        "units": units,
        "active": True,
        "dataStatus": "complete",
        "issues": [],
    }

    for source_name, target_name in OPTIONAL_FIELDS.items():
        value = row.get(source_name)
        if value is not None and value != "":
            ingredient[target_name] = required_text(value, source_name)

    return ingredient, factors


def convert_price(row, month_name, factors, base_unit):
    raw_price = row["price"][month_name]

    # 0 หมายถึงไม่มีราคาใหม่ในเดือนนี้
    if not isinstance(raw_price, bool) and raw_price == 0:
        return None

    if not isinstance(raw_price, dict) or len(raw_price) != 1:
        raise ValueError(
            f"{month_name}: ราคาต้องเป็น 0 หรือ dict ที่มีหนึ่งหน่วย"
        )

    raw_unit, raw_amount = next(iter(raw_price.items()))
    unit = required_text(raw_unit, f"{month_name}.unit")

    if unit not in factors:
        raise ValueError(f"{month_name}: ไม่พบหน่วย {unit!r} ในสินค้า")

    year = row.get("year")
    if isinstance(year, bool) or not isinstance(year, int):
        raise ValueError("year: ต้องเป็นปี Gregorian แบบ integer")

    effective_at = datetime(
        year, MONTHS[month_name], 1, tzinfo=THAI_TZ
    )

    return {
        "ingredientCode": row["_code"].strip(),
        "price": {
            "amount": decimal_value(
                raw_amount, f"{month_name}.amount", allow_zero=True
            ),
            "quantity": Decimal128("1"),
            "unitCode": unit,
            "unitName": unit,
            "currency": "THB",
        },
        "baseQuantity": factors[unit],
        "baseUnit": base_unit,
        "effectiveAt": effective_at,
        "migration": {
            "source": "legacy_mongo",
            "sourceId": str(row["_id"]),
            "month": month_name,
            "effectiveAtBasis": "assumed_first_day_of_month",
        },
    }


def migrate(data, db, *, dry_run=True):
    """
    รับ list[dict] และคืนรายการผลลัพธ์/ข้อผิดพลาด

    dry_run=True  : ตรวจสอบและรายงาน โดยไม่เขียนข้อมูล
    dry_run=False : เพิ่มข้อมูลที่ผ่านการตรวจสอบ
    """
    if not isinstance(data, list):
        raise TypeError("data ต้องเป็น list[dict]")

    results = []
    grouped = defaultdict(list)

    def report(status, message, **context):
        results.append({"status": status, "message": message, **context})

    for index, row in enumerate(data):
        if not isinstance(row, dict):
            report("error", "รายการไม่ใช่ dict", index=index)
            continue

        try:
            code = required_text(row.get("_code"), "_code")
            source_id = required_text(str(row["_id"]), "_id")
        except (KeyError, ValueError) as exc:
            report("error", str(exc), index=index)
            continue

        grouped[code].append((source_id, row))

    if not dry_run:
        # บังคับให้รันซ้ำได้โดยไม่เพิ่มราคาจากแถวเดิมซ้ำ
        db.ingredient_prices.create_index(
            [
                ("migration.source", ASCENDING),
                ("migration.sourceId", ASCENDING),
                ("migration.month", ASCENDING),
            ],
            unique=True,
            partialFilterExpression={
                "migration.source": "legacy_mongo"
            },
            name="unique_legacy_monthly_price",
        )

    for code, rows in grouped.items():
        try:
            converted = [convert_ingredient(row) for _, row in rows]
            ingredient, factors = converted[0]

            # ไม่เดาว่าข้อมูลปีใดถูกต้องเมื่อข้อมูลหลักขัดแย้งกัน
            if any(item != ingredient for item, _ in converted[1:]):
                raise ValueError("ข้อมูลสินค้าหรือหน่วยขัดแย้งกันระหว่างแถว")

            years = [row.get("year") for _, row in rows]
            if any(
                isinstance(year, bool) or not isinstance(year, int)
                for year in years
            ):
                raise ValueError("year: ต้องเป็นปี Gregorian แบบ integer")
            if len(years) != len(set(years)):
                raise ValueError("พบสินค้ารหัสเดียวกันและปีเดียวกันหลายแถว")

        except ValueError as exc:
            report("error", str(exc), code=code)
            continue

        existing = db.ingredients.find_one({"code": code})

        if existing:
            # ป้องกันการเขียนทับข้อมูลสินค้าที่แก้ไขไว้แล้ว
            comparable_fields = [
                "name", "baseUnit", "units", *OPTIONAL_FIELDS.values()
            ]
            if any(existing.get(k) != ingredient.get(k) for k in comparable_fields):
                report(
                    "error",
                    "สินค้าเดิมมีข้อมูลต่างจากข้อมูลนำเข้า ต้องตรวจสอบ",
                    code=code,
                )
                continue
        elif not dry_run:
            now = datetime.now(timezone.utc)
            db.ingredients.update_one(
                {"code": code},
                {
                    "$setOnInsert": {
                        **ingredient,
                        "createdAt": now,
                        "updatedAt": now,
                    }
                },
                upsert=True,
            )

        report(
            "ok",
            "ตรวจสอบสินค้าแล้ว" if dry_run else "สินค้าอยู่ในฐานข้อมูลแล้ว",
            code=code,
        )

        for source_id, row in rows:
            source_prices = row.get("price")
            if not isinstance(source_prices, dict):
                report("error", "price ต้องเป็น dict", code=code, sourceId=source_id)
                continue

            for month_name in MONTHS:
                if month_name not in source_prices:
                    report(
                        "error", "ไม่พบข้อมูลเดือนในต้นทาง",
                        code=code, sourceId=source_id, month=month_name,
                    )
                    continue

                try:
                    document = convert_price(
                        row, month_name, factors, ingredient["baseUnit"]
                    )
                except (ValueError, OverflowError) as exc:
                    report(
                        "error", str(exc),
                        code=code, sourceId=source_id, month=month_name,
                    )
                    continue

                if document is None:
                    report(
                        "skipped", "ไม่มีราคาใหม่ในเดือนนี้",
                        code=code, sourceId=source_id, month=month_name,
                    )
                    continue

                identity = {
                    "migration.source": "legacy_mongo",
                    "migration.sourceId": source_id,
                    "migration.month": month_name,
                }
                previous = db.ingredient_prices.find_one(identity)

                if previous:
                    fields = [
                        "ingredientCode", "price", "baseQuantity",
                        "baseUnit", "effectiveAt", "migration",
                    ]
                    if any(previous.get(k) != document.get(k) for k in fields):
                        report(
                            "error", "ข้อมูลต้นทางเปลี่ยนจากราคาที่นำเข้าแล้ว",
                            code=code, sourceId=source_id, month=month_name,
                        )
                        continue

                    report(
                        "skipped", "เคยนำเข้ารายการนี้แล้ว",
                        code=code, sourceId=source_id, month=month_name,
                    )
                    continue

                collision = db.ingredient_prices.find_one({
                    "ingredientCode": code,
                    "effectiveAt": document["effectiveAt"],
                })
                if collision:
                    report(
                        "error", "มีราคาอื่นของสินค้านี้ในวันเริ่มใช้เดียวกัน",
                        code=code, sourceId=source_id, month=month_name,
                    )
                    continue

                if not dry_run:
                    db.ingredient_prices.update_one(
                        identity,
                        {
                            "$setOnInsert": {
                                **document,
                                "recordedAt": datetime.now(timezone.utc),
                            }
                        },
                        upsert=True,
                    )

                report(
                    "ok",
                    "พร้อมนำเข้าราคา" if dry_run else "นำเข้าราคาแล้ว",
                    code=code, sourceId=source_id, month=month_name,
                )

    return results