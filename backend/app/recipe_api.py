"""Recipe costing API (/api/v1/recipes, /api/v1/recipe-versions, /api/v1/recipe-lookups).

Every endpoint requires a portal session with recipe permission, or the legacy
X-API-Key = RECIPE_ADMIN_API_KEY (applied in app.api.include_router).
Portal users only reach recipe types within their scope.central_kitchen / scope.branch permissions (403 otherwise).
Decimals are exact JSON strings. Business-rule errors return {"detail": str | [str]};
409 means a lock_version / duplicate conflict.
"""

import logging
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Header, HTTPException, Query, Request, Response, UploadFile
from pydantic import BaseModel, BeforeValidator, Field, StringConstraints, ValidationError, field_validator

from app.portal_auth import allowed_recipe_types
from app.repositories.ingredient_repository import IngredientRepository
from app.repositories.recipe_image_repository import RecipeImageRepository
from app.repositories.recipe_repository import RecipeRepository, open_connection
from app.services import recipe_excel
from app.services.recipe_costing import plain, quantize
from app.services.recipe_pdf import render_recipe_pdf
from app.services.recipe_service import IMAGE_MAX_BYTES, RecipeError, RecipeService, thai_today

logger = logging.getLogger("app.recipe_api")
router = APIRouter(prefix="/api/v1", tags=["recipes"])


def _blank_to_none(value):
    return None if isinstance(value, str) and not value.strip() else value


Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)]
BranchKey = Annotated[
    Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2)] | None,
    BeforeValidator(_blank_to_none),
]
OptionalCode = Annotated[Code | None, BeforeValidator(_blank_to_none)]
Quantity = Annotated[Decimal, Field(gt=0, max_digits=18, decimal_places=6)]
YieldFactor = Annotated[
    Annotated[Decimal, Field(gt=0, le=1, max_digits=7, decimal_places=6)] | None,
    BeforeValidator(_blank_to_none),
]


def _optional_text(max_length: int):
    return Annotated[
        Annotated[str, StringConstraints(strip_whitespace=True, max_length=max_length)] | None,
        BeforeValidator(_blank_to_none),
    ]


class RecipeCreate(BaseModel):
    recipe_code: Code
    recipe_type: Literal["CENTRAL_KITCHEN", "BRANCH"]
    branch_key: BranchKey = None
    output_material_code: OptionalCode = None


class DraftIngredientIn(BaseModel):
    material_code: Code
    quantity: Quantity
    unit_code: Code
    yield_factor: YieldFactor = None
    note: _optional_text(500) = None
    usage_text: _optional_text(100) = None


class DraftIn(BaseModel):
    recipe_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
    output_quantity: Quantity
    output_unit_code: Code
    ingredients: list[DraftIngredientIn] = Field(default_factory=list, max_length=200)
    instructions: list[Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]] = \
        Field(default_factory=list, max_length=100)
    note: _optional_text(2000) = None
    change_note: _optional_text(1000) = None

    @field_validator("instructions")
    @classmethod
    def _drop_blank(cls, value: list[str]) -> list[str]:
        return [step for step in value if step]


class DraftUpdate(DraftIn):
    lock_version: int = Field(ge=1)


class CostPreviewIn(DraftIn):
    cost_date: date
    branch_key: BranchKey = None


class PublishIn(BaseModel):
    effective_from: date
    lock_version: int = Field(ge=1)


class BulkPublishItem(BaseModel):
    version_id: int = Field(ge=1)
    lock_version: int = Field(ge=1)


class BulkPublishIn(BaseModel):
    effective_from: date
    items: list[BulkPublishItem] = Field(min_length=1, max_length=200)

    @field_validator("items")
    @classmethod
    def _unique(cls, value: list[BulkPublishItem]) -> list[BulkPublishItem]:
        if len({item.version_id for item in value}) != len(value):
            raise ValueError("เลือกร่างซ้ำกัน")
        return value


