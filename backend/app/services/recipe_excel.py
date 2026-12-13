"""Excel recipe import: read the `recipes` and `ingredients` sheets into raw recipe rows.

Sheet `recipes` (one row per recipe_code): recipe_code, recipe_name, recipe_type, branch_key,
output_material_code, output_quantity, output_unit_code, effective_from and the optional columns
instructions (one step per line), note, change_note. effective_from is optional: it is the cost
date of the preview and the proposed publish date; imports only create drafts.
Sheet `ingredients`: recipe_code, line_no, material_code, quantity, unit_code and optional yield
(0-1, usable fraction after trimming; blank = 1) and note.
Rows are ordered by line_no (blank = sheet order).

Only .xlsx is supported and no file is retained. Business validation (RecipeCreate/DraftIn,
MongoDB, MySQL) happens in RecipeService.import_recipes; this module only checks the file shape.
"""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from io import BytesIO
from zipfile import BadZipFile, ZipFile
from xml.etree.ElementTree import ParseError

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font
from openpyxl.utils.exceptions import InvalidFileException

RECIPE_SHEET = "recipes"
INGREDIENT_SHEET = "ingredients"
RECIPE_COLUMNS = ("recipe_code", "recipe_name", "recipe_type", "branch_key", "output_material_code",
                  "output_quantity", "output_unit_code", "effective_from")
RECIPE_OPTIONAL = ("instructions", "note", "change_note")
INGREDIENT_COLUMNS = ("recipe_code", "line_no", "material_code", "quantity", "unit_code")
INGREDIENT_OPTIONAL = ("yield", "note")
TEXT_COLUMNS = {"recipe_code", "recipe_type", "branch_key", "output_material_code", "output_unit_code",
                "material_code", "unit_code"}
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 30 * 1024 * 1024
MAX_RECIPES = 500
MAX_INGREDIENT_ROWS = 20000


class ExcelRecipeError(ValueError):
    """The workbook cannot be read; nothing has been checked or saved."""


def display_names_template_bytes() -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "display_names"
    sheet.append(("material_code", "display_name"))
    sheet.freeze_panes = "A2"
    sheet.column_dimensions["A"].width = 24
    sheet.column_dimensions["B"].width = 40
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for row in range(2, 502):
        sheet.cell(row, 1).number_format = "@"
        sheet.cell(row, 2).number_format = "@"
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


def parse_display_names(content: bytes) -> list[dict]:
    """Read PDF name mappings, retaining row numbers and rejecting ambiguous codes."""
    if len(content) > MAX_FILE_BYTES:
        raise ExcelRecipeError("ไฟล์ต้องไม่เกิน 5 MB")
    workbook = None
    try:
        with ZipFile(BytesIO(content)) as archive:
            if sum(entry.file_size for entry in archive.infolist()) > MAX_UNCOMPRESSED_BYTES:
                raise ExcelRecipeError("ข้อมูลในไฟล์ Excel ใหญ่เกินกำหนด")
        workbook = load_workbook(BytesIO(content), read_only=True, data_only=False)
        if "display_names" not in workbook.sheetnames:
            raise ExcelRecipeError("ไม่พบ Sheet display_names (ดาวน์โหลด Template)")
        items, seen = [], {}
        for number, values in _rows(workbook["display_names"], ("material_code", "display_name"), (), 5000):
            errors = []
            item = {"row": number, **values, "errors": errors}
            for name, limit in (("material_code", 50), ("display_name", 255)):
                value = values[name]
                if value is not None and not isinstance(value, str):
                    item[name] = None
                    errors.append(f"{name}: ต้องเป็นข้อความ (ตั้ง Format เป็น Text)")
                    continue
                text = value.strip() if value is not None else ""
                item[name] = text or None
                if not text:
                    errors.append(f"{name}: ต้องไม่ว่าง")
                elif text.startswith("="):
                    errors.append(f"{name}: ไม่รองรับสูตร Excel กรุณาวางเป็นค่าข้อมูล")
                elif len(text) > limit:
                    errors.append(f"{name}: ต้องไม่เกิน {limit} ตัวอักษร")
            code = item["material_code"]
            if code:
                if code in seen:
                    errors.append(f"material_code: ซ้ำกับแถว {seen[code]['row']}")
                    seen[code]["errors"].append(f"material_code: ซ้ำกับแถว {number}")
                else:
                    seen[code] = item
            items.append(item)
        if not items:
            raise ExcelRecipeError("ไม่พบข้อมูลใน Sheet display_names")
        return items
    except (BadZipFile, InvalidFileException, ParseError, KeyError, EOFError) as exc:
        raise ExcelRecipeError("อ่านไฟล์ไม่ได้ กรุณาใช้ไฟล์ Excel .xlsx ที่ถูกต้อง") from exc
    finally:
        if workbook is not None:
            workbook.close()


