"""One-page A4 recipe sheet (header with yield/unit cost/photo, ingredients, instructions, notes).

Rendered with Chromium. The result is always exactly one page: if the content is taller than the page,
the whole sheet is scaled down (CSS transform, no lower bound) to the largest scale that fits, and only
page 1 is printed. Below READABLE_SCALE the text gets very small, so a warning is logged.
Call render_recipe_pdf from a worker thread or a plain synchronous program.
"""

import asyncio
import base64
import html
import logging
import sys

from playwright.async_api import async_playwright

from app.services.recipe_costing import to_decimal

MARGIN_MM = 8
PX_PER_MM = 96 / 25.4
CONTENT_WIDTH = (210 - 2 * MARGIN_MM) * PX_PER_MM
CONTENT_HEIGHT = (297 - 2 * MARGIN_MM) * PX_PER_MM
# Fixed page box, kept slightly under the printable height so print rounding never spills onto page 2.
PAGE_HEIGHT = CONTENT_HEIGHT - 4
READABLE_SCALE = 0.4
logger = logging.getLogger("app.services.recipe_pdf")
STATUS = {"DRAFT": "ร่าง", "PUBLISHED": "ใช้งาน", "DISCARDED": "ยกเลิก"}
TYPE = {"CENTRAL_KITCHEN": "ครัวกลาง", "BRANCH": "สาขา"}

STYLE = """
html, body { margin: 0; overflow: hidden; }
.page { overflow: hidden; }
.sheet { transform-origin: 0 0; }
body { font-family: "Sarabun", Tahoma, "Loma", "Garuda", Arial, sans-serif; font-size: 11px; color: #1f2a33;
       -webkit-print-color-adjust: exact; print-color-adjust: exact; }
.sheet { display: flex; flex-direction: column; gap: 10px; box-sizing: border-box; }
.top { display: flex; gap: 14px; align-items: stretch; border-bottom: 2px solid #1f4e6b; padding-bottom: 10px; }
.info { flex: 1; min-width: 0; }
.meta { color: #5b6b78; font-size: 10px; }
h1 { font-size: 22px; margin: 2px 0 8px; line-height: 1.25; word-break: break-word; }
h2 { font-size: 13px; margin: 0 0 4px; color: #1f4e6b; }
.facts { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px; }
.fact { border: 1px solid #c9d6df; border-radius: 6px; padding: 5px 8px; background: #f5f8fa; }
.fact .label { color: #5b6b78; font-size: 10px; }
.fact .value { font-size: 15px; font-weight: bold; word-break: break-word; }
.fact.cost .value { color: #b03a00; }
.costnote { margin-top: 6px; color: #5b6b78; font-size: 10px; }
.warn { margin-top: 4px; color: #b42318; font-size: 10px; }
.photo { flex: 0 0 52mm; height: 52mm; border: 1px solid #c9d6df; border-radius: 6px; overflow: hidden;
         display: flex; align-items: center; justify-content: center; background: #fff; }
.photo img { max-width: 100%; max-height: 100%; object-fit: contain; }
table { border-collapse: collapse; width: 100%; }
th, td { border: 1px solid #aabac7; padding: 3px 5px; text-align: left; vertical-align: top; }
th { background: #e3edf3; font-size: 10px; }
td.num, th.num { text-align: right; white-space: nowrap; }
tbody tr:nth-child(even) { background: #f5f8fa; }
tfoot td { font-weight: bold; background: #eef3f6; }
.box { display: flex; flex-direction: column; }
.box.instructions { flex: 2 1 auto; }
.box.notes { flex: 1 1 auto; }
.frame { flex: 1; border: 1px solid #aabac7; border-radius: 4px; padding: 6px 10px; white-space: pre-line;
         word-break: break-word; }
.instructions .frame { min-height: 40mm; }
.notes .frame { min-height: 22mm; }
ol { margin: 0; padding-left: 20px; }
li { margin-bottom: 3px; }
.foot { color: #8a99a6; font-size: 9px; text-align: right; }
"""


def _e(value) -> str:
    return html.escape("" if value is None else str(value))


def money(value) -> str:
    return "-" if value is None else f"{to_decimal(value):,.2f}"


def qty(value) -> str:
    if value is None:
        return "-"
    text = f"{to_decimal(value):,.6f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _yield(line: dict):
    value = line.get("yieldFactor")
    return None if value in (None, "") or to_decimal(value) == 1 else to_decimal(value)


