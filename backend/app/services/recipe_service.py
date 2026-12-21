"""Recipe business rules (docs/recipe-costing/README.md) on top of RecipeRepository and MongoDB.

Raises RecipeError(status_code, detail); the API turns it into an HTTP error.
Output material costs of central kitchen recipes and standard branch recipes (branch_key NULL) are
published to ingredient_prices through recipe_outbox (source.type = "central_kitchen_recipe" /
"branch_recipe") and the material's document_transactions are repriced with
update_document_prices.reprice_material, like a manually entered price. ingredient_prices has no
branch dimension, so branch-specific recipes and branch costings stay in recipe_costings only.

When ingredient prices change (ingredient admin API, Excel import, POS direct receipts) the
recipes using those materials are recosted (recost_after_price_change); a changed recipe output
cascades to the recipes using it. Manual run: python -m app.services.recipe_service --recost CODE --from DATE
"""

import logging
import os
from datetime import date, datetime, timezone
from decimal import Decimal

from mysql.connector import IntegrityError

from app.repositories.recipe_repository import DUPLICATE_KEY, RecipeRepository, open_connection
from app.services import update_document_prices
from app.services.ingredient_admin import _decimal, effective_at
from app.services.recipe_costing import (
    CALCULATION_VERSION, THAI_TZ, CostCalculator, details_json, find_unit, plain,
)

logger = logging.getLogger("app.services.recipe_service")

CK = "CENTRAL_KITCHEN"
BRANCH = "BRANCH"
CK_PRICE_SOURCE = "central_kitchen_recipe"
BRANCH_PRICE_SOURCE = "branch_recipe"
SYNC_ENV = "RECIPE_SYNC_CK_PRICES"
OUTBOX_MAX_ATTEMPTS = 5
MAX_RECOST_ROUNDS = 12
IMAGE_MAX_BYTES = 5 * 1024 * 1024


class RecipeError(Exception):
    def __init__(self, status_code: int, detail):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def thai_today() -> date:
    return datetime.now(THAI_TZ).date()


def sync_enabled() -> bool:
    return os.environ.get(SYNC_ENV, "true").strip().lower() not in ("0", "false", "no", "off")


def price_source(recipe: dict) -> str | None:
    """ingredient_prices source.type for the recipe's output material, None if it is not exported."""
    if not recipe["output_material_code"]:
        return None
    if recipe["recipe_type"] == CK:
        return CK_PRICE_SOURCE
    return BRANCH_PRICE_SOURCE if recipe["branch_key"] is None else None


def _duplicate(exc: IntegrityError) -> bool:
    return getattr(exc, "errno", None) == DUPLICATE_KEY


def image_type(content: bytes) -> str | None:
    """Content type from the file signature (the client's type and filename are not trusted)."""
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    return None


# --- formula -------------------------------------------------------------------------------------

def build_formula(draft: dict, recipe: dict, ingredient_repository) -> dict:
    """Validate a DraftInput against MongoDB and return formula_json with name/unit snapshots.

    Also normalizes draft["output_unit_code"] to the unit code of the output material.
    """
    lines = draft["ingredients"]
    codes = sorted({line["material_code"] for line in lines} | {recipe["output_material_code"]} - {None})
    found = ingredient_repository.find_ingredients(codes) if codes else {}
    errors = []
    output_code = recipe["output_material_code"]
    if output_code:
        output = found.get(output_code)
        unit = find_unit(output, draft["output_unit_code"]) if output else None
        if output is None:
            errors.append(f"ไม่พบวัตถุดิบผลผลิต {output_code} ใน ingredients")
        elif unit is None:
            errors.append(f"หน่วยผลผลิต {draft['output_unit_code']} ไม่ใช่หน่วยของ {output_code} "
                          f"(มี: {', '.join(u['code'] for u in output.get('units') or [])})")
        else:
            draft["output_unit_code"] = unit[0]
    ingredients = []
    for number, line in enumerate(lines, start=1):
        code = line["material_code"]
        ingredient = found.get(code)
        if code == output_code:
            errors.append(f"บรรทัด {number}: ใช้ผลผลิตของสูตรตัวเอง ({code}) เป็นวัตถุดิบไม่ได้")
            continue
        if ingredient is None:
            errors.append(f"บรรทัด {number}: ไม่พบวัตถุดิบ {code}")
            continue
        unit = find_unit(ingredient, line["unit_code"])
        if unit is None:
            errors.append(f"บรรทัด {number}: หน่วย {line['unit_code']} ไม่ใช่หน่วยของ {code} "
                          f"(มี: {', '.join(u['code'] for u in ingredient.get('units') or [])})")
            continue
        ingredients.append({
            "lineNo": number, "materialCode": code, "materialName": ingredient.get("name") or code,
            "quantity": plain(line["quantity"]), "unitCode": unit[0], "baseUnit": ingredient["baseUnit"],
            "factorToBase": plain(unit[2]), "yieldFactor": plain(line.get("yield_factor")),
            "note": line.get("note"), "usageText": line.get("usage_text"),
        })
    if errors:
        raise RecipeError(422, errors)
    return {"ingredients": ingredients, "instructions": draft["instructions"], "note": draft.get("note")}


def _draft_from_version(version: dict) -> dict:
    formula = version["formula_json"]
    return {
        "recipe_name": version["recipe_name"], "output_quantity": version["output_quantity"],
        "output_unit_code": version["output_unit_code"], "instructions": formula.get("instructions") or [],
        "note": formula.get("note"), "change_note": version.get("change_note"),
        "ingredients": [{"material_code": line["materialCode"], "quantity": line["quantity"],
                         "unit_code": line["unitCode"], "yield_factor": line.get("yieldFactor"),
                         "note": line.get("note"), "usage_text": line.get("usageText")}
                        for line in formula.get("ingredients") or []],
    }


