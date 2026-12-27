import re
import base64
import tempfile
import unittest
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from app.services.recipe_pdf import build_recipe_html, render_recipe_pdf


def sheet(ingredients, instructions=(), note=None, image=None):
    return {
        "recipe": {"recipe_code": "R1", "recipe_type": "BRANCH", "branch_key": None, "output_material_code": None},
        "version": {"recipe_name": "ตำไทย <b>", "version_no": 2, "status": "DRAFT", "effective_from": None,
                    "output_quantity": Decimal("1"), "output_unit_code": "PORTION",
                    "formula_json": {"ingredients": ingredients, "instructions": list(instructions), "note": note}},
        "image": image, "generated_at": datetime(2026, 12, 7, 22, 0), "generated_by": "u"}


LINE = {"lineNo": 1, "materialCode": "RM-1", "materialName": "มะละกอ", "quantity": "150", "unitCode": "G",
        "baseUnit": "KG", "factorToBase": "0.001", "note": None}


class RecipeSheetHtmlTest(unittest.TestCase):
    def test_branch_logo_above_title_and_metadata_in_footer(self):
        data = sheet([LINE])
        data["recipe"]["recipe_code"] = "R<&1"
        data["generated_by"] = "u<&"
        html = build_recipe_html(data)
        self.assertIn('<div class="foot">R&lt;&amp;1 V2 พิมพ์เมื่อ 07/12/2026 22:00 โดย u&lt;&amp;</div>', html)
        self.assertNotIn('<div class="meta">', html)
        self.assertLess(html.index('<img class="logo"'), html.index("<h1>"))
        self.assertGreater(html.index('<div class="foot">'), html.index('<div class="box notes">'))
        self.assertIn('alt="Have a Zeed" src="data:image/jpeg;base64,', html)

    def test_central_kitchen_keeps_existing_header_and_footer(self):
        data = sheet([LINE])
        data["recipe"].update(recipe_type="CENTRAL_KITCHEN", output_material_code="SAUCE-A")
        html = build_recipe_html(data)
        self.assertIn('<div class="meta">R1 · V2 · ร่าง · สูตรครัวกลาง · ผลผลิต SAUCE-A</div>', html)
        self.assertNotIn('<img class="logo"', html)
        self.assertIn('<div class="foot">พิมพ์เมื่อ 07/12/2026 22:00 โดย u</div>', html)

    def test_external_logo_supports_both_extensions_and_updates(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
                "os.environ", {"RECIPE_PDF_LOGO_DIR": directory}):
            logo_dir = Path(directory)
            for name, content in (("haveazeed.jpeg", b"first"), ("haveazeed.jpg", b"second")):
                path = logo_dir / name
                path.write_bytes(content)
                html = build_recipe_html(sheet([LINE]))
                self.assertIn(f'data:image/jpeg;base64,{base64.b64encode(content).decode()}', html)
                path.unlink()

    def test_jpg_takes_precedence_if_both_logos_exist(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
                "os.environ", {"RECIPE_PDF_LOGO_DIR": directory}):
            logo_dir = Path(directory)
            (logo_dir / "haveazeed.jpeg").write_bytes(b"jpeg")
            (logo_dir / "haveazeed.jpg").write_bytes(b"jpg")
            html = build_recipe_html(sheet([LINE]))
            self.assertIn(f'data:image/jpeg;base64,{base64.b64encode(b"jpg").decode()}', html)

    def test_missing_logo_is_not_silently_omitted(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
                "os.environ", {"RECIPE_PDF_LOGO_DIR": directory}):
            with self.assertRaisesRegex(FileNotFoundError, "haveazeed.jpg or haveazeed.jpeg"):
                build_recipe_html(sheet([LINE]))

    def test_empty_instructions_and_note_still_get_frames(self):
        html = build_recipe_html(sheet([{**LINE, "yieldFactor": None}]))
        self.assertIn('<h2>วิธีทำ</h2><div class="frame"></div>', html)
        self.assertIn('<h2>หมายเหตุ</h2><div class="frame"></div>', html)
        self.assertIn("ตำไทย &lt;b&gt;", html)

    def test_shows_fixed_columns_and_no_costs(self):
        html = build_recipe_html(sheet([{**LINE, "yieldFactor": "0.8"}], ["ตำ", " "], "เผ็ดน้อย",
                                       image=(b"\xff\xd8\xff", "image/jpeg")))
        headers = re.findall(r"<th[^>]*>([^<]*)</th>", html)
        self.assertEqual(headers, ["รหัส", "วัตถุดิบ", "ปริมาณ", "หน่วย", "หน่วยใช้", "หมายเหตุ"])
        text_content = re.sub(r"<[^>]*>", "", html)
        for text in ("บาท", "ต้นทุน", "Yield", "KG"):
            self.assertNotIn(text, text_content)
        self.assertIn("<ol><li>ตำ</li></ol>", html)
        self.assertIn("data:image/jpeg;base64,/9j/", html)

    def test_display_name_and_usage_text(self):
        data = sheet([{**LINE, "usageText": "2 ทัพพี"}])
        data["display_names"] = {"RM-1": "มะละกอสับ"}
        html = build_recipe_html(data)
        self.assertIn("<th class=\"\">หน่วยใช้</th>", html)
        self.assertIn("<td class=\"\">2 ทัพพี</td>", html)
        self.assertIn("มะละกอสับ", html)
        self.assertNotIn("<td class=\"\">มะละกอ</td>", html)


class RecipeSheetPdfTest(unittest.TestCase):
    def test_content_far_longer_than_a_page_still_prints_one_page(self):
        lines = [{**LINE, "lineNo": i} for i in range(1, 201)]
        data = sheet(lines, ["ขั้นตอนยาวมาก " * 140] * 100, "หมายเหตุ " * 220)
        pdf = render_recipe_pdf(data)
        self.assertEqual(len(re.findall(rb"/Type\s*/Page[^s]", pdf)), 1)
        self.assertIn(b"/Subtype /Image", pdf)


if __name__ == "__main__":
    unittest.main()