def template_bytes() -> bytes:
    workbook = Workbook()
    recipes = workbook.active
    recipes.title = RECIPE_SHEET
    recipes.append((*RECIPE_COLUMNS, *RECIPE_OPTIONAL))
    recipes.append(("CK-NAMPRIK-001", "น้ำพริกเผา", "CENTRAL_KITCHEN", None, "CK-NAMPRIK", 1, "KG",
                    "2027-03-01", "คั่วพริก\nโขลกรวมกัน", None, "สูตรเริ่มต้น"))
    recipes.append(("BR-SOMTAM-THAI", "ตำไทย", "BRANCH", None, None, 1, "PORTION", "2027-03-01",
                    None, None, None))
    ingredients = workbook.create_sheet(INGREDIENT_SHEET)
    ingredients.append((*INGREDIENT_COLUMNS, *INGREDIENT_OPTIONAL))
    ingredients.append(("CK-NAMPRIK-001", 1, "RAW-CHILI", 0.5, "KG", None, None))
    ingredients.append(("CK-NAMPRIK-001", 2, "RAW-SHALLOT", 0.3, "KG", 0.85, "ปอกเปลือกแล้ว"))
    ingredients.append(("BR-SOMTAM-THAI", 1, "RAW-PAPAYA", 180, "G", 0.8, "น้ำหนักหลังปอก"))
    ingredients.append(("BR-SOMTAM-THAI", 2, "CK-NAMPRIK", 15, "G", None, "จากครัวกลาง"))
    widths = {RECIPE_SHEET: (20, 30, 18, 12, 22, 16, 18, 16, 40, 30, 30),
              INGREDIENT_SHEET: (20, 10, 22, 12, 12, 10, 30)}
    for sheet in (recipes, ingredients):
        sheet.freeze_panes = "A2"
        names = [cell.value for cell in sheet[1]]
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        for index, width in enumerate(widths[sheet.title], 1):
            sheet.column_dimensions[chr(64 + index)].width = width
        # Text format preserves leading zeroes; Excel dates can also be pasted.
        for row in range(2, 502):
            for index, name in enumerate(names, 1):
                if name in TEXT_COLUMNS:
                    sheet.cell(row, index).number_format = "@"
                elif name == "effective_from":
                    sheet.cell(row, index).number_format = "yyyy-mm-dd"
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


def _date(value) -> date | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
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
    raise ValueError("effective_from: ใช้วันที่ Excel หรือ YYYY-MM-DD / DD-MM-YYYY (ค.ศ.)")


