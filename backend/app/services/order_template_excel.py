"""Excel template for assigning order sources (orderfrom) to document materials that have none.

The template lists the unresolved materials; the user fills the orderfrom column and uploads the file.
Parsing only checks the file; the API validates rows against the database, the portal applies the valid
choices to the page, and the user saves them in one batch.
"""

from io import BytesIO
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl.worksheet.datavalidation import DataValidation

from app.services.order_templates import ORDERFROMS
from app.services.recipe_excel import MAX_FILE_BYTES, MAX_UNCOMPRESSED_BYTES, ExcelRecipeError, _rows

SHEET = "order_from"
COLUMNS = ("material_code", "material_name", "material_unit", "template_options", "orderfrom")
MAX_ROWS = 5000


def template_bytes(materials: list[dict]) -> bytes:
    """materials: material_code, material_name, material_unit, orderfrom_count, orderfrom_options."""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = SHEET
    sheet.append(COLUMNS)
    for row in materials:
        options = (row.get("orderfrom_options") or "") if row.get("orderfrom_count") else ""
        sheet.append((row["material_code"], row.get("material_name"), row.get("material_unit"), options, None))
    sheet.freeze_panes = "A2"
    for column, width in zip("ABCDE", (22, 42, 14, 24, 16)):
        sheet.column_dimensions[column].width = width
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    fill = PatternFill("solid", fgColor="FFF2CC")
    last = max(sheet.max_row, 2)
    for number in range(2, last + 1):
        sheet.cell(number, 1).number_format = "@"
        sheet.cell(number, 5).fill = fill
    validation = DataValidation(type="list", formula1='"' + ",".join(ORDERFROMS) + '"', allow_blank=True,
                                showErrorMessage=True, errorTitle="orderfrom",
                                error="เลือก " + ", ".join(ORDERFROMS))
    validation.add(f"E2:E{last}")
    sheet.add_data_validation(validation)

    guide = workbook.create_sheet("วิธีใช้")
    for line in (
        ("กรอกคอลัมน์ orderfrom (สีเหลือง) แล้วอัปโหลดไฟล์นี้ที่หน้า Order From",),
        ("แถวที่ orderfrom ว่างจะถูกข้าม",),
        ("ถ้า template_options มีค่า ต้องเลือกหนึ่งในค่านั้น ถ้าว่างเลือกได้ทุกค่า",),
        ("หลังอัปโหลด ระบบจะนำค่าไปใส่ในตาราง ต้องกดบันทึกอีกครั้งจึงจะมีผล",),
        (),
        ("orderfrom", "ความหมาย"),
        ("ck", "CK (ครัวกลาง)"), ("store", "Store"), ("market", "Market"), ("weekly", "Weekly"),
        ("supplier", "Supplier"),
    ):
        guide.append(line)
    guide.column_dimensions["A"].width = 70
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


def parse(content: bytes) -> list[dict]:
    """Rows with a filled orderfrom: {row, material_code, orderfrom, errors}. File problems raise ExcelRecipeError."""
    if len(content) > MAX_FILE_BYTES:
        raise ExcelRecipeError("ไฟล์ต้องไม่เกิน 5 MB")
    workbook = None
    try:
        with ZipFile(BytesIO(content)) as archive:
            if sum(entry.file_size for entry in archive.infolist()) > MAX_UNCOMPRESSED_BYTES:
                raise ExcelRecipeError("ข้อมูลในไฟล์ Excel ใหญ่เกินกำหนด")
        workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
        if SHEET not in workbook.sheetnames:
            raise ExcelRecipeError(f"ไม่พบ Sheet {SHEET} กรุณาใช้ไฟล์จากปุ่มดาวน์โหลด Template")
        items, seen = [], {}
        for number, values in _rows(workbook[SHEET], ("material_code", "orderfrom"), (), MAX_ROWS):
            code = _cell(values["material_code"])
            orderfrom = (_cell(values["orderfrom"]) or "").lower()
            if not orderfrom:
                continue
            item = {"row": number, "material_code": code, "orderfrom": orderfrom, "errors": []}
            if not code:
                item["errors"].append("material_code: ต้องไม่ว่าง")
            elif code in seen:
                item["errors"].append(f"material_code: ซ้ำกับแถว {seen[code]['row']}")
                seen[code]["errors"].append(f"material_code: ซ้ำกับแถว {number}")
            else:
                seen[code] = item
            if orderfrom not in ORDERFROMS:
                item["errors"].append(f"orderfrom: ต้องเป็น {', '.join(ORDERFROMS)}")
            items.append(item)
        return items
    except (BadZipFile, InvalidFileException, ParseError, KeyError, EOFError) as exc:
        raise ExcelRecipeError("อ่านไฟล์ไม่ได้ กรุณาใช้ไฟล์ Excel .xlsx ที่ถูกต้อง") from exc
    finally:
        if workbook is not None:
            workbook.close()


def _cell(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip() or None
