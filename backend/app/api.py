"""Read-only API for Excel Power Query and future web clients.

Run: python -m uvicorn app.api:app --host 0.0.0.0 --port 8000
Set SALES_API_KEY in the process environment or .env, never in the URL.
Publish through an HTTPS reverse proxy; no CORS origins are enabled by default.
Weekly delivery HTML: /reports/weekly-orders (enter the API key on the page).
Data: /api/v1/weekly-orders/report?year=2026&month=12&week=1 with X-API-Key.
PDF: /api/v1/weekly-orders/report.pdf with the same query and X-API-Key.
Ingredient admin (writes MongoDB, needs INGREDIENT_ADMIN_API_KEY, not SALES_API_KEY):
HTML /admin/ingredients; POST /api/v1/ingredients (new ingredient + first price),
POST /api/v1/ingredient-prices (price of an existing ingredient); both then recalculate
material_cost of that code's document_transactions rows in the price's effective range,
GET /api/v1/ingredients/{code} and /api/v1/ingredient-options for the form.
GET /api/v1/ingredients/price-template.xlsx downloads the Excel template;
POST /api/v1/ingredients/import-prices accepts an .xlsx multipart file (field: file).
POST /api/v1/ingredients/{code}/units adds a unit (existing units are never changed) and prices
that code's zero-cost document rows recorded in the new unit.
PUT /api/v1/ingredients/{code}/units/{unit} changes a unit's name/factorToBase (not its code),
recalculates baseQuantity of prices in that unit and reprices document rows in that unit (overwriting).
DELETE /api/v1/ingredients/{code}/units/{unit} removes a non-base unit without prices and resets
that unit's document costs to 0.
POST /api/v1/ingredients/{code}/base-unit/preview and /base-unit change the base unit (every unit gets
a factor to the new base): prices' baseQuantity and DRAFT/PUBLISHED recipe snapshots are rewritten,
zero-cost document rows are priced and published recipes recosted; see app/services/ingredient_rebase.py.
Portal: /api/v1/auth/login, /me, /logout use username/password and an HttpOnly session.
Portal ingredient writes require admin; recipe permissions are view/edit/publish.
Data scopes scope.central_kitchen / scope.branch limit recipe types (none set = both);
admins manage accounts at /api/v1/admin/users.
Food cost (food_cost.view + scope): /api/v1/food-cost/central-kitchen and /branch; see app/food_cost_api.py.
Promotion set menus (portal admin): /api/v1/set-menus; see app/set_menu_api.py.
Branch P&L (pnl.view): HTML /admin/pnl, data /api/v1/pnl-report; see app/pnl_report_api.py.
Recipe PDF display names (portal admin): /api/v1/recipe-display-names.
Monthly price history: /api/v1/material-cost/ingredients and /report (material_cost.view).
Weekly orders missing branches (portal admin): /api/v1/weekly-orders/missing-branches; see app/weekly_orders_api.py.
Order templates (portal admin): /api/v1/order-templates; see app/order_template_api.py.
Power Query: /api/v1/material-order-from (X-API-Key) lists each material's orderfrom (ck/store/market/weekly/supplier);
/api/v1/material-order-from/monthly?year=&month= returns the monthly snapshot.
Stock movement (X-API-Key): /api/v1/stock-movement/waste, /sales-usage, /stockonly-usage and /reconcile?year=&month=
(waste totals per branch, material usage from sales and stock-only items x recipes, branch stock reconciliation);
see app/stock_movement_api.py. Portal report (stock_movement.view) and display units (admin): /api/v1/stock-report;
see app/stock_report_api.py.
Branch P&L (pnl.view): /api/v1/pnl-report?year=, /lines and /mapping; see app/pnl_report_api.py.
Restaurant equipment records for the P&L (portal admin): /api/v1/pnl-equipment; see app/pnl_equipment_api.py.
Accounting invoices and receipts per branch and month (portal admin): /api/v1/accounting-invoices; see
app/accounting_invoice_api.py.
Admin edits of POS documents kept across imports (portal admin): /api/v1/document-edits; see app/document_edit_api.py.
Recipe costing (portal permissions or RECIPE_ADMIN_API_KEY): /api/v1/recipes, /api/v1/recipe-versions and
/api/v1/recipe-lookups; see app/recipe_api.py and docs/recipe-costing/README.md.
"""