class DiscardIn(BaseModel):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    lock_version: int = Field(ge=1)


class RecalculateIn(BaseModel):
    cost_date: date | None = None
    branch_key: BranchKey = None


class TeachingLineIn(BaseModel):
    line_no: int = Field(ge=1)
    usage_text: _optional_text(100) = None
    note: _optional_text(500) = None


class TeachingIn(BaseModel):
    lines: list[TeachingLineIn] = Field(default_factory=list, max_length=200)
    instructions: list[Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]] = \
        Field(default_factory=list, max_length=100)
    note: _optional_text(2000) = None
    lock_version: int = Field(ge=1)

    @field_validator("instructions")
    @classmethod
    def _drop_blank(cls, value: list[str]) -> list[str]:
        return [step for step in value if step]


class DisplayNamesIn(BaseModel):
    display_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
    material_codes: list[Code] = Field(min_length=1, max_length=200)


_mongo_client = None
SCOPE_DENIED = "ไม่มีสิทธิ์เข้าถึงข้อมูลของ{}"
TYPE_LABELS = {"CENTRAL_KITCHEN": "ครัวกลาง", "BRANCH": "สาขา"}


def allowed_types(request: Request) -> set[str]:
    return allowed_recipe_types(getattr(request.state, "portal_user", None))


def check_type(request: Request, recipe_type: str) -> None:
    if recipe_type not in allowed_types(request):
        raise HTTPException(403, SCOPE_DENIED.format(TYPE_LABELS.get(recipe_type, recipe_type)))


def _check_path_scope(request: Request, repo: RecipeRepository) -> None:
    """Recipe/version path parameters must belong to a recipe type within the user's scope."""
    if allowed_types(request) >= set(TYPE_LABELS):
        return
    recipe_id = request.path_params.get("recipe_id")
    if recipe_id is None and (version_id := request.path_params.get("version_id")) is not None:
        try:
            version = repo.get_version(int(version_id))
        except ValueError:
            return
        recipe_id = version["recipe_id"] if version else None
    if recipe_id is None:
        return
    try:
        recipe = repo.get_recipe(int(recipe_id))
    except ValueError:
        return
    if recipe is not None:
        check_type(request, recipe["recipe_type"])


def get_recipe_service(
    request: Request,
    x_recipe_user: Annotated[str | None, Header(max_length=100)] = None,
):
    global _mongo_client
    if _mongo_client is None:
        from app.db import MongoClient

        _mongo_client = MongoClient(keep_open=True)
    with open_connection() as connection:
        portal_user = getattr(request.state, "portal_user", None)
        actor = portal_user["username"] if portal_user else (x_recipe_user or "").strip() or "recipe-web"
        repo = RecipeRepository(connection)
        _check_path_scope(request, repo)
        yield RecipeService(repo, IngredientRepository(_mongo_client), actor,
                            images=RecipeImageRepository(_mongo_client))


Service = Annotated[RecipeService, Depends(get_recipe_service)]


def to_json(value):
    """Decimals -> exact strings (never floats), dates -> ISO."""
    if isinstance(value, Decimal):
        return plain(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: to_json(item) for key, item in value.items()}
    if isinstance(value, list):
        return [to_json(item) for item in value]
    return value


def cost_json(cost: dict | None):
    if cost is None:
        return None
    lines = [{key: value for key, value in line.items() if key not in ("factor_to_base", "price_detail")}
             | {"unit_price": None if line["unit_price"] is None else quantize(line["unit_price"])}
             for line in cost["lines"]]
    return to_json({**cost, "lines": lines})


def _draft(data: DraftIn) -> dict:
    return data.model_dump(include=set(DraftIn.model_fields))


# --- lookups -------------------------------------------------------------------------------------

@router.get("/recipe-lookups/branches")
def recipe_branches(service: Service):
    """Branches for recipe forms: [{branch_key, branch_name}]."""
    return service.repo.list_branches()