# --- service -------------------------------------------------------------------------------------

class RecipeService:
    def __init__(self, repository: RecipeRepository, ingredient_repository, actor: str, images=None):
        self.repo = repository
        self.ingredients = ingredient_repository
        self.actor = actor
        self.images = images

    # lookups

    def search_ingredients(self, q: str | None, codes: list[str] | None, limit: int) -> list[dict]:
        if codes:
            found = self.ingredients.find_ingredients(codes)
            docs = [found[code] for code in codes if code in found]
        elif q and q.strip():
            docs = self.ingredients.search_ingredients(q, limit)
        else:
            docs = []
        return [{
            "code": doc["code"], "name": doc.get("name") or doc["code"], "baseUnit": doc.get("baseUnit"),
            "active": doc.get("active", True) is not False,
            "units": [{"code": u["code"], "name": u.get("name") or u["code"], "factorToBase": plain(u["factorToBase"])}
                      for u in doc.get("units") or []],
        } for doc in docs]

    # recipes

    def _recipe(self, recipe_id: int, *, for_update: bool = False) -> dict:
        recipe = self.repo.get_recipe(recipe_id, for_update=for_update)
        if recipe is None:
            raise RecipeError(404, f"ไม่พบสูตร id {recipe_id}")
        return recipe

    def recipe_detail(self, recipe_id: int) -> dict:
        return {**self._recipe(recipe_id), "versions": self.repo.list_versions(recipe_id)}

    def _validate_new_recipe(self, data: dict) -> None:
        recipe_type, branch_key, output = data["recipe_type"], data["branch_key"], data["output_material_code"]
        if recipe_type == CK and (branch_key is not None or output is None):
            raise RecipeError(422, "สูตรครัวกลางต้องมี output_material_code และไม่มี branch_key")
        if branch_key is not None and not self.repo.branch_exists(branch_key):
            raise RecipeError(422, f"ไม่พบสาขา {branch_key}")
        if output is not None and not self.ingredients.find_ingredients([output]):
            raise RecipeError(422, f"ไม่พบวัตถุดิบผลผลิต {output} ใน ingredients")

    def create_recipe(self, data: dict) -> dict:
        recipe_type, branch_key, output = data["recipe_type"], data["branch_key"], data["output_material_code"]
        self._validate_new_recipe(data)
        try:
            with self.repo.transaction():
                if output is not None:
                    self._check_producers(recipe_type, branch_key, output)
                recipe_id = self.repo.insert_recipe(
                    recipe_code=data["recipe_code"], recipe_type=recipe_type, branch_key=branch_key,
                    output_material_code=output, created_by=self.actor)
        except IntegrityError as exc:
            if not _duplicate(exc):
                raise
            if self.repo.get_recipe_by_code(data["recipe_code"]):
                raise RecipeError(409, f"รหัสสูตร {data['recipe_code']} มีอยู่แล้ว") from exc
            raise RecipeError(409, f"มีสูตรที่ผลิต {output} ในขอบเขตเดียวกันอยู่แล้ว") from exc
        logger.info("Recipe created id=%s code=%s type=%s branch=%s output=%s",
                    recipe_id, data["recipe_code"], recipe_type, branch_key, output)
        return self._recipe(recipe_id)

    def _check_producers(self, recipe_type: str, branch_key: str | None, output: str, *,
                         for_update: bool = True, others: tuple = ()) -> None:
        for other in (*self.repo.producers_of(output, for_update=for_update), *others):
            if other["output_material_code"] != output:
                continue
            same_scope = other["branch_key"] == branch_key
            ck_conflict = (other["recipe_type"] == CK and branch_key is not None) or \
                          (recipe_type == CK and other["branch_key"] is not None)
            if same_scope or ck_conflict:
                raise RecipeError(409, f"วัตถุดิบ {output} มีสูตรผลิตอยู่แล้ว ({other['recipe_code']})")

    # Excel import (app/services/recipe_excel.py parses the file, the API validates field formats)

    def import_recipes(self, items: list[dict], *, commit: bool) -> dict:
        """Check every recipe of an import; with commit=True create the recipe (if new) and a DRAFT for
        each valid one, each in its own transaction. Recipes with errors are skipped, never published.
        items: {row, recipe_code, recipe, draft, effective_from, errors} with recipe/draft already
        validated as RecipeCreate/DraftIn (errors non-empty otherwise)."""
        results, new_recipes = [], []
        for item in items:
            recipe_data, draft = item["recipe"], item["draft"]
            result = {
                "row": item["row"], "recipe_code": item["recipe_code"],
                "recipe_name": draft.get("recipe_name"), "recipe_type": recipe_data.get("recipe_type"),
                "branch_key": recipe_data.get("branch_key"),
                "output_material_code": recipe_data.get("output_material_code"),
                "ingredient_count": len(draft.get("ingredients") or []),
                "effective_from": item["effective_from"], "action": None, "errors": list(item["errors"]),
                "cost": None, "recipe_id": None, "version_id": None,
            }
            results.append(result)
            if result["errors"]:
                continue
            try:
                existing, recipe, formula = self._import_check(recipe_data, draft, new_recipes)
                result["action"] = "NEW_VERSION" if existing else "CREATE_RECIPE"
                if not draft.get("change_note"):
                    proposed = f" (เสนอวันที่มีผล {item['effective_from']})" if item["effective_from"] else ""
                    draft["change_note"] = f"นำเข้าจาก Excel{proposed}"
                if existing is None:
                    new_recipes.append(recipe)
                if commit:
                    result["recipe_id"], result["version_id"] = self._import_save(existing, recipe, draft,
                                                                                  formula)
                else:
                    result["cost"] = self._import_cost(recipe, draft, formula, item["effective_from"])
            except RecipeError as exc:
                result["errors"] += exc.detail if isinstance(exc.detail, list) else [exc.detail]
        valid = sum(1 for result in results if not result["errors"])
        if commit:
            logger.info("Recipe Excel import saved=%s rejected=%s", valid, len(results) - valid)
        return {"committed": commit, "total": len(results), "valid": valid, "invalid": len(results) - valid,
                "items": results}

    def _import_check(self, data: dict, draft: dict, new_recipes: list[dict]) -> tuple[dict | None, dict, dict]:
        existing = self.repo.get_recipe_by_code(data["recipe_code"])
        if existing is not None:
            changed = [key for key in ("recipe_type", "branch_key", "output_material_code")
                       if existing[key] != data[key]]
            if changed:
                raise RecipeError(422, "สูตรนี้มีอยู่แล้วและ " + ", ".join(
                    f"{key} ไม่ตรงกับเดิม ({existing[key] or 'ว่าง'})" for key in changed))
            draft_version = self.repo.draft_of(existing["id"])
            if draft_version is not None:
                raise RecipeError(409, f"สูตรนี้มีร่าง V{draft_version['version_no']} อยู่แล้ว "
                                       "กรุณา Publish หรือยกเลิกร่างก่อนนำเข้า")
            recipe = existing
        else:
            self._validate_new_recipe(data)
            if data["output_material_code"] is not None:
                self._check_producers(data["recipe_type"], data["branch_key"], data["output_material_code"],
                                      for_update=False, others=tuple(new_recipes))
            recipe = {**data, "id": None}
        return existing, recipe, build_formula(draft, recipe, self.ingredients)

    def _import_cost(self, recipe: dict, draft: dict, formula: dict, effective_from: date | None) -> dict:
        version_no = self.repo.next_version_no(recipe["id"]) if recipe["id"] else 1
        version = {"id": None, "version_no": version_no, "output_unit_code": draft["output_unit_code"]}
        branch = recipe["branch_key"] if recipe["recipe_type"] != CK else None
        cost = self._calculate(recipe, version, effective_from or thai_today(), branch, formula,
                               draft["output_quantity"])
        return {key: cost[key] for key in ("version_no", "cost_date", "cost_branch_key", "total_cost",
                                           "unit_cost", "output_unit_code", "is_complete")} | {
            "missing": [line["material_code"] for line in cost["lines"] if line["missing_reason"]]}

    def _import_save(self, existing: dict | None, recipe: dict, draft: dict, formula: dict) -> tuple[int, int]:
        try:
            with self.repo.transaction():
                if existing is None:
                    if recipe["output_material_code"] is not None:
                        self._check_producers(recipe["recipe_type"], recipe["branch_key"],
                                              recipe["output_material_code"])
                    recipe_id = self.repo.insert_recipe(
                        recipe_code=recipe["recipe_code"], recipe_type=recipe["recipe_type"],
                        branch_key=recipe["branch_key"], output_material_code=recipe["output_material_code"],
                        created_by=self.actor)
                else:
                    recipe_id = existing["id"]
                locked = self._recipe(recipe_id, for_update=True)
                version_id = self._insert_draft(locked, draft, formula, None)
        except IntegrityError as exc:
            if not _duplicate(exc):
                raise
            raise RecipeError(409, "รหัสสูตรหรือผลผลิตนี้ถูกสร้างไปแล้วระหว่างนำเข้า กรุณาตรวจสอบใหม่") from exc
        logger.info("Recipe imported from Excel recipe=%s code=%s version=%s new=%s",
                    recipe_id, recipe["recipe_code"], version_id, existing is None)
        return recipe_id, version_id

    # versions

    def _version(self, version_id: int, *, for_update: bool = False) -> dict:
        version = self.repo.get_version(version_id, for_update=for_update)
        if version is None:
            raise RecipeError(404, f"ไม่พบเวอร์ชัน id {version_id}")
        return version

    def get_version(self, version_id: int) -> dict:
        version = self._version(version_id)
        version["image"] = self.images.find(version_id) if self.images is not None else None
        return version

    # menu images (one per version; only menu recipes of branches, editable while DRAFT)

    def _image_target(self, version_id: int) -> dict:
        """Lock the recipe and version; the version must be a DRAFT of a menu recipe."""
        version = self._version(version_id)
        recipe = self._recipe(version["recipe_id"], for_update=True)
        version = self._version(version_id, for_update=True)
        if recipe["recipe_type"] != BRANCH or recipe["output_material_code"]:
            raise RecipeError(422, "ใส่รูปได้เฉพาะสูตรสาขาที่ไม่มี output_material_code")
        if version["status"] != "DRAFT":
            raise RecipeError(409, f"V{version['version_no']} สถานะ {version['status']} แก้ไขรูปไม่ได้")
        return version

    def set_version_image(self, version_id: int, content: bytes) -> dict:
        if len(content) > IMAGE_MAX_BYTES:
            raise RecipeError(413, "รูปต้องมีขนาดไม่เกิน 5 MB")
        content_type = image_type(content)
        if content_type is None:
            raise RecipeError(422, "รองรับเฉพาะรูป JPG, PNG หรือ WebP")
        with self.repo.transaction():
            self._image_target(version_id)
            self.images.replace(version_id, content, content_type, f"version-{version_id}", self.actor)
        logger.info("Recipe image set version=%s type=%s bytes=%s", version_id, content_type, len(content))
        return self.get_version(version_id)

    def delete_version_image(self, version_id: int) -> dict:
        with self.repo.transaction():
            self._image_target(version_id)
            self.images.delete(version_id)
        logger.info("Recipe image deleted version=%s", version_id)
        return self.get_version(version_id)

    def version_image(self, version_id: int) -> tuple[bytes, dict]:
        found = self.images.read(version_id) if self.images is not None else None
        if found is None:
            raise RecipeError(404, "เวอร์ชันนี้ไม่มีรูป")
        return found

    def version_sheet(self, version_id: int, cost_date: date, branch: str | None) -> dict:
        """Data for the one-page recipe PDF: the saved version costed on cost_date, plus its menu image."""
        version = self._version(version_id)
        recipe = self._recipe(version["recipe_id"])
        branch = self._cost_branch(recipe, branch)
        found = self.images.read(version_id) if self.images is not None else None
        branch_name = next((row["branch_name"] for row in self.repo.list_branches()
                            if row["branch_key"] == branch), None) if branch else None
        codes = [line["materialCode"] for line in (version["formula_json"] or {}).get("ingredients") or []]
        return {"recipe": recipe, "version": version, "cost": self._calculate(recipe, version, cost_date, branch),
                "branch_name": branch_name, "image": (found[0], found[1]["content_type"]) if found else None,
                "display_names": self.repo.display_names(codes) if codes else {},
                "generated_at": datetime.now(THAI_TZ), "generated_by": self.actor}

    def _locked_draft(self, version_id: int, lock_version: int) -> tuple[dict, dict]:
        version = self._version(version_id)
        recipe = self._recipe(version["recipe_id"], for_update=True)  # lock order: recipe, then version
        version = self._version(version_id, for_update=True)
        if version["status"] != "DRAFT":
            raise RecipeError(409, f"V{version['version_no']} สถานะ {version['status']} แก้ไขไม่ได้")
        if version["lock_version"] != lock_version:
            raise RecipeError(409, "เวอร์ชันนี้ถูกแก้ไขโดยผู้อื่นแล้ว กรุณาโหลดใหม่")
        return recipe, version

    def _insert_draft(self, recipe: dict, draft: dict, formula: dict, copied_from: int | None) -> int:
        existing = self.repo.draft_of(recipe["id"])
        if existing is not None:
            raise RecipeError(409, f"สูตรนี้มีร่าง V{existing['version_no']} อยู่แล้ว (id {existing['id']})")
        try:
            return self.repo.insert_version(
                recipe_id=recipe["id"], version_no=self.repo.next_version_no(recipe["id"]), draft=draft,
                formula=formula, copied_from_version_id=copied_from, created_by=self.actor)
        except IntegrityError as exc:
            if _duplicate(exc):
                raise RecipeError(409, "มีร่างหรือเลขเวอร์ชันนี้อยู่แล้ว กรุณาโหลดใหม่") from exc
            raise

    def create_draft(self, recipe_id: int, draft: dict) -> dict:
        recipe = self._recipe(recipe_id)
        formula = build_formula(draft, recipe, self.ingredients)
        with self.repo.transaction():
            recipe = self._recipe(recipe_id, for_update=True)
            version_id = self._insert_draft(recipe, draft, formula, None)
        logger.info("Recipe draft created recipe=%s version=%s", recipe_id, version_id)
        return self.get_version(version_id)

    def update_draft(self, version_id: int, draft: dict, lock_version: int) -> dict:
        recipe = self._recipe(self._version(version_id)["recipe_id"])
        formula = build_formula(draft, recipe, self.ingredients)
        with self.repo.transaction():
            self._locked_draft(version_id, lock_version)
            self.repo.update_draft(version_id, draft, formula)
        return self.get_version(version_id)

    def update_teaching(self, version_id: int, data: dict, lock_version: int) -> dict:
        """Edit usage texts, line notes, instructions and the recipe note of a PUBLISHED version in place.

        These fields are display-only (PDF/training); quantities, units, yields and stored costings are untouched.
        data: {"lines": [{"line_no", "usage_text", "note"}], "instructions": [str], "note": str | None}.
        """
        with self.repo.transaction():
            version = self._version(version_id, for_update=True)
            if version["status"] != "PUBLISHED":
                raise RecipeError(409, f"V{version['version_no']} สถานะ {version['status']} "
                                       "แก้ไขหน่วยใช้/หมายเหตุแบบนี้ไม่ได้ (ร่างให้แก้ในฟอร์มปกติ)")
            if version["lock_version"] != lock_version:
                raise RecipeError(409, "เวอร์ชันนี้ถูกแก้ไขโดยผู้อื่นแล้ว กรุณาโหลดใหม่")
            formula = dict(version["formula_json"] or {})
            ingredients = [dict(line) for line in formula.get("ingredients") or []]
            by_line = {line["lineNo"]: line for line in ingredients}
            unknown = [str(item["line_no"]) for item in data["lines"] if item["line_no"] not in by_line]
            if unknown:
                raise RecipeError(422, f"ไม่พบบรรทัด {', '.join(unknown)} ในเวอร์ชันนี้")
            for item in data["lines"]:
                by_line[item["line_no"]].update(usageText=item.get("usage_text"), note=item.get("note"))
            edits = list(formula.get("teachingEdits") or [])[-19:]
            edits.append({"by": self.actor, "at": datetime.now(THAI_TZ).isoformat(timespec="seconds")})
            formula.update(ingredients=ingredients, instructions=data["instructions"], note=data.get("note"),
                           teachingEdits=edits)
            self.repo.update_teaching(version_id, formula)
        logger.info("Recipe teaching fields updated version=%s by=%s", version_id, self.actor)
        return self.get_version(version_id)

    def copy_version(self, version_id: int) -> dict:
        source = self._version(version_id)
        if source["status"] == "DRAFT":
            raise RecipeError(409, "เวอร์ชันนี้เป็นร่างอยู่แล้ว แก้ไขได้โดยตรง")
        recipe = self._recipe(source["recipe_id"])
        draft = _draft_from_version(source)
        draft["change_note"] = None
        formula = build_formula(draft, recipe, self.ingredients)  # refresh names/units from MongoDB
        with self.repo.transaction():
            recipe = self._recipe(recipe["id"], for_update=True)
            new_id = self._insert_draft(recipe, draft, formula, version_id)
        if self.images is not None:
            self.images.copy(version_id, new_id, self.actor)
        logger.info("Recipe version copied from=%s to=%s", version_id, new_id)
        return self.get_version(new_id)

    def publish(self, version_id: int, effective_from: date, lock_version: int) -> dict:
        version = self._version(version_id)
        recipe = self._recipe(version["recipe_id"])
        draft = _draft_from_version(version)
        if not draft["ingredients"]:
            raise RecipeError(422, "ต้องมีวัตถุดิบอย่างน้อย 1 รายการก่อน Publish")
        formula = build_formula(draft, recipe, self.ingredients)
        if recipe["output_material_code"]:
            self._check_cycle(recipe, formula)
        costing, outbox_id = None, None
        try:
            with self.repo.transaction():
                recipe, version = self._locked_draft(version_id, lock_version)
                same_day = self.repo.published_on(recipe["id"], effective_from)
                if same_day is not None:
                    raise RecipeError(409, f"มี V{same_day['version_no']} มีผลวันที่ {effective_from} อยู่แล้ว")
                self.repo.publish(version_id, effective_from=effective_from, published_by=self.actor,
                                  formula=formula)
                costing, outbox_id = self._store_costing(
                    recipe, self.repo.get_version(version_id), effective_from, self._cost_branch(recipe, None),
                    "PUBLISH")
        except IntegrityError as exc:
            if _duplicate(exc):
                raise RecipeError(409, f"มีเวอร์ชันที่มีผลวันที่ {effective_from} อยู่แล้ว") from exc
            raise
        logger.info("Recipe version published recipe=%s version=%s effective=%s complete=%s",
                    recipe["id"], version_id, effective_from, costing["is_complete"])
        return {**self.get_version(version_id), "costing": costing,
                "price_sync": self._sync(outbox_id), "dependents": self._recost_dependents(recipe, effective_from)}

    def _check_cycle(self, recipe: dict, formula: dict) -> None:
        """Reject a formula whose materials are (indirectly) produced from this recipe's output."""
        target = recipe["output_material_code"]
        frontier = {line["materialCode"] for line in formula["ingredients"]}
        seen = set()
        while frontier:
            seen |= frontier
            rows = self.repo.published_materials_of_producers(sorted(frontier))
            if any(row["recipe_id"] == recipe["id"] or row["material_code"] == target for row in rows):
                raise RecipeError(422, f"สูตรอ้างอิงวน: วัตถุดิบในสูตรนี้ผลิตจาก {target}")
            frontier = {row["material_code"] for row in rows} - seen

    def discard(self, version_id: int, reason: str, lock_version: int) -> dict:
        removed = None
        with self.repo.transaction():
            version = self._version(version_id)
            recipe = self._recipe(version["recipe_id"], for_update=True)
            version = self._version(version_id, for_update=True)
            if version["lock_version"] != lock_version:
                raise RecipeError(409, "เวอร์ชันนี้ถูกแก้ไขโดยผู้อื่นแล้ว กรุณาโหลดใหม่")
            if version["status"] == "DISCARDED":
                raise RecipeError(409, "เวอร์ชันนี้ถูกยกเลิกแล้ว")
            if version["status"] == "PUBLISHED" and version["effective_from"] <= thai_today():
                raise RecipeError(409, "ยกเลิกได้เฉพาะเวอร์ชันที่ยังไม่ถึงวันที่มีผล ให้สร้างเวอร์ชันใหม่แทน")
            effective = version["effective_from"]
            self.repo.discard(version_id, discarded_by=self.actor, reason=reason)
        if effective is not None and price_source(recipe):
            removed = self._remove_output_price(recipe, version, effective)
        dependents = self._recost_dependents(recipe, effective) if effective is not None else None
        logger.info("Recipe version discarded recipe=%s version=%s was=%s", recipe["id"], version_id,
                    version["status"])
        return {**self.get_version(version_id), "price_sync": removed, "dependents": dependents}

    # costing

    def _cost_branch(self, recipe: dict, requested: str | None) -> str | None:
        if recipe["recipe_type"] == CK:
            return None
        if recipe["branch_key"] is not None:
            if requested not in (None, recipe["branch_key"]):
                raise RecipeError(422, f"สูตรเฉพาะสาขา {recipe['branch_key']} คิดต้นทุนได้เฉพาะสาขานี้")
            return recipe["branch_key"]
        if requested is not None and not self.repo.branch_exists(requested):
            raise RecipeError(422, f"ไม่พบสาขา {requested}")
        return requested

    def _calculate(self, recipe: dict, version: dict, cost_date: date, branch: str | None,
                   formula: dict | None = None, output_quantity=None) -> dict:
        calculator = CostCalculator(self.repo, self.ingredients, cost_date)
        cost = calculator.cost(formula or version["formula_json"],
                               output_quantity if output_quantity is not None else version["output_quantity"],
                               branch, recipe_id=recipe["id"])
        return {**cost, "recipe_version_id": version["id"], "version_no": version["version_no"],
                "output_unit_code": version["output_unit_code"], "calculated_at": None}

    def recipe_cost(self, recipe_id: int, cost_date: date, branch: str | None) -> dict:
        recipe = self._recipe(recipe_id)
        version = self.repo.effective_version(recipe_id, cost_date)
        if version is None:
            raise RecipeError(404, f"ไม่มีเวอร์ชันที่มีผลในวันที่ {cost_date}")
        return self._calculate(recipe, version, cost_date, self._cost_branch(recipe, branch))

    def cost_preview(self, version_id: int, draft: dict, cost_date: date, branch: str | None) -> dict:
        version = self._version(version_id)
        recipe = self._recipe(version["recipe_id"])
        formula = build_formula(draft, recipe, self.ingredients)
        version = {**version, "output_unit_code": draft["output_unit_code"]}
        return self._calculate(recipe, version, cost_date, self._cost_branch(recipe, branch), formula,
                               draft["output_quantity"])

    def recalculate(self, version_id: int, cost_date: date | None, branch: str | None) -> dict:
        """Store a new costing (trigger MANUAL), e.g. after ingredient prices changed."""
        version = self._version(version_id)
        if version["status"] != "PUBLISHED":
            raise RecipeError(409, "คิดต้นทุนบันทึกได้เฉพาะเวอร์ชันที่ Publish แล้ว")
        cost_date = cost_date or max(thai_today(), version["effective_from"])
        recipe = self._recipe(version["recipe_id"])
        effective = self.repo.effective_version(recipe["id"], cost_date)
        if effective is None or effective["id"] != version_id:
            raise RecipeError(422, f"V{version['version_no']} ไม่ใช่เวอร์ชันที่มีผลในวันที่ {cost_date}")
        with self.repo.transaction():
            costing, outbox_id = self._store_costing(recipe, version, cost_date, self._cost_branch(recipe, branch),
                                                     "MANUAL")
        dependents = self._recost_dependents(recipe, cost_date) if costing["is_complete"] else None
        return {"costing": costing, "price_sync": self._sync(outbox_id), "dependents": dependents}

    def _store_costing(self, recipe: dict, version: dict, cost_date: date, branch: str | None,
                       trigger: str, cost: dict | None = None) -> tuple[dict, int | None]:
        """Insert recipe_costings (complete costs only) and, for exported output prices, an outbox event."""
        cost = cost or self._calculate(recipe, version, cost_date, branch)
        if not cost["is_complete"]:
            return cost, None
        costing_id = self.repo.insert_costing(
            version_id=version["id"], cost_branch_key=branch, cost_date=cost_date,
            calculation_version=CALCULATION_VERSION, trigger_type=trigger, material_cost=cost["material_cost"],
            additional_cost=cost["additional_cost"], output_quantity=cost["output_quantity"],
            output_unit_code=version["output_unit_code"], unit_cost=cost["unit_cost"],
            details=details_json(cost, version, recipe), calculated_by=self.actor)
        stored = self.repo.get_costing(costing_id)
        cost["calculated_at"] = stored["calculated_at"]
        cost["recipe_costing_id"] = costing_id
        source = price_source(recipe)
        if source is None or branch is not None:  # only the all-branch cost goes to ingredient_prices
            return cost, None
        outbox_id = self.repo.insert_outbox(
            event_key=f"costing:{costing_id}", costing_id=costing_id,
            material_code=recipe["output_material_code"], effective_date=cost_date,
            payload={"materialCode": recipe["output_material_code"], "effectiveDate": cost_date.isoformat(),
                     "amount": plain(cost["total_cost"]), "quantity": plain(cost["output_quantity"]),
                     "unitCode": version["output_unit_code"], "recipeId": recipe["id"],
                     "recipeCode": recipe["recipe_code"], "versionId": version["id"],
                     "versionNo": version["version_no"], "recipeCostingId": costing_id, "sourceType": source})
        return cost, outbox_id

    def _sync(self, outbox_id: int | None) -> dict | None:
        if outbox_id is None:
            return None
        return self._sync_many([outbox_id])[0]

    def _sync_many(self, outbox_ids: list[int]) -> list[dict]:
        if not outbox_ids:
            return []
        if not sync_enabled():
            return [{"outbox_id": outbox_id, "status": "PENDING",
                     "detail": f"{SYNC_ENV}=false: run python -m app.services.recipe_service --process-outbox"}
                    for outbox_id in outbox_ids]
        results = {r["outbox_id"]: r for r in process_outbox(self.repo, self.ingredients, outbox_ids=outbox_ids,
                                                             limit=len(outbox_ids))}
        return [results.get(outbox_id, {"outbox_id": outbox_id, "status": "PENDING"}) for outbox_id in outbox_ids]

    # recalculation after price / upstream changes

    def recost_materials(self, changes: dict, trigger: str = "PRICE_CHANGE") -> dict:
        """Recalculate recipes using materials whose price changed, then their dependents.

        `changes` maps material code -> changed Thai date, a collection of changed dates, or None
        (every date). For each recipe the cost is recalculated from the first changed date on every
        changed date, every later price date of its materials, every later version start and every
        stored costing; so each price stays in effect until the next one. A new costing is stored only
        when the cost differs from the one in effect. Central kitchen output prices are published
        (outbox) and a changed output material cascades to recipes using it (trigger UPSTREAM_RECIPE).
        """
        pending = {code: _date_set(days) for code, days in changes.items() if code}
        summary = {"recipes": 0, "stored": [], "incomplete": [], "price_sync": [], "issues": []}
        for _ in range(MAX_RECOST_ROUNDS):
            if not pending:
                break
            affected: dict[int, tuple[dict, set | None]] = {}
            for row in self.repo.recipes_using_materials(sorted(pending)):
                days = pending[row.pop("used_material_code")]
                _, current = affected.get(row["id"], (row, set()))
                affected[row["id"]] = (row, None if days is None or current is None else current | days)
            pending, outbox_ids = {}, []
            for recipe, days in affected.values():
                summary["recipes"] += 1
                since = min(days) if days else None
                try:
                    stored = self._recost_recipe(recipe, since, trigger, summary, outbox_ids, days or ())
                except Exception as exc:
                    logger.exception("Recipe recost failed recipe=%s since=%s", recipe["id"], since)
                    summary["issues"].append(f"{recipe['recipe_code']}: {type(exc).__name__}: {exc}")
                    continue
                if stored and recipe["output_material_code"]:
                    code = recipe["output_material_code"]
                    pending[code] = pending.get(code, set()) | set(stored)
            summary["price_sync"] += self._sync_many(outbox_ids)
            trigger = "UPSTREAM_RECIPE"
        else:
            if pending:
                summary["issues"].append(f"หยุดคำนวณต่อเนื่องหลัง {MAX_RECOST_ROUNDS} ชั้น: {', '.join(sorted(pending))}")
        logger.info("Recipes recosted materials=%s recipes=%d stored=%d incomplete=%d issues=%d",
                    ",".join(sorted(changes)), summary["recipes"], len(summary["stored"]),
                    len(summary["incomplete"]), len(summary["issues"]))
        return summary

    def _recost_recipe(self, recipe: dict, since: date | None, trigger: str, summary: dict,
                       outbox_ids: list[int], dates=()) -> list[date]:
        """Recalculate one recipe from `since`; returns the dates of newly stored costings."""
        versions = self.repo.published_versions(recipe["id"])
        if not versions:
            return []
        since = since or versions[0]["effective_from"]
        default_branch = self._cost_branch(recipe, None)
        materials = sorted({line["materialCode"] for v in versions
                            for line in (v["formula_json"] or {}).get("ingredients") or []})
        changed = {since, *(d for d in dates if d >= since)} | self.ingredients.get_price_dates(materials, since)
        targets = {(day, default_branch) for day in changed}
        # Versions starting after `since` (e.g. published while a price was missing, so no costing was stored).
        targets |= {(v["effective_from"], default_branch) for v in versions if v["effective_from"] > since}
        targets |= {(row["cost_date"], row["cost_branch_key"]) for row in self.repo.costing_keys_since(recipe["id"], since)}
        stored = []
        for cost_date, branch in sorted(targets, key=lambda t: (t[0], t[1] or "")):
            version = next((v for v in reversed(versions) if v["effective_from"] <= cost_date), None)
            if version is None:
                continue
            cost = self._calculate(recipe, version, cost_date, branch)
            label = {"recipe_code": recipe["recipe_code"], "version_no": version["version_no"],
                     "cost_date": cost_date.isoformat(), "cost_branch_key": branch}
            if not cost["is_complete"]:
                missing = [f"{l['material_code']} ({l['missing_reason']})" for l in cost["lines"] if l["missing_reason"]]
                summary["incomplete"].append({**label, "missing": missing})
                continue
            previous = self.repo.costing_in_effect(version["id"], branch, cost_date)
            if previous and previous["total_cost"] == cost["total_cost"] and previous["unit_cost"] == cost["unit_cost"]:
                continue
            with self.repo.transaction():
                cost, outbox_id = self._store_costing(recipe, version, cost_date, branch, trigger, cost)
            if outbox_id is not None:
                outbox_ids.append(outbox_id)
            stored.append(cost_date)
            summary["stored"].append({**label, "previous_unit_cost": plain(previous["unit_cost"]) if previous else None,
                                      "unit_cost": plain(cost["unit_cost"]),
                                      "output_unit_code": version["output_unit_code"]})
        return stored

    def _recost_dependents(self, recipe: dict, since: date) -> dict | None:
        """After this recipe's output cost changed from `since`, recost recipes that use the output."""
        if not recipe["output_material_code"]:
            return None
        try:
            return self.recost_materials({recipe["output_material_code"]: since}, "UPSTREAM_RECIPE")
        except Exception:
            logger.exception("Dependent recost failed recipe=%s since=%s", recipe["id"], since)
            return {"error": "คำนวณสูตรที่ใช้วัตถุดิบนี้ใหม่ไม่สำเร็จ รันใหม่: python -m app.services.recipe_service "
                             f"--recost {recipe['output_material_code']} --from {since.isoformat()}"}

    def _remove_output_price(self, recipe: dict, version: dict, effective: date) -> dict:
        code, source = recipe["output_material_code"], price_source(recipe)
        try:
            # Recalculations may have pushed prices on later dates; all of them are on/after `effective`.
            deleted = self.ingredients.delete_source_prices(source, code, {"versionId": version["id"]})
            reprice = update_document_prices.summarize_reprice(update_document_prices.reprice_material(
                code, effective, ingredient_repository=self.ingredients)) if deleted else None
        except Exception:
            logger.exception("Removing recipe output price failed code=%s effective=%s", code, effective)
            return {"error": f"ยกเลิกแล้ว แต่ลบราคา {code} วันที่ {effective} ใน ingredient_prices ไม่สำเร็จ "
                             f"(source.type={source}, source.versionId={version['id']})"}
        return {"deleted_prices": deleted, "reprice": reprice}


