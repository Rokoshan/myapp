import unittest
from io import BytesIO
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

from app.recipe_api import get_recipe_service, router
from app.repositories.recipe_repository import RecipeRepository
from app.services import recipe_excel


def display_names_bytes(rows, headers=("material_code", "display_name")):
    workbook = Workbook()
    workbook.active.title = "display_names"
    for row in (headers, *rows):
        workbook.active.append(row)
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


class DisplayNameImportTest(unittest.TestCase):
    def test_trim_names_preserve_codes_and_allow_shared_names(self):
        items = recipe_excel.parse_display_names(display_names_bytes(
            [[" 001 ", " น้ำปลา "], [None, None], ["002", "น้ำปลา"]]))
        self.assertEqual([(item["row"], item["material_code"], item["display_name"], item["errors"])
                          for item in items], [(2, "001", "น้ำปลา", []), (4, "002", "น้ำปลา", [])])

    def test_reject_duplicate_numeric_blank_formula_and_long_cells(self):
        items = recipe_excel.parse_display_names(display_names_bytes(
            [["A", "First"], ["A", "Second"], [123, "Numeric"], ["B", None],
             ["C", "=A1"], ["D", "x" * 256]]))
        self.assertTrue(all(item["errors"] for item in items))
        self.assertIn("ซ้ำ", items[0]["errors"][0])
        self.assertIn("Text", items[2]["errors"][0])

    def test_bad_file_shape_and_empty_template(self):
        for content in (b"bad xlsx", display_names_bytes([["A"]], ("material_code",)),
                        recipe_excel.display_names_template_bytes()):
            with self.subTest(), self.assertRaises(recipe_excel.ExcelRecipeError):
                recipe_excel.parse_display_names(content)

    def test_preview_commit_and_revalidation(self):
        api = FastAPI()
        api.include_router(router)
        service = MagicMock()
        service.actor = "editor"
        service.ingredients.find_ingredients.return_value = {"001": {"name": "Brand A"}, "002": {"name": "Brand B"}}
        service.repo.display_names.return_value = {"001": "Old name"}
        api.dependency_overrides[get_recipe_service] = lambda: service
        content = display_names_bytes([["001", "น้ำปลา"], ["002", "น้ำปลา"]])
        with TestClient(api) as client:
            template = client.get("/api/v1/recipe-display-names/template.xlsx")
            self.assertEqual(template.status_code, 200)
            self.assertEqual(load_workbook(BytesIO(template.content)).sheetnames, ["display_names"])
            for action in ("preview", "commit"):
                response = client.post(f"/api/v1/recipe-display-names/import/{action}",
                                       files={"file": ("names.xlsx", content)})
                self.assertEqual(response.status_code, 200, response.text)
                result = response.json()
                self.assertEqual(result["valid"], 2)
                self.assertEqual(result["items"][0]["previous_name"], "Old name")
                self.assertEqual(result["committed"], action == "commit")
                if action == "preview":
                    service.repo.save_display_name_rows.assert_not_called()
            service.repo.save_display_name_rows.assert_called_once()
            self.assertEqual(service.repo.save_display_name_rows.call_args.args[1], "editor")
            service.repo.save_display_name_rows.reset_mock()
            service.ingredients.find_ingredients.return_value = {"001": {"name": "Brand A"}}
            response = client.post("/api/v1/recipe-display-names/import/preview",
                                   files={"file": ("names.xlsx", content)})
            self.assertEqual(response.json()["invalid"], 1)
            response = client.post("/api/v1/recipe-display-names/import/commit",
                                   files={"file": ("names.xlsx", content)})
            self.assertEqual(response.status_code, 422)
            service.repo.save_display_name_rows.assert_not_called()

    def test_bulk_save_is_atomic_and_manual_save_uses_same_upsert(self):
        connection = MagicMock()
        connection.in_transaction = False
        repo = RecipeRepository(connection)
        rows = [{"material_code": "A", "display_name": "Name"}, {"material_code": "B", "display_name": "Name"}]
        with patch.object(repo, "ensure_display_names_table"), patch.object(repo, "_execute") as execute:
            repo.save_display_names("Name", ["A", "B", "A"], "editor")
            self.assertEqual([call.args[1] for call in execute.call_args_list],
                             [("A", "Name", "editor"), ("B", "Name", "editor")])
            connection.commit.assert_called_once()
            connection.reset_mock()
            execute.side_effect = [None, RuntimeError("write failed")]
            with self.assertRaisesRegex(RuntimeError, "write failed"):
                repo.save_display_name_rows(rows, "editor")
            connection.commit.assert_not_called()
            connection.rollback.assert_called_once()