@router.get("/recipe-lookups/ingredients")
def recipe_ingredients(
    service: Service,
    q: Annotated[str | None, Query(max_length=100)] = None,
    codes: Annotated[str | None, Query(max_length=10000)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 20,
):
    """Search active ingredients by code/name (q), or get exact codes (comma-separated, any status)."""
    code_list = list(dict.fromkeys(c.strip() for c in (codes or "").split(",") if c.strip()))[:200]
    return service.search_ingredients(q, code_list, limit)


# --- PDF display names ---------------------------------------------------------------------------

@router.get("/recipe-display-names")
def list_display_names(service: Service):
    """Ingredient code -> name printed in recipe PDFs (e.g. several fish-sauce brands -> "น้ำปลา")."""
    rows = service.repo.list_display_names()
    found = service.ingredients.find_ingredients([row["material_code"] for row in rows]) if rows else {}
    return to_json([{**row, "material_name": (found.get(row["material_code"]) or {}).get("name")} for row in rows])


@router.post("/recipe-display-names")
def save_display_names(data: DisplayNamesIn, service: Service):
    """Map one or more ingredient codes to a PDF display name (replaces existing mappings of those codes)."""
    codes = list(dict.fromkeys(data.material_codes))
    found = service.ingredients.find_ingredients(codes)
    missing = [code for code in codes if code not in found]
    if missing:
        raise HTTPException(422, f"ไม่พบวัตถุดิบ: {', '.join(missing)}")
    service.repo.save_display_names(data.display_name, codes, service.actor)
    return {"saved": len(codes)}


@router.delete("/recipe-display-names/{material_code}")
def delete_display_name(material_code: str, service: Service):
    if not service.repo.delete_display_name(material_code):
        raise HTTPException(404, "ไม่พบชื่อที่ตั้งไว้")
    return {"deleted": material_code}


@router.get("/recipe-display-names/template.xlsx")
def display_names_template():
    return Response(recipe_excel.display_names_template_bytes(), media_type=XLSX_TYPE, headers={
        "Content-Disposition": 'attachment; filename="display_names_template.xlsx"',
        "Cache-Control": "no-store"})


def _display_name_import(file: UploadFile, service: RecipeService, *, commit: bool) -> dict:
    if not (file.filename or "").lower().endswith(".xlsx"):
        raise HTTPException(422, "รองรับเฉพาะไฟล์ .xlsx")
    try:
        items = recipe_excel.parse_display_names(file.file.read(recipe_excel.MAX_FILE_BYTES + 1))
    except recipe_excel.ExcelRecipeError as exc:
        raise HTTPException(422, str(exc)) from exc
    codes = [item["material_code"] for item in items if not item["errors"]]
    found = service.ingredients.find_ingredients(codes) if codes else {}
    existing = service.repo.display_names(codes) if codes else {}
    for item in items:
        code = item["material_code"]
        item["material_name"] = (found.get(code) or {}).get("name")
        item["previous_name"] = existing.get(code)
        if not item["errors"] and code not in found:
            item["errors"].append("ไม่พบรหัสวัตถุดิบในระบบ")
    invalid = sum(bool(item["errors"]) for item in items)
    if commit and invalid:
        raise HTTPException(422, "ไม่บันทึกข้อมูล: กรุณาแก้ไขข้อผิดพลาดทั้งหมดและตรวจไฟล์ใหม่")
    if commit:
        service.repo.save_display_name_rows(items, service.actor)
    return {"items": items, "total": len(items), "invalid": invalid,
            "valid": len(items) - invalid, "committed": commit}


@router.post("/recipe-display-names/import/preview")
def display_names_import_preview(service: Service, file: Annotated[UploadFile, File()]):
    return _display_name_import(file, service, commit=False)


@router.post("/recipe-display-names/import/commit")
def display_names_import_commit(service: Service, file: Annotated[UploadFile, File()]):
    return _display_name_import(file, service, commit=True)


# --- recipes -------------------------------------------------------------------------------------

@router.get("/recipes")
def list_recipes(
    request: Request,
    service: Service,
    q: Annotated[str | None, Query(max_length=100)] = None,
    recipe_type: Literal["CENTRAL_KITCHEN", "BRANCH"] | None = None,
    branch_key: Annotated[str | None, Query(max_length=2, description="Empty = standard recipes only")] = None,
    active: bool | None = None,
    status: Annotated[Literal["DRAFT", "COMPLETE"] | None, Query(
        description="DRAFT = has an open draft; COMPLETE = no draft and published")] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 20,
):
    """Recipes with their version effective today (Thai date) and open draft (limited to the user's scopes)."""
    allowed = allowed_types(request)
    if recipe_type:
        check_type(request, recipe_type)
    elif len(allowed) == 1:
        recipe_type = next(iter(allowed))
    elif not allowed:
        return {"items": [], "total": 0}
    rows, total = service.repo.list_recipes(
        today=thai_today(), q=(q or "").strip() or None, recipe_type=recipe_type,
        branch_key=None if branch_key is None else branch_key.strip(), active=active, status=status,
        page=page, page_size=page_size)
    return {"items": to_json(rows), "total": total}


@router.post("/recipes", status_code=201)
def create_recipe(request: Request, data: RecipeCreate, service: Service):
    check_type(request, data.recipe_type)
    return to_json(service.create_recipe(data.model_dump()))


@router.get("/recipes/{recipe_id}")
def recipe_detail(recipe_id: int, service: Service):
    return to_json(service.recipe_detail(recipe_id))


@router.post("/recipes/{recipe_id}/versions", status_code=201)
def create_draft(recipe_id: int, data: DraftIn, service: Service):
    """Create the recipe's draft (409 if a draft already exists)."""
    return to_json(service.create_draft(recipe_id, _draft(data)))


@router.get("/recipes/{recipe_id}/cost")
def recipe_cost(
    recipe_id: int,
    service: Service,
    cost_date: Annotated[date | None, Query(alias="date")] = None,
    branch: Annotated[str | None, Query(max_length=2)] = None,
):
    """Live cost of the version effective on `date` (default today); 404 if none is effective."""
    return cost_json(service.recipe_cost(recipe_id, cost_date or thai_today(), (branch or "").strip() or None))


# --- versions ------------------------------------------------------------------------------------

@router.get("/recipe-versions/{version_id}")
def get_version(version_id: int, service: Service):
    return to_json(service.get_version(version_id))


@router.put("/recipe-versions/{version_id}")
def update_draft(version_id: int, data: DraftUpdate, service: Service):
    return to_json(service.update_draft(version_id, _draft(data), data.lock_version))


@router.patch("/recipe-versions/{version_id}/teaching")
def update_teaching(version_id: int, data: TeachingIn, service: Service):
    """Edit usage texts, line notes, instructions and note of a PUBLISHED version (costs are not affected)."""
    return to_json(service.update_teaching(version_id, data.model_dump(exclude={"lock_version"}),
                                           data.lock_version))


@router.post("/recipe-versions/{version_id}/copy", status_code=201)
def copy_version(version_id: int, service: Service):
    """Copy a published/discarded version (and its image) into a new draft."""
    return to_json(service.copy_version(version_id))


@router.get("/recipe-versions/{version_id}/image")
def version_image(version_id: int, service: Service):
    """Menu image of the version (404 if none). The page adds ?v=<image id> so a new image gets a new URL."""
    content, info = service.version_image(version_id)
    return Response(content, media_type=info["content_type"], headers={
        "Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff",
        "Content-Disposition": "inline"})


@router.post("/recipe-versions/{version_id}/image")
def upload_version_image(version_id: int, service: Service, file: Annotated[UploadFile, File()]):
    """Set or replace the menu image of a DRAFT of a branch menu recipe (JPG/PNG/WebP up to 5 MB)."""
    return to_json(service.set_version_image(version_id, file.file.read(IMAGE_MAX_BYTES + 1)))


@router.delete("/recipe-versions/{version_id}/image")
def delete_version_image(version_id: int, service: Service):
    return to_json(service.delete_version_image(version_id))


@router.get("/recipe-versions/{version_id}/pdf", response_class=Response,
            responses={200: {"content": {"application/pdf": {}}}})
def version_pdf(
    version_id: int,
    service: Service,
    cost_date: Annotated[date | None, Query(alias="date")] = None,
    branch: Annotated[str | None, Query(max_length=2)] = None,
):
    """One-page A4 recipe sheet of the saved version, costed on `date` (default today) for `branch`."""
    data = service.version_sheet(version_id, cost_date or thai_today(), (branch or "").strip() or None)
    try:
        pdf = render_recipe_pdf(data)
    except Exception as exc:
        error_id = uuid4().hex
        logger.exception("Recipe PDF rendering failed version=%s error_id=%s", version_id, error_id)
        raise HTTPException(status_code=500, detail=f"สร้าง PDF ไม่สำเร็จ (error_id={error_id})") from exc
    filename = f"recipe-{version_id}-v{data['version']['version_no']}.pdf"
    return Response(pdf, media_type="application/pdf", headers={
        "Cache-Control": "no-store", "Content-Disposition": f'attachment; filename="{filename}"'})


@router.post("/recipe-versions/{version_id}/cost-preview")
def cost_preview(version_id: int, data: CostPreviewIn, service: Service):
    """Cost the submitted (unsaved) formula; nothing is stored."""
    return cost_json(service.cost_preview(version_id, _draft(data), data.cost_date, data.branch_key))


@router.post("/recipe-versions/{version_id}/publish")
def publish(version_id: int, data: PublishIn, service: Service):
    """Publish a draft, store its costing on effective_from and, for central kitchen recipes,
    write the output price to ingredient_prices and reprice document_transactions."""
    result = service.publish(version_id, data.effective_from, data.lock_version)
    return to_json({**result, "costing": cost_json(result["costing"])})


@router.post("/recipe-versions/{version_id}/discard")
def discard(version_id: int, data: DiscardIn, service: Service):
    """Discard a draft, or a published version before its effective date."""
    return to_json(service.discard(version_id, data.reason, data.lock_version))


@router.get("/recipe-drafts")
def list_drafts(
    request: Request,
    service: Service,
    recipe_type: Literal["CENTRAL_KITCHEN", "BRANCH"] | None = None,
):
    """Open drafts waiting to be published (limited to the user's scopes)."""
    if recipe_type:
        check_type(request, recipe_type)
    types = [recipe_type] if recipe_type else sorted(allowed_types(request))
    return {"items": to_json(service.repo.list_drafts(types))}


@router.post("/recipe-drafts/publish")
def publish_drafts(request: Request, data: BulkPublishIn, service: Service):
    """Publish several drafts with one effective_from. Each draft is published on its own (same rules as
    /recipe-versions/{id}/publish), central kitchen recipes first; failures are reported per item and do not
    stop the others. 403 (nothing published) if any draft is outside the user's scopes."""
    targets = []
    for item in data.items:
        version = service.repo.get_version(item.version_id)
        recipe = service.repo.get_recipe(version["recipe_id"]) if version else None
        if recipe is not None:
            check_type(request, recipe["recipe_type"])
        targets.append((item, version, recipe))
    targets.sort(key=lambda t: t[2] is None or t[2]["recipe_type"] != "CENTRAL_KITCHEN")
    results = []
    for item, version, recipe in targets:
        result = {"version_id": item.version_id, "recipe_id": recipe and recipe["id"],
                  "recipe_code": recipe and recipe["recipe_code"], "recipe_type": recipe and recipe["recipe_type"],
                  "recipe_name": version and version["recipe_name"], "version_no": version and version["version_no"],
                  "ok": False, "error": None}
        if recipe is None:
            result["error"] = f"ไม่พบเวอร์ชัน id {item.version_id}"
        else:
            try:
                published = service.publish(item.version_id, data.effective_from, item.lock_version)
                result.update(ok=True, cost_complete=(published.get("costing") or {}).get("is_complete"))
            except RecipeError as exc:
                result["error"] = "; ".join(exc.detail) if isinstance(exc.detail, list) else str(exc.detail)
            except Exception:
                error_id = uuid4().hex
                logger.exception("Bulk publish failed version=%s error_id=%s", item.version_id, error_id)
                result["error"] = f"เกิดข้อผิดพลาด (error_id={error_id})"
        results.append(result)
    published_count = sum(1 for r in results if r["ok"])
    logger.info("Bulk publish effective=%s published=%s failed=%s", data.effective_from, published_count,
                len(results) - published_count)
    return to_json({"effective_from": data.effective_from, "published": published_count,
                    "failed": len(results) - published_count, "items": results})


@router.post("/recipe-versions/{version_id}/costings", status_code=201)
def recalculate(version_id: int, data: RecalculateIn, service: Service):
    """Store a new costing of a published version (e.g. after price changes) and resend
    central kitchen prices. cost_date defaults to today (or effective_from if later)."""
    result = service.recalculate(version_id, data.cost_date, data.branch_key)
    return to_json({**result, "costing": cost_json(result["costing"])})


# --- Excel import --------------------------------------------------------------------------------

XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@router.get("/recipe-imports/template.xlsx")
def recipe_import_template():
    return Response(recipe_excel.template_bytes(), media_type=XLSX_TYPE, headers={
        "Content-Disposition": 'attachment; filename="recipe_import_template.xlsx"',
        "Cache-Control": "no-store"})


def _validation_messages(exc: ValidationError) -> list[str]:
    messages = []
    for error in exc.errors():
        loc = list(error["loc"])
        if len(loc) >= 2 and loc[0] == "ingredients" and isinstance(loc[1], int):
            loc[:2] = [f"วัตถุดิบบรรทัด {loc[1] + 1}"]
        messages.append(f"{'.'.join(str(part) for part in loc)}: {error['msg']}")
    return messages


def _import_items(request: Request, file: UploadFile) -> list[dict]:
    if not (file.filename or "").lower().endswith(".xlsx"):
        raise HTTPException(422, "รองรับเฉพาะไฟล์ .xlsx")
    content = file.file.read(recipe_excel.MAX_FILE_BYTES + 1)
    try:
        items = recipe_excel.parse_workbook(content)
    except recipe_excel.ExcelRecipeError as exc:
        raise HTTPException(422, str(exc)) from exc
    allowed = allowed_types(request)
    for item in items:
        if item["errors"]:
            continue
        try:
            item["recipe"] = RecipeCreate.model_validate(item["recipe"]).model_dump()
            if item["recipe"]["recipe_type"] not in allowed:
                item["errors"].append(SCOPE_DENIED.format(TYPE_LABELS[item["recipe"]["recipe_type"]]))
        except ValidationError as exc:
            item["errors"] += _validation_messages(exc)
        try:
            item["draft"] = _draft(DraftIn.model_validate(item["draft"]))
        except ValidationError as exc:
            item["errors"] += _validation_messages(exc)
    return items


@router.post("/recipe-imports/preview")
def recipe_import_preview(request: Request, service: Service, file: Annotated[UploadFile, File()]):
    """Check an Excel file and cost each valid recipe on effective_from (default today); nothing is saved."""
    return to_json(service.import_recipes(_import_items(request, file), commit=False))


@router.post("/recipe-imports/commit")
def recipe_import_commit(request: Request, service: Service, file: Annotated[UploadFile, File()]):
    """Re-check the same file and create a recipe (if new) and a DRAFT for each valid recipe.
    Recipes with errors are skipped; nothing is published."""
    return to_json(service.import_recipes(_import_items(request, file), commit=True))