# --- outbox --------------------------------------------------------------------------------------

def _price_document(payload: dict, ingredient: dict, recorded_at: datetime) -> dict:
    unit = find_unit(ingredient, payload["unitCode"])
    if unit is None:
        raise ValueError(f"Unit {payload['unitCode']} is not a unit of {ingredient['code']}")
    quantity = Decimal(payload["quantity"])
    effective = date.fromisoformat(payload["effectiveDate"])
    return {
        "ingredientCode": ingredient["code"],
        "price": {"amount": _decimal(payload["amount"]), "quantity": _decimal(quantity), "unitCode": unit[0],
                  "unitName": unit[1], "currency": "THB"},
        "baseQuantity": _decimal(quantity * unit[2]),
        "baseUnit": ingredient["baseUnit"],
        "effectiveAt": effective_at(effective),
        "recordedAt": recorded_at,
        "source": {"type": payload.get("sourceType", CK_PRICE_SOURCE), "recipeId": payload["recipeId"],
                   "recipeCode": payload["recipeCode"],
                   "versionId": payload["versionId"], "versionNo": payload["versionNo"],
                   "recipeCostingId": payload["recipeCostingId"]},
    }


def _superseded(repo: RecipeRepository, event: dict) -> str | None:
    payload = event["payload_json"]
    effective = date.fromisoformat(payload["effectiveDate"])
    current = repo.effective_version(payload["recipeId"], effective)
    if current is None or current["id"] != payload["versionId"]:
        return "superseded: version is no longer effective on this date"
    if repo.latest_costing_id(payload["versionId"], None, effective) != event["recipe_costing_id"]:
        return "superseded: a newer costing exists"
    return None