import logging
import os
import secrets
import sqlite3
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Annotated
from uuid import uuid4

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Security, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.security import APIKeyHeader
from mysql.connector import Error as MySQLError
from pymongo.errors import ConnectionFailure, DuplicateKeyError, PyMongoError

from app.api_models import (
    Bill,
    BillDetail,
    Branch,
    DailySummary,
    MonthlySummary,
    Page,
    ProductGroupSales,
    SalesFilters,
)
from app.logging_config import configure_logging
from app.portal_auth import COOKIE, PNL_VIEW, require_permission, router as auth_router, users_router
from app.food_cost_api import router as food_cost_router
from app.set_menu_api import router as set_menu_router
from app.material_cost_api import router as material_cost_router
from app.recipe_api import router as recipe_router
from app.weekly_orders_api import router as weekly_orders_router
from app.order_template_api import router as order_template_router
from app.waste_api import router as waste_router
from app.stock_movement_api import router as stock_movement_router
from app.stock_report_api import router as stock_report_router
from app.pnl_report_api import clear_report_cache, router as pnl_report_router
from app.ending_mockup_api import router as ending_mockup_router
from app.pnl_equipment_api import router as pnl_equipment_router
from app.accounting_invoice_api import router as accounting_invoice_router
from app.document_edit_api import router as document_edit_router
from app.repositories.ingredient_repository import IngredientRepository
from app.repositories.sales_repository import SalesRepository
from app.services.recipe_service import RecipeError, recost_after_price_change
from app.repositories.weekly_orders_repository import (
    WeeklyOrdersReport,
    WeeklyOrdersRepository,
    delivery_week,
)
from app.services import update_document_prices
from app.services.ingredient_admin import (
    BaseUnitChange, IngredientCreate, PriceCreate, PriceError, UnitIn, UnitUpdate,
)
from app.services.weekly_orders_pdf import render_weekly_orders_pdf
from app.services import ingredient_admin, ingredient_price_excel, ingredient_rebase

logger = logging.getLogger("app.api")
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


@asynccontextmanager
async def lifespan(app: FastAPI):
    load_dotenv()
    configure_logging('api.log')
    if not os.environ.get("SALES_API_KEY", "").strip():
        logger.error("API startup rejected: SALES_API_KEY is not configured")
        raise RuntimeError("Set SALES_API_KEY before starting the API")
    logger.info("Sales API started")
    yield
    logger.info("Sales API stopped")


app = FastAPI(
    title="POS Sales API", version="1.2.3", lifespan=lifespan,
    description=(
        "Read-only sales data. All data endpoints require X-API-Key over HTTPS. "
        "Decimal amounts and quantities are JSON strings to preserve precision; "
        "convert these columns to decimal numbers in Power Query. "
        "Dates are YYYY-MM-DD, times are HH:MM:SS. Date filters include both endpoints. "
        "Pages start at 1; data=[] means no rows on that page. "
        "Summary totals are calculated from bills, not joined child rows. "
        "NULL monetary fields remain null when no values are available."
    ),
)
# JSON reports (P&L ~170 KB per year) compress to a few KB.
app.add_middleware(GZipMiddleware, minimum_size=1000)
# Writes that cannot change P&L inputs keep the stored P&L reports.
PNL_CACHE_KEEP_PATHS = ("/api/v1/auth", "/api/v1/admin/users", "/api/v1/pnl-report", "/api/v1/weekly-orders",
                        "/api/v1/order-templates")


