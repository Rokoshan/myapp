"""Workbook format for manual Ending Mockup snapshots."""

import calendar
from datetime import date
from decimal import Decimal
from io import BytesIO
from typing import Annotated
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import BaseModel, Field, StringConstraints, ValidationError

from app.repositories.ending_mockup_repository import MockupLine
from app.services.recipe_excel import MAX_FILE_BYTES, MAX_UNCOMPRESSED_BYTES, ExcelRecipeError, _rows

SHEET = "ending_mockup"
COLUMNS = ("month", "year", "branchkey", "material_code", "material_name", "count", "unit")
GroupedLines = dict[date, dict[str, list[MockupLine]]]


class ExcelLine(BaseModel):
    month: Annotated[int, Field(ge=1, le=12)]
    year: Annotated[int, Field(ge=2000, le=9998)]
    branchkey: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[0-9]{1,2}$")]
    material_code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    material_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
    count: Annotated[Decimal, Field(max_digits=20, decimal_places=6, allow_inf_nan=False)]
    unit: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]


def template_bytes() -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = SHEET
    sheet.append(COLUMNS)
    sheet.freeze_panes = "A2"
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for column, width in zip("ABCDEFG", (10, 12, 14, 22, 38, 16, 16)):
        sheet.column_dimensions[column].width = width
    for column in "CD":
        sheet.column_dimensions[column].number_format = "@"
    guide = workbook.create_sheet("วิธีใช้")
    guide.append(("กรอกยอดสิ้นเดือน โดยใช้ปี ค.ศ. และรหัสสาขาในระบบ",))
    guide.append(("หนึ่งไฟล์รวมได้หลายสาขาและงวด แต่ต้องใส่ข้อมูลครบทั้งชุดต่อสาขาและงวด",))
    guide.append(("ใส่ 0 ถ้านับได้ศูนย์ แถวเหล่านี้จะไม่ถูกเก็บ แต่ถ้าทั้งชุดเป็นศูนย์ จะบันทึกยอดเป็นศูนย์",))
    guide.append(("ให้วางเป็นค่าข้อมูล ไม่ใช้สูตร Excel",))
    guide.column_dimensions["A"].width = 95
    with BytesIO() as output:
        workbook.save(output)
        workbook.close()
        return output.getvalue()


def parse(content: bytes, today: date) -> tuple[GroupedLines, list[str]]:
    if len(content) > MAX_FILE_BYTES:
        raise ExcelRecipeError("ไฟล์ต้องไม่เกิน 5 MB")
    workbook = None
    try:
        with ZipFile(BytesIO(content)) as archive:
            if sum(entry.file_size for entry in archive.infolist()) > MAX_UNCOMPRESSED_BYTES:
                raise ExcelRecipeError("ข้อมูลในไฟล์ Excel ใหญ่เกินกำหนด")
        workbook = load_workbook(BytesIO(content), read_only=True, data_only=False)
        if SHEET not in workbook.sheetnames:
            raise ExcelRecipeError(f"ไม่พบชีต {SHEET} กรุณาใช้ไฟล์เทมเพลต")
        groups: GroupedLines = {}
        errors: list[str] = []
        seen: dict[tuple[date, str, str, str], int] = {}
        for number, values in _rows(workbook[SHEET], COLUMNS, (), 20000):
            try:
                if any(isinstance(v, str) and v.lstrip().startswith("=") for v in values.values()):
                    raise ValueError("ไม่รองรับสูตร Excel กรุณาวางเป็นค่าข้อมูล")
                if type(values["branchkey"]) is int:
                    values["branchkey"] = str(values["branchkey"])
                if any(isinstance(values[key], bool) for key in ("month", "year", "count")):
                    raise ValueError("month, year และ count ต้องเป็นตัวเลข")
                row = ExcelLine.model_validate(values)
                ending = date(row.year, row.month, calendar.monthrange(row.year, row.month)[1])
                if ending >= today:
                    raise ValueError("นำเข้าได้เฉพาะงวดที่สิ้นสุดแล้ว")
                key = (ending, row.branchkey, row.material_code.casefold(), row.unit.casefold())
                if key in seen:
                    raise ValueError(f"รหัสสินค้าและหน่วยซ้ำกับแถว {seen[key]} ในสาขาและงวดเดียวกัน")
                seen[key] = number
                lines = groups.setdefault(ending, {}).setdefault(row.branchkey, [])
                if row.count:
                    lines.append((row.material_code, row.material_name, row.count, row.unit, None))
            except ValidationError as exc:
                fields = ", ".join(str(error["loc"][0]) for error in exc.errors())
                errors.append(f"แถว {number}: ข้อมูลไม่ถูกต้องในคอลัมน์ {fields}")
            except ValueError as exc:
                errors.append(f"แถว {number}: {exc}")
        if not groups and not errors:
            raise ExcelRecipeError(f"ไม่พบข้อมูลในชีต {SHEET}")
        return groups, errors
    except (BadZipFile, InvalidFileException, ParseError, KeyError, EOFError) as exc:
        raise ExcelRecipeError("อ่านไฟล์ไม่ได้ กรุณาใช้ไฟล์ Excel .xlsx ที่ถูกต้อง") from exc
    finally:
        if workbook is not None:
            workbook.close()