def build_recipe_html(data: dict) -> str:
    """data: recipe, version, cost, branch_name, image (bytes, content_type) | None, generated_at, generated_by,
    display_names ({material code: PDF name}, optional)."""
    recipe, version, cost = data["recipe"], data["version"], data["cost"]
    formula = version["formula_json"] or {}
    ingredients = formula.get("ingredients") or []
    cost_lines = {line["line_no"]: line for line in cost["lines"]}
    unit = version["output_unit_code"]
    with_yield = any(_yield(line) is not None for line in ingredients)
    with_usage = any((line.get("usageText") or "").strip() for line in ingredients)
    display_names = data.get("display_names") or {}

    meta = [recipe["recipe_code"], f"V{version['version_no']}", STATUS.get(version["status"], version["status"]),
            f"สูตร{TYPE.get(recipe['recipe_type'], recipe['recipe_type'])}"]
    if recipe["recipe_type"] == "BRANCH":
        meta.append(f"สาขา {recipe['branch_key']}" if recipe["branch_key"] else "ทุกสาขา (มาตรฐาน)")
    if version.get("effective_from"):
        meta.append(f"มีผล {version['effective_from']:%d/%m/%Y}")
    if recipe.get("output_material_code"):
        meta.append(f"ผลผลิต {recipe['output_material_code']}")

    unit_cost = f"{money(cost['unit_cost'])} บาท" if cost["unit_cost"] is not None else "-"
    branch = data.get("branch_name") or (f"สาขา {cost['cost_branch_key']}" if cost.get("cost_branch_key") else None)
    cost_note = f"คิดต้นทุน ณ {cost['cost_date']:%d/%m/%Y}" + (f" · {branch}" if branch else "")
    cost_note += f" · ต้นทุนรวม {money(cost['total_cost'])} บาท"
    missing = [f"{line['material_name'] or line['material_code']} ({line['missing_reason']})"
               for line in cost["lines"] if line.get("missing_reason")]

    parts = ['<!doctype html><html lang="th"><head><meta charset="utf-8">',
             f"<title>{_e(version['recipe_name'])}</title><style>{STYLE}</style></head><body>",
             '<div class="page"><div class="sheet">', '<div class="top"><div class="info">',
             f'<div class="meta">{_e(" · ".join(meta))}</div>', f"<h1>{_e(version['recipe_name'])}</h1>",
             '<div class="facts">',
             f'<div class="fact"><div class="label">ปริมาณผลผลิต</div><div class="value">'
             f"{_e(qty(version['output_quantity']))}</div></div>",
             f'<div class="fact"><div class="label">หน่วยผลิต</div><div class="value">{_e(unit)}</div></div>',
             f'<div class="fact cost"><div class="label">ต้นทุนต่อ {_e(unit)}</div><div class="value">'
             f"{_e(unit_cost)}</div></div>",
             "</div>", f'<div class="costnote">{_e(cost_note)}</div>']
    if missing:
        parts.append(f'<div class="warn">ต้นทุนยังไม่ครบ: {_e(", ".join(missing))}</div>')
    parts.append("</div>")
    if data.get("image"):
        content, content_type = data["image"]
        parts.append(f'<div class="photo"><img alt="" src="data:{_e(content_type)};base64,'
                     f'{base64.b64encode(content).decode()}"></div>')
    parts.append("</div>")

    headers = ["#", "รหัส", "วัตถุดิบ", ("ปริมาณ", "num"), "หน่วย"]
    if with_usage:
        headers.append("หน่วยใช้")
    if with_yield:
        headers += [("Yield", "num"), ("ใช้จริง (หน่วยฐาน)", "num")]
    headers += [("ต้นทุน (บาท)", "num"), "หมายเหตุ"]
    parts.append(f'<div><h2>วัตถุดิบ ({len(ingredients)} รายการ)</h2><table><thead><tr>')
    for header in headers:
        label, cls = header if isinstance(header, tuple) else (header, "")
        parts.append(f'<th class="{cls}">{_e(label)}</th>')
    parts.append("</tr></thead><tbody>")
    for index, line in enumerate(ingredients, 1):
        costed = cost_lines.get(line["lineNo"], {})
        name = display_names.get(line["materialCode"]) or line["materialName"]
        cells = [(index, "num"), (line["materialCode"], ""), (name, ""),
                 (qty(line["quantity"]), "num"), (line["unitCode"], "")]
        if with_usage:
            cells.append((line.get("usageText") or "", ""))
        if with_yield:
            factor = _yield(line)
            cells += [(qty(factor) if factor is not None else "-", "num"),
                      (f"{qty(costed.get('base_quantity'))} {line['baseUnit']}", "num")]
        cells += [(money(costed.get("line_cost")), "num"), (line.get("note") or "", "")]
        parts.append("<tr>" + "".join(f'<td class="{cls}">{_e(value)}</td>' for value, cls in cells) + "</tr>")
    if not ingredients:
        parts.append(f'<tr><td colspan="{len(headers)}">-</td></tr>')
    parts.append(f'</tbody><tfoot><tr><td colspan="{len(headers) - 2}">ค่าวัตถุดิบรวม</td>'
                 f'<td class="num">{money(cost["material_cost"])}</td><td></td></tr></tfoot></table></div>')

    instructions = [step for step in formula.get("instructions") or [] if str(step).strip()]
    steps = "<ol>" + "".join(f"<li>{_e(step)}</li>" for step in instructions) + "</ol>" if instructions else ""
    parts.append(f'<div class="box instructions"><h2>วิธีทำ</h2><div class="frame">{steps}</div></div>')
    parts.append(f'<div class="box notes"><h2>หมายเหตุ</h2><div class="frame">{_e(formula.get("note"))}</div></div>')
    parts.append(f'<div class="foot">พิมพ์เมื่อ {data["generated_at"]:%d/%m/%Y %H:%M} โดย {_e(data["generated_by"])}'
                 "</div></div></div></body></html>")
    return "".join(parts)