@app.middleware("http")
async def clear_pnl_report_cache(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    if (request.method in ("POST", "PUT", "PATCH", "DELETE") and 200 <= response.status_code < 300
            and path.startswith("/api/v1/") and not path.startswith(PNL_CACHE_KEEP_PATHS)
            and not path.endswith("preview")):
        await run_in_threadpool(clear_report_cache)
    return response


def require_api_key(key: Annotated[str | None, Security(api_key_header)]):
    _check_key(key, "SALES_API_KEY")


def require_admin_key(request: Request, key: Annotated[str | None, Security(api_key_header)]):
    if request.cookies.get(COOKIE):
        require_permission(request, admin=True)
        return
    _check_key(key, "INGREDIENT_ADMIN_API_KEY")


def require_recipe_key(request: Request, key: Annotated[str | None, Security(api_key_header)]):
    if request.cookies.get(COOKIE):
        path = request.url.path
        if "/recipe-display-names" in path:
            require_permission(request, admin=True)
            return
        permission = "recipes.view"
        if request.method not in ("GET", "HEAD"):
            if path.endswith(("/publish", "/discard", "/costings")):
                permission = "recipes.publish"
            elif not path.endswith(("/cost-preview", "/preview")):
                permission = "recipes.edit"
        require_permission(request, permission)
        return
    _check_key(key, "RECIPE_ADMIN_API_KEY")


def _check_key(key: str | None, variable: str):
    expected = os.environ.get(variable, "")
    if not expected.strip():
        raise HTTPException(status_code=503, detail="API authentication is not configured")
    if key is None or not secrets.compare_digest(key.encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(status_code=401, detail="Invalid or missing API key")


def get_repository(_: Annotated[None, Depends(require_api_key)]) -> SalesRepository:
    # Do not initialize a database connection for unauthorized requests or OpenAPI.
    from app.db import mysql_client

    return SalesRepository(mysql_client)


Repository = Annotated[SalesRepository, Depends(get_repository)]


def get_weekly_orders_repository(
    _: Annotated[None, Depends(require_api_key)],
) -> WeeklyOrdersRepository:
    from app.db import mysql_client

    return WeeklyOrdersRepository(mysql_client)


WeeklyRepository = Annotated[WeeklyOrdersRepository, Depends(get_weekly_orders_repository)]

_api_mongo_client = None


def get_ingredient_repository(_: Annotated[None, Depends(require_admin_key)]) -> IngredientRepository:
    global _api_mongo_client
    if _api_mongo_client is None:
        from app.db import MongoClient

        _api_mongo_client = MongoClient(keep_open=True)
    return IngredientRepository(_api_mongo_client)


Ingredients = Annotated[IngredientRepository, Depends(get_ingredient_repository)]


def get_document_mysql_client(_: Annotated[None, Depends(require_admin_key)]):
    from app.db import mysql_client

    return mysql_client


DocumentsDb = Annotated[object, Depends(get_document_mysql_client)]


def _reprice_documents(code: str, effective_date, repository: IngredientRepository, mysql_client) -> dict:
    """Reprice document_transactions for a saved price; the price stays saved if this fails."""
    try:
        result = update_document_prices.reprice_material(
            code, effective_date, mysql_client=mysql_client, ingredient_repository=repository)
    except Exception:
        logger.exception("Document reprice failed code=%s effective=%s", code, effective_date)
        return {"error": "Recalculating document_transactions failed; rerun: python -m "
                         f"app.services.update_document_prices --code {code} --from {effective_date.isoformat()}"}
    return update_document_prices.summarize_reprice(result)


@app.get("/admin/ingredients", response_class=FileResponse)
def ingredient_admin_page(request: Request):
    """Portal admin page; API keys remain available for server integrations."""
    if not request.cookies.get(COOKIE):
        return RedirectResponse("/login", status_code=303)
    require_permission(request, admin=True)
    return FileResponse(
        Path(__file__).resolve().parent / "templates" / "ingredient_admin.html",
        media_type="text/html",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/admin/pnl", response_class=FileResponse)
def pnl_report_page(request: Request):
    """Portal page for the branch P&L (data from /api/v1/pnl-report)."""
    if not request.cookies.get(COOKIE):
        return RedirectResponse("/login", status_code=303)
    require_permission(request, PNL_VIEW)
    return FileResponse(
        Path(__file__).resolve().parent / "templates" / "pnl_report.html",
        media_type="text/html",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/v1/ingredient-options")
def ingredient_options(repository: Ingredients):
    """Existing categories, groups and unit codes for form suggestions."""
    return repository.get_ingredient_options()


@app.get("/api/v1/ingredients/price-template.xlsx")
def ingredient_price_template(_: Annotated[None, Depends(require_admin_key)]):
    """Blank price import template; material_name is reference text, not an ingredient update."""
    return Response(
        ingredient_price_excel.template_bytes(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="ingredient-price-template.xlsx"',
                 "Cache-Control": "no-store"},
    )

@app.post("/api/v1/ingredients/import-prices", dependencies=[Depends(require_admin_key)])
def import_ingredient_prices(file: UploadFile, repository: Ingredients, documents_db: DocumentsDb):
    """Validate every row before saving manual prices, then reprice affected documents.

    Duplicate code/date pairs use the last row. Database failures can leave partial
    writes; the response explicitly reports saved prices and their repricing results.
    """
    try:
        if not (file.filename or "").lower().endswith(".xlsx"):
            raise HTTPException(status_code=422, detail="รองรับเฉพาะไฟล์ .xlsx")
        content = file.file.read(ingredient_price_excel.MAX_FILE_BYTES + 1)
        documents, duplicates = ingredient_price_excel.validate_workbook(content, repository)
    except ingredient_price_excel.ExcelPriceError as exc:
        logger.warning("Excel price validation rejected: %s", exc)
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    finally:
        file.file.close()
    saved, error = [], None
    for (code, day), document in documents:
        try:
            outcome = repository.upsert_source_price(document)
        except PyMongoError:
            logger.exception("Excel price save failed code=%s effective=%s", code, day)
            error = f"บันทึกราคา {code} วันที่ {day} ไม่สำเร็จ อาจบันทึกไปแล้วบางรายการ กรุณานำเข้าใหม่"
            break
        saved.append({"material_code": code, "active_date": day.isoformat(), "outcome": outcome})
    # All new effective dates must exist before calculating their non-overlapping ranges.
    repriced = [
        {**item, "reprice": _reprice_documents(
            item["material_code"], date.fromisoformat(item["active_date"]),
            repository, documents_db)}
        for item in saved
    ]
    changes = {}
    for item in saved:
        day = date.fromisoformat(item["active_date"])
        changes[item["material_code"]] = min(day, changes.get(item["material_code"], day))
    result = {"saved": len(saved), "duplicates": duplicates, "results": repriced,
              "recipes": recost_after_price_change(changes, repository)}
    if error:
        return JSONResponse(status_code=503, content={**result, "detail": error})
    logger.info("Excel prices imported saved=%d duplicates=%d", len(saved), duplicates)
    return result


@app.get("/api/v1/ingredients/{code}")
def ingredient_detail(code: str, repository: Ingredients):
    """Ingredient with its units and latest price (any source); decimals are strings."""
    ingredient = repository.get_ingredient(code.strip())
    if ingredient is None:
        raise HTTPException(status_code=404, detail=f"Ingredient {code} not found")
    return {
        "ingredient": ingredient_admin.to_json(ingredient),
        "latest_price": ingredient_admin.to_json(repository.get_latest_price(ingredient["code"])),
    }


@app.post("/api/v1/ingredients", status_code=201)
def create_ingredient(data: IngredientCreate, repository: Ingredients, documents_db: DocumentsDb):
    """Create an ingredient and its first manual price, then reprice its documents. 409 if the code exists."""
    if repository.get_ingredient(data.code) is not None:
        raise HTTPException(status_code=409, detail=f"Ingredient {data.code} already exists; add a price instead")
    ingredient = ingredient_admin.build_ingredient_document(data)
    try:
        price = ingredient_admin.build_price_document(ingredient, data.price)
    except PriceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        repository.create_ingredient_with_price(ingredient, price)
    except DuplicateKeyError as exc:
        raise HTTPException(status_code=409, detail=f"Ingredient {data.code} already exists; add a price instead") from exc
    logger.info("Ingredient created code=%s price_unit=%s effective=%s",
                data.code, data.price.unit_code, data.price.effective_date)
    return {"ingredient": ingredient_admin.to_json(ingredient), "price": ingredient_admin.to_json(price),
            "reprice": _reprice_documents(data.code, data.price.effective_date, repository, documents_db)}


@app.post("/api/v1/ingredient-prices")
def create_ingredient_price(data: PriceCreate, repository: Ingredients, documents_db: DocumentsDb, response: Response):
    """Add a manual price (same-date manual price is replaced: 200, else 201) and reprice affected documents."""
    ingredient = repository.get_ingredient(data.ingredient_code)
    if ingredient is None:
        raise HTTPException(status_code=404, detail=f"Ingredient {data.ingredient_code} not found; create it first")
    try:
        price = ingredient_admin.build_price_document(ingredient, data)
    except PriceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    outcome = repository.upsert_source_price(price)
    response.status_code = 201 if outcome == "inserted" else 200
    logger.info("Ingredient price %s code=%s unit=%s effective=%s",
                outcome, data.ingredient_code, data.unit_code, data.effective_date)
    return {"outcome": outcome, "price": ingredient_admin.to_json(price),
            "reprice": _reprice_documents(data.ingredient_code, data.effective_date, repository, documents_db),
            "recipes": recost_after_price_change({data.ingredient_code: data.effective_date}, repository)}


@app.post("/api/v1/ingredients/{code}/units", status_code=201)
def add_ingredient_unit(code: str, data: UnitIn, repository: Ingredients, documents_db: DocumentsDb):
    """Add a unit to an existing ingredient (existing units cannot be changed), then price its
    zero-cost document rows in that unit. 409 if the code or name is already a unit/baseUnit."""
    code = code.strip()
    ingredient = repository.get_ingredient(code)
    if ingredient is None:
        raise HTTPException(status_code=404, detail=f"Ingredient {code} not found")
    unit = ingredient_admin.build_unit_document(data)
    clash = [value for value in dict.fromkeys((unit["code"], unit["name"]))
             if update_document_prices.find_unit(ingredient, value)]
    if clash or not repository.add_unit(code, unit):
        raise HTTPException(status_code=409, detail=f"หน่วย {', '.join(clash) or unit['code']} มีอยู่แล้วใน {code} "
                                                    "(แก้ไขหน่วยเดิมไม่ได้)")
    logger.info("Ingredient unit added code=%s unit=%s factor=%s", code, unit["code"], data.factor_to_base)
    try:
        reprice = update_document_prices.summarize_reprice(update_document_prices.fill_unit_prices(
            code, [unit["code"], unit["name"]], mysql_client=documents_db, ingredient_repository=repository))
    except Exception:
        logger.exception("Unit document pricing failed code=%s unit=%s", code, unit["code"])
        reprice = {"error": "คำนวณราคาเอกสารไม่สำเร็จ รันใหม่ได้ด้วย: python -m "
                            "app.services.update_document_prices --month <เดือน> --year <ปี>"}
    return {"ingredient": ingredient_admin.to_json(repository.get_ingredient(code)),
            "unit": ingredient_admin.to_json(unit), "reprice": reprice}


def _existing_unit(repository: IngredientRepository, code: str, unit_code: str) -> tuple[dict, dict]:
    ingredient = repository.get_ingredient(code)
    if ingredient is None:
        raise HTTPException(status_code=404, detail=f"Ingredient {code} not found")
    unit = next((u for u in ingredient.get("units") or [] if u["code"] == unit_code), None)
    if unit is None:
        raise HTTPException(status_code=404, detail=f"ไม่พบหน่วย {unit_code} ใน {code}")
    return ingredient, unit


@app.put("/api/v1/ingredients/{code}/units/{unit_code}")
def update_ingredient_unit(code: str, unit_code: str, data: UnitUpdate, repository: Ingredients,
                           documents_db: DocumentsDb):
    """Change a unit's name and factorToBase (the code is fixed; base unit factor stays 1).

    Prices recorded in the unit get a recalculated baseQuantity. Only document rows whose
    material_unit is this unit (code, old or new name) are repriced, overwriting existing costs.
    Re-saving the same values safely repeats the price and document recalculation.
    """
    code, unit_code = code.strip(), unit_code.strip()
    ingredient, previous = _existing_unit(repository, code, unit_code)
    if unit_code == ingredient["baseUnit"] and data.factor_to_base != 1:
        raise HTTPException(status_code=422, detail=f"หน่วยฐาน {unit_code} ต้องมี factorToBase = 1")
    unit = ingredient_admin.build_unit_document(UnitIn(code=unit_code, **data.model_dump()))
    others = {**ingredient, "units": [u for u in ingredient["units"] if u["code"] != unit_code],
              "baseUnit": "" if unit_code == ingredient["baseUnit"] else ingredient["baseUnit"]}
    if unit["name"] != unit_code and update_document_prices.find_unit(others, unit["name"]):
        raise HTTPException(status_code=409, detail=f"ชื่อหน่วย {unit['name']} ซ้ำกับหน่วยอื่นของ {code}")
    if not repository.update_unit(code, unit_code, previous, unit):
        raise HTTPException(status_code=409, detail="หน่วยถูกแก้ไขพร้อมกัน กรุณาค้นหาแล้วลองใหม่")
    logger.info("Ingredient unit updated code=%s unit=%s factor=%s->%s", code, unit_code,
                previous["factorToBase"], data.factor_to_base)
    try:
        rebased = repository.rebase_prices(code, unit)
        reprice = update_document_prices.summarize_reprice(update_document_prices.price_code_rows(
            code, [unit_code, previous["name"], unit["name"]], zero_cost_only=False,
            mysql_client=documents_db, ingredient_repository=repository))
    except Exception:
        logger.exception("Unit update follow-up failed code=%s unit=%s", code, unit_code)
        rebased, reprice = None, {"error": "บันทึกหน่วยแล้ว แต่คำนวณราคาไม่สำเร็จ กรุณากดบันทึกค่าเดิมอีกครั้ง"}
    # Rebased prices change the price per base unit on every date.
    return {"ingredient": ingredient_admin.to_json(repository.get_ingredient(code)),
            "unit": ingredient_admin.to_json(unit), "rebased_prices": rebased, "reprice": reprice,
            "recipes": recost_after_price_change({code: None}, repository) if rebased is not None else None}


@app.delete("/api/v1/ingredients/{code}/units/{unit_code}")
def delete_ingredient_unit(code: str, unit_code: str, repository: Ingredients, documents_db: DocumentsDb):
    """Remove a non-base unit that no price uses; its document rows' costs are reset to 0."""
    code, unit_code = code.strip(), unit_code.strip()
    ingredient, unit = _existing_unit(repository, code, unit_code)
    if unit_code == ingredient["baseUnit"]:
        raise HTTPException(status_code=422, detail=f"ลบหน่วยฐาน {unit_code} ไม่ได้")
    prices = repository.count_prices_in_unit(code, unit_code)
    if prices:
        raise HTTPException(status_code=409, detail=f"มีราคา {prices} รายการที่บันทึกด้วยหน่วย {unit_code} "
                                                    "กรุณาบันทึกราคาวันเดียวกันด้วยหน่วยอื่นแทนก่อนลบ")
    if not repository.remove_unit(code, unit_code):
        raise HTTPException(status_code=409, detail=f"ลบหน่วย {unit_code} ไม่ได้ (ต้องเหลืออย่างน้อย 1 หน่วย)")
    logger.info("Ingredient unit removed code=%s unit=%s", code, unit_code)
    try:
        reset = {"rows": update_document_prices.reset_unit_costs(
            code, [unit_code, unit["name"]], mysql_client=documents_db)}
    except Exception:
        logger.exception("Unit cost reset failed code=%s unit=%s", code, unit_code)
        reset = {"error": f"ลบหน่วยแล้ว แต่ล้างราคาเอกสารไม่สำเร็จ กรุณาตั้ง material_cost = 0 ของ {code} "
                          f"หน่วย {unit_code} / {unit['name']} ใน document_transactions"}
    return {"ingredient": ingredient_admin.to_json(repository.get_ingredient(code)), "reset": reset}


@app.post("/api/v1/ingredients/{code}/base-unit/preview", dependencies=[Depends(require_admin_key)])
def preview_ingredient_base_unit(code: str, data: BaseUnitChange, repository: Ingredients, documents_db: DocumentsDb):
    """What changing the base unit would rewrite; `errors` lists blockers. Nothing is saved."""
    try:
        return ingredient_rebase.preview(code.strip(), data, repository, documents_db)
    except ingredient_rebase.RebaseError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc


@app.post("/api/v1/ingredients/{code}/base-unit", dependencies=[Depends(require_admin_key)])
def change_ingredient_base_unit(code: str, data: BaseUnitChange, repository: Ingredients, documents_db: DocumentsDb):
    """Change the base unit; units keep their meaning via factors to the new base.

    Rewrites price baseQuantity/baseUnit and DRAFT/PUBLISHED recipe snapshots, prices zero-cost
    document rows (existing POS costs are per document unit and kept) and recosts published recipes.
    If a follow-up step fails, sending the same request again resumes it.
    """
    code = code.strip()
    try:
        result = ingredient_rebase.apply(code, data, repository, documents_db)
    except ingredient_rebase.RebaseError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc
    except Exception:
        logger.exception("Base unit change failed code=%s base=%s", code, data.base_unit)
        raise HTTPException(status_code=500, detail="เปลี่ยนหน่วยฐานไม่สำเร็จครบทุกขั้น กรุณากดยืนยันค่าเดิมอีกครั้ง "
                                                    "(ระบบจะทำต่อจากขั้นที่ค้าง)")
    result["recipes"] = recost_after_price_change({code: None}, repository)
    result["ingredient"] = ingredient_admin.to_json(repository.get_ingredient(code))
    return result


@app.get("/reports/weekly-orders", response_class=FileResponse)
def weekly_orders_page():
    """Public HTML shell only; report data requires X-API-Key.

    Select a Gregorian year, month and Monday-Saturday delivery week.
    December 2026 week 1 includes November 30 through December 5.
    The PDF button downloads a server-rendered PDF from /api/v1/weekly-orders/report.pdf.
    """
    return FileResponse(
        Path(__file__).resolve().parent / "templates" / "weekly_orders.html",
        media_type="text/html",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/v1/weekly-orders/report", response_model=WeeklyOrdersReport)
def weekly_orders_report(
    repository: WeeklyRepository,
    year: Annotated[int, Query(ge=1, le=9998)],
    month: Annotated[int, Query(ge=1, le=12)],
    week: Annotated[int, Query(ge=1, le=6)],
):
    """Delivery-date report with all branches and per-product/unit daily totals.

    Weeks may cross month/year boundaries; Sundays are excluded.
    Quantities are exact decimal strings. Different units are never added together.
    """
    return JSONResponse(
        content=_weekly_report(repository, year, month, week),
        headers={"Cache-Control": "no-store"},
    )


@app.get(
    "/api/v1/weekly-orders/report.pdf",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
def weekly_orders_report_pdf(
    repository: WeeklyRepository,
    year: Annotated[int, Query(ge=1, le=9998)],
    month: Annotated[int, Query(ge=1, le=12)],
    week: Annotated[int, Query(ge=1, le=6)],
):
    """Same report as a server-rendered A4 landscape PDF with table colors."""
    report = _weekly_report(repository, year, month, week)
    try:
        pdf = render_weekly_orders_pdf(report)
    except Exception as exc:
        error_id = uuid4().hex
        logger.exception("Weekly orders PDF rendering failed error_id=%s", error_id)
        raise HTTPException(status_code=500, detail=f"PDF rendering failed (error_id={error_id})") from exc
    filename = f"weekly-orders-{year}-{month:02d}-week{week}.pdf"
    return Response(pdf, media_type="application/pdf", headers={
        "Cache-Control": "no-store",
        "Content-Disposition": f'attachment; filename="{filename}"',
    })


def _weekly_report(repository: WeeklyOrdersRepository, year: int, month: int, week: int) -> dict:
    try:
        delivery_week(year, month, week)
    except ValueError as exc:
        logger.info("Invalid weekly orders report period year=%s month=%s week=%s", year, month, week)
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return repository.report(year, month, week).model_dump(mode="json")


def filters(filters: Annotated[SalesFilters, Query()]) -> SalesFilters:
    if filters.end_date < filters.start_date:
        raise HTTPException(status_code=422, detail="end_date must be on or after start_date")
    return filters


Filters = Annotated[SalesFilters, Depends(filters)]


@app.exception_handler(RecipeError)
def recipe_error(request: Request, exc: RecipeError):
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


# Auth runs before the router's database dependencies.
app.include_router(auth_router)
app.include_router(users_router)
app.include_router(material_cost_router)
app.include_router(food_cost_router)
app.include_router(set_menu_router)
app.include_router(weekly_orders_router)
app.include_router(order_template_router)
app.include_router(waste_router)
app.include_router(stock_movement_router, dependencies=[Depends(require_api_key)])
app.include_router(stock_report_router)
app.include_router(pnl_report_router)
app.include_router(ending_mockup_router)
app.include_router(pnl_equipment_router)
app.include_router(accounting_invoice_router)
app.include_router(document_edit_router)
app.include_router(recipe_router, dependencies=[Depends(require_recipe_key)])


@app.exception_handler(MySQLError)
@app.exception_handler(ConnectionError)
@app.exception_handler(ConnectionFailure)
@app.exception_handler(sqlite3.Error)
def database_error(request: Request, exc: Exception):
    error_id = uuid4().hex
    # Do not expose SQL, credentials, query values or DB exception text to clients.
    logger.error(
        "API database request failed error_id=%s method=%s error_type=%s",
        error_id, request.method, type(exc).__name__,
    )
    return JSONResponse(status_code=503, content={
        "detail": "Database temporarily unavailable", "error_id": error_id,
    })


@app.get("/api/v1/branches", response_model=list[Branch])
def branches(repository: Repository):
    """List the configured branches, ordered by branch key."""
    return repository.list_branches()


@app.get("/api/v1/material-order-from", dependencies=[Depends(require_api_key)])
def material_order_from(response: Response):
    """One row per material: orderfrom (ck/store/market/weekly/supplier) chosen by admin or the only template.

    orderfrom_status is SELECTED, SINGLE or UNRESOLVED (several templates, orderfrom null);
    orderfrom_options lists every template containing the material. Times are UTC.
    """
    from app.repositories.order_template_repository import OrderTemplateRepository
    from app.repositories.recipe_repository import open_connection

    with open_connection() as connection:
        rows = OrderTemplateRepository(connection).materials()
    response.headers["Cache-Control"] = "no-store"
    return [{**row, "selected_at": row["selected_at"].isoformat() if row["selected_at"] else None}
            for row in rows]


@app.get("/api/v1/material-order-from/monthly", dependencies=[Depends(require_api_key)])
def material_order_from_monthly(response: Response, year: Annotated[int, Query(ge=2000, le=9999)],
                                month: Annotated[int | None, Query(ge=1, le=12)] = None):
    """Monthly orderfrom per material (one year, or one month); merge with documents on year, month, material_code.

    Rows are upserted daily for the current month, so a closed month keeps its last value. Times are UTC.
    """
    from app.repositories.order_template_repository import OrderTemplateRepository
    from app.repositories.recipe_repository import open_connection

    with open_connection() as connection:
        rows = OrderTemplateRepository(connection).monthly(year, month)
    response.headers["Cache-Control"] = "no-store"
    return [{**row, "first_seen_at": row["first_seen_at"].isoformat(), "updated_at": row["updated_at"].isoformat()}
            for row in rows]


@app.get("/api/v1/bills", response_model=Page[Bill])
def bills(repository: Repository, options: Filters):
    """List bills; follow page through total_pages when importing into Excel.

    For a consistent export, refresh a historical date range after imports finish.
    Separate page requests do not share a database snapshot.
    """
    rows, total = repository.list_bills(**options.model_dump())
    return {
        "data": rows, "total": total, "page": options.page, "page_size": options.page_size,
        "total_pages": (total + options.page_size - 1) // options.page_size,
    }


@app.get("/api/v1/bills/{bill_id:path}", response_model=BillDetail)
def bill_detail(bill_id: str, repository: Repository):
    """Get one bill including ordered products, discounts and payments.

    Payment references and raw card details are deliberately excluded.
    """
    if not bill_id or len(bill_id) > 50:
        raise HTTPException(status_code=422, detail="bill_id must contain 1 to 50 characters")
    result = repository.get_bill(bill_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Bill not found")
    return result


@app.get("/api/v1/sales-summary", response_model=Page[DailySummary])
def sales_summary(repository: Repository, options: Filters):
    """Summarize each date/branch; total counts groups, not individual bills."""
    rows, total = repository.sales_summary(**options.model_dump())
    return {
        "data": rows, "total": total, "page": options.page, "page_size": options.page_size,
        "total_pages": (total + options.page_size - 1) // options.page_size,
    }


@app.get(
    "/api/v1/monthly-sales-summary",
    response_model=list[MonthlySummary],
)
def monthly_sales_summary(
    repository: Repository,
    year: Annotated[int, Query(ge=1000, le=9999)],
    month: Annotated[int | None, Query(ge=1, le=12)] = None,
    branch_key: Annotated[
        str | None, Query(min_length=1, max_length=3)
    ] = None,
):
    """Summarize bills by month and branch without splitting totals by day."""
    return repository.monthly_sales_summary(
        year=year,
        month=month,
        branch_key=branch_key,
    )


@app.get(
    "/api/v1/sales-by-product-group",
    response_model=list[ProductGroupSales],
)
def sales_by_product_group(
    repository: Repository,
    year: Annotated[int, Query(ge=1, le=65535)],
    month: Annotated[int | None, Query(ge=1, le=12)] = None,
    branch_key: Annotated[
        str | None, Query(min_length=1, max_length=3)
    ] = None,
):
    """Monthly sales by normalized product group, with discounts deducted from Food."""
    return repository.sales_by_product_group(
        year=year,
        month=month,
        branch_key=branch_key,
    )