def _number(name: str, value):
    """Excel numbers/strings -> Decimal (floats via str, so 0.1 stays 0.1); blank -> None."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool):
        raise ValueError(f"{name}: ต้องเป็นตัวเลข")
    try:
        return Decimal(str(value).strip())
    except InvalidOperation as exc:
        raise ValueError(f"{name}: ต้องเป็นตัวเลข") from exc


def _text(name: str, value) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value.strip() or None
    if name in TEXT_COLUMNS:
        raise ValueError(f"{name}: ต้องเป็นข้อความ (ตั้ง Format เป็น Text เพื่อเก็บเลขศูนย์นำหน้า)")
    return str(value)


def _rows(sheet, required: tuple, optional: tuple, limit: int):
    """Yield (row_number, {column: value}) for non-empty rows; values are raw cell values."""
    rows = sheet.iter_rows(values_only=True)
    names = [str(value).strip() if value is not None else "" for value in next(rows, ())]
    if any(names.count(column) != 1 for column in required) or any(names.count(c) > 1 for c in optional):
        raise ExcelRecipeError(f"Sheet {sheet.title}: หัวตารางต้องมีแต่ละคอลัมน์หนึ่งครั้ง: "
                               + ", ".join(required))
    indexes = {column: names.index(column) for column in (*required, *optional) if column in names}
    count = 0
    for number, row in enumerate(rows, 2):
        if all(value is None or (isinstance(value, str) and not value.strip()) for value in row):
            continue
        count += 1
        if count > limit:
            raise ExcelRecipeError(f"Sheet {sheet.title}: รองรับไม่เกิน {limit} แถว")
        yield number, {column: row[index] if index < len(row) else None for column, index in indexes.items()}


def _formula_error(values: dict) -> str | None:
    if any(isinstance(value, str) and value.startswith("=") for value in values.values()):
        return "ไม่รองรับสูตร Excel กรุณาวางเป็นค่าข้อมูล"
    return None


def parse_workbook(content: bytes) -> list[dict]:
    """Return one item per recipe_code in sheet order:
    {row, recipe_code, recipe: {...RecipeCreate}, draft: {...DraftIn}, effective_from, errors: [str]}.
    Raw values are left for the caller's Pydantic validation; errors are file-level problems of that recipe.
    """
    if len(content) > MAX_FILE_BYTES:
        raise ExcelRecipeError("ไฟล์ต้องไม่เกิน 5 MB")
    workbook = None
    try:
        with ZipFile(BytesIO(content)) as archive:
            if sum(entry.file_size for entry in archive.infolist()) > MAX_UNCOMPRESSED_BYTES:
                raise ExcelRecipeError("ข้อมูลในไฟล์ Excel ใหญ่เกินกำหนด")
        workbook = load_workbook(BytesIO(content), read_only=True, data_only=False)
        missing = [name for name in (RECIPE_SHEET, INGREDIENT_SHEET) if name not in workbook.sheetnames]
        if missing:
            raise ExcelRecipeError("ไม่พบ Sheet: " + ", ".join(missing) + " (ดาวน์โหลด Template)")
        items, by_code = [], {}
        for number, values in _rows(workbook[RECIPE_SHEET], RECIPE_COLUMNS, RECIPE_OPTIONAL, MAX_RECIPES):
            items.append(_recipe_item(number, values, by_code))
        lines: dict[str, list] = {}
        orphans = []
        for number, values in _rows(workbook[INGREDIENT_SHEET], INGREDIENT_COLUMNS, INGREDIENT_OPTIONAL,
                                    MAX_INGREDIENT_ROWS):
            if message := _ingredient_line(number, values, by_code, lines):
                orphans.append(message)
        if orphans:
            raise ExcelRecipeError("ไม่บันทึกข้อมูล กรุณาแก้ไขไฟล์:\n" + "\n".join(orphans[:100]))
        for code, item in by_code.items():
            _attach_lines(item, lines.get(code, []))
        if not items:
            raise ExcelRecipeError("ไม่พบข้อมูลสูตรใน Sheet recipes")
        return items
    except (BadZipFile, InvalidFileException, ParseError, KeyError, EOFError) as exc:
        raise ExcelRecipeError("อ่านไฟล์ไม่ได้ กรุณาใช้ไฟล์ Excel .xlsx ที่ถูกต้อง") from exc
    finally:
        if workbook is not None:
            workbook.close()


def _recipe_item(number: int, values: dict, by_code: dict) -> dict:
    item = {"row": number, "recipe_code": None, "recipe": {}, "draft": {}, "effective_from": None, "errors": []}
    errors = item["errors"]
    if message := _formula_error(values):
        errors.append(f"แถว {number}: {message}")
        return item
    try:
        code = _text("recipe_code", values["recipe_code"])
        item["recipe_code"] = code
        item["recipe"] = {
            "recipe_code": code, "recipe_type": (_text("recipe_type", values["recipe_type"]) or "").upper(),
            "branch_key": _text("branch_key", values["branch_key"]),
            "output_material_code": _text("output_material_code", values["output_material_code"]),
        }
        instructions = _text("instructions", values.get("instructions"))
        item["draft"] = {
            "recipe_name": _text("recipe_name", values["recipe_name"]),
            "output_quantity": _number("output_quantity", values["output_quantity"]),
            "output_unit_code": _text("output_unit_code", values["output_unit_code"]),
            "instructions": [step.strip() for step in (instructions or "").splitlines() if step.strip()],
            "note": _text("note", values.get("note")),
            "change_note": _text("change_note", values.get("change_note")),
            "ingredients": [],
        }
        item["effective_from"] = _date(values["effective_from"])
    except ValueError as exc:
        errors.append(f"แถว {number}: {exc}")
    if not item["recipe_code"]:
        if not errors:
            errors.append(f"แถว {number}: กรุณาระบุ recipe_code")
    elif item["recipe_code"] in by_code:
        errors.append(f"แถว {number}: recipe_code {item['recipe_code']} ซ้ำกับแถว "
                      f"{by_code[item['recipe_code']]['row']} (หนึ่งสูตรต่อหนึ่งแถว)")
    else:
        by_code[item["recipe_code"]] = item
    return item


def _ingredient_line(number: int, values: dict, by_code: dict, lines: dict) -> str | None:
    """Add the row to its recipe; returns an error if the row belongs to no recipe in the file."""
    raw = values["recipe_code"]
    code = raw.strip() if isinstance(raw, str) else raw
    item = by_code.get(code)
    if item is None:
        return f"Sheet {INGREDIENT_SHEET} แถว {number}: ไม่พบ recipe_code {code} ใน Sheet {RECIPE_SHEET}"
    try:
        if message := _formula_error(values):
            raise ValueError(message)
        line_no = _number("line_no", values["line_no"])
        if line_no is not None and (line_no != line_no.to_integral_value() or line_no < 1):
            raise ValueError("line_no: ต้องเป็นจำนวนเต็มตั้งแต่ 1")
        lines.setdefault(code, []).append({
            "row": number, "line_no": None if line_no is None else int(line_no),
            "material_code": _text("material_code", values["material_code"]),
            "quantity": _number("quantity", values["quantity"]),
            "unit_code": _text("unit_code", values["unit_code"]),
            "yield_factor": _number("yield", values.get("yield")),
            "note": _text("note", values.get("note")),
        })
    except ValueError as exc:
        item["errors"].append(f"Sheet {INGREDIENT_SHEET} แถว {number}: {exc}")
    return None


def _attach_lines(item: dict, lines: list[dict]) -> None:
    numbered = [line["line_no"] for line in lines if line["line_no"] is not None]
    for line_no in sorted({n for n in numbered if numbered.count(n) > 1}):
        item["errors"].append(f"Sheet {INGREDIENT_SHEET}: line_no {line_no} ของ {item['recipe_code']} ซ้ำ")
    ordered = sorted(enumerate(lines), key=lambda pair: (pair[1]["line_no"] is None,
                                                         pair[1]["line_no"] or 0, pair[0]))
    if item["draft"]:
        item["draft"]["ingredients"] = [
            {key: line[key] for key in ("material_code", "quantity", "unit_code", "yield_factor", "note")}
            for _, line in ordered]