# Lay the sheet out at (page width / scale) and shrink it by `scale`; returns the unscaled layout height.
FIT_SCRIPT = """({scale, width, height, minHeight}) => {
  const page = document.querySelector('.page'), sheet = document.querySelector('.sheet');
  page.style.width = width + 'px';
  page.style.height = height + 'px';
  sheet.style.width = (width / scale) + 'px';
  sheet.style.transform = `scale(${scale})`;
  sheet.style.minHeight = minHeight + 'px';
  return sheet.offsetHeight;
}"""


async def _render(document: str) -> bytes:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        try:
            page = await browser.new_page()
            await page.route("**/*", lambda route: route.abort())
            await page.emulate_media(media="print")
            await page.set_viewport_size({"width": round(CONTENT_WIDTH) + 1, "height": round(CONTENT_HEIGHT) + 1})
            await page.set_content(document, wait_until="load")

            async def layout(scale: float, min_height: float = 0) -> float:
                return await page.evaluate(FIT_SCRIPT, {"scale": scale, "width": CONTENT_WIDTH,
                                                        "height": PAGE_HEIGHT, "minHeight": min_height})

            async def fits(scale: float) -> bool:
                return await layout(scale) * scale <= PAGE_HEIGHT * 0.985

            scale = 1.0
            if not await fits(scale):
                # A wider layout is never taller, so this usually fits; halve until it does, then search upward.
                low, high = PAGE_HEIGHT / await layout(1.0), 1.0
                while low > 1e-3 and not await fits(low):
                    high, low = low, low / 2
                for _ in range(8):
                    middle = (low + high) / 2
                    low, high = (middle, high) if await fits(middle) else (low, middle)
                scale = low
                if scale < READABLE_SCALE:
                    logger.warning("Recipe PDF content is very long; shrunk to %.0f%% to fit one page", scale * 100)
            # Stretch the instruction/note frames to fill the rest of the page.
            await layout(scale, PAGE_HEIGHT / scale)
            margin = f"{MARGIN_MM}mm"
            return await page.pdf(format="A4", print_background=True, page_ranges="1",
                                  margin={"top": margin, "right": margin, "bottom": margin, "left": margin})
        finally:
            await browser.close()


def render_recipe_pdf(data: dict) -> bytes:
    document = build_recipe_html(data)
    # Uvicorn may install a selector loop on Windows, which cannot start the browser subprocess.
    loop = asyncio.ProactorEventLoop() if sys.platform == "win32" else asyncio.new_event_loop()
    try:
        return loop.run_until_complete(asyncio.wait_for(_render(document), timeout=60))
    finally:
        loop.close()


__all__ = ["build_recipe_html", "render_recipe_pdf"]