def process_outbox(repo: RecipeRepository, ingredient_repository, *, outbox_ids: list[int] | None = None,
                   limit: int = 50) -> list[dict]:
    """Write recipe output prices to ingredient_prices and reprice documents."""
    with repo.transaction():
        repo.reset_stale_outbox(30)
        events = repo.claim_outbox(limit=limit, outbox_ids=outbox_ids)
    results = []
    for event in events:
        payload, outcome = event["payload_json"], {"outbox_id": event["id"]}
        try:
            note = _superseded(repo, event)
            if note is None:
                ingredient = ingredient_repository.get_ingredient(payload["materialCode"])
                if ingredient is None:
                    raise ValueError(f"Ingredient {payload['materialCode']} not found")
                document = _price_document(payload, ingredient, datetime.now(timezone.utc))
                outcome["price"] = ingredient_repository.upsert_source_price(document)
                outcome["reprice"] = update_document_prices.summarize_reprice(update_document_prices.reprice_material(
                    payload["materialCode"], date.fromisoformat(payload["effectiveDate"]),
                    ingredient_repository=ingredient_repository))
            with repo.transaction():
                repo.complete_outbox(event["id"], note)
            outcome.update(status="COMPLETED", detail=note)
        except Exception as exc:
            logger.exception("Recipe outbox failed id=%s code=%s", event["id"], payload.get("materialCode"))
            final = event["attempts"] >= OUTBOX_MAX_ATTEMPTS
            with repo.transaction():
                repo.fail_outbox(event["id"], f"{type(exc).__name__}: {exc}",
                                 retry_minutes=None if final else 2 ** event["attempts"])
            outcome.update(status="FAILED" if final else "PENDING",
                           detail="ส่งราคาไป Material ไม่สำเร็จ ระบบจะลองใหม่ด้วย --process-outbox")
        results.append(outcome)
    return results


