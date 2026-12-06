"""Excel manual prices: validate the whole sheet before writing any prices.

Columns: material_code, material_name (reference only), price (THB per one unit,
excluding VAT), unit (ingredient unit code), active_date (Gregorian Excel date,
YYYY-MM-DD or DD-MM-YYYY). Duplicate code/date pairs use the last row.
Only .xlsx is supported; the first worksheet is imported. No file is retained.
"""

from datetime import date, datetime
from io import BytesIO
from zipfile import BadZipFile, ZipFile
from xml.etree.ElementTree import ParseError

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import ValidationError

from app.services.ingredient_admin import PriceCreate, PriceError, build_price_document

COLUMNS = ("material_code", "material_name", "price", "unit", "active_date")
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_ROWS = 5000


class ExcelPriceError(ValueError):
    """Invalid workbook or rows; prices have not been saved."""


def template_bytes() -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "prices"
    sheet.append(COLUMNS)
    sheet.freeze_panes = "A2"
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for column, width in zip("ABCDE", (22, 40, 18, 20, 22)):
        sheet.column_dimensions[column].width = width
    # Text format preserves leading zeroes; Excel dates can also be pasted.
    for row in range(2, 102):
        sheet.cell(row, 1).number_format = "@"
        sheet.cell(row, 5).number_format = "yyyy-mm-dd"
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


def _date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        for pattern in ("%Y-%m-%d", "%d-%m-%Y"):
            try:
                return datetime.strptime(value.strip(), pattern).date()
            except ValueError:
                continue
    raise ValueError("active_date: ใช้วันที่ Excel หรือ YYYY-MM-DD / DD-MM-YYYY (ค.ศ.)")


def validate_workbook(content: bytes, repository) -> tuple[list, int]:
    if len(content) > MAX_FILE_BYTES:
        raise ExcelPriceError("ไฟล์ต้องไม่เกิน 5 MB")
    workbook = None
    try:
        with ZipFile(BytesIO(content)) as archive:
            if sum(entry.file_size for entry in archive.infolist()) > 30 * 1024 * 1024:
                raise ExcelPriceError("ข้อมูลในไฟล์ Excel ใหญ่เกินกำหนด")
        workbook = load_workbook(BytesIO(content), read_only=True, data_only=False)
        sheet = workbook.worksheets[0]
        rows = sheet.iter_rows(values_only=True)
        header = next(rows, ())
        names = [str(value).strip() if value is not None else "" for value in header]
        if any(names.count(column) != 1 for column in COLUMNS):
            raise ExcelPriceError("หัวตารางต้องมีแต่ละคอลัมน์หนึ่งครั้ง: " + ", ".join(COLUMNS))
        indexes = [names.index(column) for column in COLUMNS]
        errors, parsed = [], []
        for number, row in enumerate(rows, 2):
            if number > MAX_ROWS + 1:
                raise ExcelPriceError(f"รองรับไม่เกิน {MAX_ROWS} แถว")
            if all(value is None or value == "" for value in row):
                continue
            values = [row[index] if index < len(row) else None for index in indexes]
            code, name, amount, unit, day = values
            try:
                if not isinstance(code, str) or not isinstance(unit, str):
                    raise ValueError("material_code และ unit ต้องเป็นข้อความ (เก็บเลขศูนย์นำหน้า)")
                if not isinstance(name, str) or not name.strip():
                    raise ValueError("กรุณาระบุ material_name")
                if any(isinstance(value, str) and value.startswith("=") for value in values):
                    raise ValueError("ไม่รองรับสูตร Excel กรุณาวางเป็นค่าข้อมูล")
                price = PriceCreate(ingredient_code=code, amount=amount, unit_code=unit,
                                    effective_date=_date(day))
                parsed.append((number, price))
            except (ValidationError, ValueError) as exc:
                errors.append(f"แถว {number}: {exc}")
        if not parsed and not errors:
            raise ExcelPriceError("ไม่พบข้อมูลราคาในไฟล์")
        ingredients = repository.get_units_by_codes(sorted({p.ingredient_code for _, p in parsed}))
        documents = {}
        for number, price in parsed:
            ingredient = ingredients.get(price.ingredient_code)
            if ingredient is None:
                errors.append(f"แถว {number}: ไม่พบรหัส {price.ingredient_code} ใน ingredients")
                continue
            try:
                document = build_price_document(ingredient, price)
                documents[(price.ingredient_code, price.effective_date)] = document
            except PriceError as exc:
                errors.append(f"แถว {number}: {exc}")
        if errors:
            raise ExcelPriceError("ไม่บันทึกข้อมูล กรุณาแก้ไขไฟล์:\n" + "\n".join(errors))
        return list(documents.items()), len(parsed) - len(documents)
    except (BadZipFile, InvalidFileException, ParseError, KeyError, EOFError) as exc:
        raise ExcelPriceError("อ่านไฟล์ไม่ได้ กรุณาใช้ไฟล์ Excel .xlsx ที่ถูกต้อง") from exc
    finally:
        if workbook is not None:
            workbook.close()