def _date_set(days) -> set | None:
    """None (every date), one date or a collection of dates -> set of dates or None."""
    if days is None:
        return None
    if isinstance(days, date):
        return {days}
    return set(days)


def recost_after_price_change(changes: dict, ingredient_repository, *, actor: str = "price-change") -> dict | None:
    """Recost recipes after ingredient_prices changed; never raises (the prices are already saved).

    `changes` maps material code -> changed Thai date or collection of dates (None = all dates).
    """
    changes = {code: _date_set(days) for code, days in changes.items() if code}
    if not changes:
        return None
    try:
        with open_connection() as connection:
            return RecipeService(RecipeRepository(connection), ingredient_repository, actor).recost_materials(changes)
    except Exception:
        logger.exception("Recipe recost after price change failed codes=%s", ",".join(sorted(changes)))
        first = min((d for days in changes.values() if days for d in days), default=None)
        return {"error": "บันทึกราคาแล้ว แต่คำนวณต้นทุนสูตรใหม่ไม่สำเร็จ รันใหม่: python -m app.services.recipe_service "
                         f"--recost {','.join(sorted(changes))}" + (f" --from {first.isoformat()}" if first else "")}


def cli(argv: list[str] | None = None) -> None:
    import argparse

    from app.db import MongoClient
    from app.logging_config import configure_logging
    from app.repositories.ingredient_repository import IngredientRepository

    parser = argparse.ArgumentParser(description="Recipe costing maintenance.")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--process-outbox", action="store_true",
                        help="Publish pending recipe output prices to MongoDB")
    action.add_argument("--recost", metavar="CODE[,CODE]",
                        help="Recalculate recipes using these material codes (and their dependents)")
    parser.add_argument("--from", dest="from_date", type=date.fromisoformat, metavar="YYYY-MM-DD",
                        help="First affected date for --recost (default: every date)")
    parser.add_argument("--limit", type=int, default=50)
    args = parser.parse_args(argv)
    if args.from_date and not args.recost:
        parser.error("--from requires --recost")
    configure_logging(log_file="recipe-outbox.log")
    ingredients = IngredientRepository(MongoClient(keep_open=True))
    with open_connection() as connection:
        repo = RecipeRepository(connection)
        if args.recost:
            codes = [code.strip() for code in args.recost.split(",") if code.strip()]
            summary = RecipeService(repo, ingredients, "cli").recost_materials(dict.fromkeys(codes, args.from_date))
            print(summary)
            return
        results = process_outbox(repo, ingredients, limit=args.limit)
    print({"processed": len(results), "results": results})


if __name__ == "__main__":
    cli()
