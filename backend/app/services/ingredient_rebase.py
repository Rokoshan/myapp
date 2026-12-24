"""Change an ingredient's base unit and rewrite everything stored relative to the old base.

Every existing unit keeps its physical meaning; the admin gives each unit's factor to the new
base (e.g. ไก่ตัว: base ตัว -> กรัม with ตัว = 850, กิโลกรัม = 1000). Applying it:

1. replaces baseUnit/units in MongoDB (only if the ingredient still matches the preview),
2. recalculates baseQuantity/baseUnit of every price (price.quantity x factor of price.unitCode),
3. rewrites baseUnit/factorToBase snapshots of DRAFT and PUBLISHED recipe versions using the code,
4. prices zero-cost document rows (POS costs are per document unit and stay valid),
5. recosts published recipes (done by the caller).

Steps 2-4 are idempotent: if a run fails after step 1, sending the same request again resumes.
"""

import logging
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal

from bson.decimal128 import Decimal128

from app.services import update_document_prices
from app.services.ingredient_admin import BaseUnitChange, build_unit_document
from app.services.recipe_costing import THAI_TZ, plain

logger = logging.getLogger(__name__)

DOCUMENT_UNITS_SQL = (
    "SELECT TRIM(material_unit) AS unit, COUNT(*) AS rows_count, SUM(material_cost = 0) AS zero_cost, "
    "MIN(document_date) AS first_date, MAX(document_date) AS last_date "
    "FROM document_transactions WHERE material_code = %s GROUP BY TRIM(material_unit) ORDER BY unit"
)


class RebaseError(Exception):
    def __init__(self, status: int, detail):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _decimal(value) -> Decimal:
    if isinstance(value, Decimal128):
        return value.to_decimal()
    return Decimal(str(value))


@contextmanager
def recipe_repository():
    from app.repositories.recipe_repository import RecipeRepository, open_connection

    with open_connection() as connection:
        yield RecipeRepository(connection)


def _plan(code: str, data: BaseUnitChange, repository, recipes, mysql_client) -> dict:
    ingredient = repository.get_ingredient(code)
    if ingredient is None:
        raise RebaseError(404, f"Ingredient {code} not found")
    units = [build_unit_document(unit) for unit in data.units]
    target = {"baseUnit": data.base_unit, "units": units}
    resumed = ingredient["baseUnit"] == data.base_unit and _same_units(ingredient.get("units"), units)
    if not resumed and ingredient["baseUnit"] != data.current_base_unit:
        raise RebaseError(409, f"หน่วยฐานของ {code} ตอนนี้คือ {ingredient['baseUnit']} "
                               f"ไม่ใช่ {data.current_base_unit} กรุณาค้นหาใหม่")
    errors = []
    if not resumed:
        given = {unit["code"] for unit in units}
        missing = [value for value in dict.fromkeys(
            [ingredient["baseUnit"], *(unit["code"] for unit in ingredient.get("units") or [])])
            if value not in given]
        if missing:
            errors.append(f"ต้องระบุอัตราส่วนของหน่วยเดิมทุกหน่วยเทียบกับ {data.base_unit}: {', '.join(missing)}")

    prices = []
    for price in repository.list_prices(code):
        unit = update_document_prices.find_unit(target, price["price"].get("unitCode"))
        effective = price.get("effectiveAt")
        if isinstance(effective, datetime):
            effective = (effective if effective.tzinfo else effective.replace(tzinfo=timezone.utc)) \
                .astimezone(THAI_TZ).date()
        item = {"id": str(price["_id"]), "effective_date": effective,
                "source": (price.get("source") or {}).get("type"),
                "amount": plain(_decimal(price["price"]["amount"])), "quantity": plain(_decimal(price["price"]["quantity"])),
                "unit": price["price"].get("unitCode"),
                "old_base": f"{plain(_decimal(price.get('baseQuantity') or 0))} {price.get('baseUnit')}"}
        if unit is None:
            errors.append(f"ราคาวันที่ {effective} ใช้หน่วย {item['unit']} ที่ไม่มีในหน่วยใหม่")
        else:
            base_quantity = _decimal(price["price"]["quantity"]) * unit[2]
            item.update(new_base=f"{plain(base_quantity)} {data.base_unit}", _write=(
                price["_id"], base_quantity, unit[1]))
        prices.append(item)

    versions = []
    for version in recipes.versions_using_material(code):
        lines = []
        for line in version["formula_json"].get("ingredients") or []:
            if line.get("materialCode") != code:
                continue
            unit = update_document_prices.find_unit(target, line.get("unitCode"))
            if unit is None:
                errors.append(f"สูตร {version['recipe_code']} V{version['version_no']} บรรทัด {line.get('lineNo')} "
                              f"ใช้หน่วย {line.get('unitCode')} ที่ไม่มีในหน่วยใหม่")
                continue
            lines.append({"line_no": line.get("lineNo"), "quantity": line.get("quantity"), "unit": unit[0],
                          "old": f"{line.get('factorToBase')} {line.get('baseUnit')}",
                          "new": f"{plain(unit[2])} {data.base_unit}"})
        versions.append({"id": version["id"], "recipe_code": version["recipe_code"],
                         "recipe_name": version["recipe_name"], "version_no": version["version_no"],
                         "status": version["status"], "lines": lines})

    documents = []
    with mysql_client.get_cursor() as cursor:
        cursor.execute(DOCUMENT_UNITS_SQL, (code,))
        for row in cursor.fetchall():
            documents.append({
                "unit": row["unit"], "rows": int(row["rows_count"]), "zero_cost": int(row["zero_cost"] or 0),
                "first_date": row["first_date"], "last_date": row["last_date"],
                "known_before": update_document_prices.find_unit(ingredient, row["unit"]) is not None,
                "known_after": update_document_prices.find_unit(target, row["unit"]) is not None})
    return {"ingredient": ingredient, "units": units, "resumed": resumed, "errors": errors,
            "prices": prices, "versions": versions, "documents": documents}


def _same_units(current, units) -> bool:
    def key(items):
        return [(u["code"], u.get("name") or u["code"], _decimal(u["factorToBase"])) for u in items or []]
    return key(current) == key(units)


def _public(plan: dict, code: str, data: BaseUnitChange) -> dict:
    ingredient = plan["ingredient"]
    return {
        "code": code, "name": ingredient.get("name"), "current_base_unit": ingredient["baseUnit"],
        "base_unit": data.base_unit, "already_applied": plan["resumed"], "errors": plan["errors"],
        "units": [{"code": u["code"], "name": u["name"], "factor_to_base": plain(_decimal(u["factorToBase"]))}
                  for u in plan["units"]],
        "prices": [{k: v for k, v in item.items() if k != "_write"} for item in plan["prices"]],
        "recipe_versions": plan["versions"],
        "documents": plan["documents"],
    }


def preview(code: str, data: BaseUnitChange, repository, mysql_client, recipes=None) -> dict:
    """What `apply` would change; `errors` lists blockers (nothing is written)."""
    if recipes is None:
        with recipe_repository() as recipes:
            return _public(_plan(code, data, repository, recipes, mysql_client), code, data)
    return _public(_plan(code, data, repository, recipes, mysql_client), code, data)


def apply(code: str, data: BaseUnitChange, repository, mysql_client, recipes=None) -> dict:
    if recipes is None:
        with recipe_repository() as recipes:
            return _apply(code, data, repository, mysql_client, recipes)
    return _apply(code, data, repository, mysql_client, recipes)


def _apply(code: str, data: BaseUnitChange, repository, mysql_client, recipes) -> dict:
    plan = _plan(code, data, repository, recipes, mysql_client)
    if plan["errors"]:
        raise RebaseError(422, plan["errors"])
    ingredient = plan["ingredient"]
    if not plan["resumed"] and not repository.replace_base_unit(code, ingredient, data.base_unit, plan["units"]):
        raise RebaseError(409, "ข้อมูลหน่วยถูกแก้ไขพร้อมกัน กรุณาดูตัวอย่างใหม่")
    logger.info("Ingredient base unit changed code=%s base=%s->%s units=%s", code, data.current_base_unit,
                data.base_unit, ",".join(f"{u['code']}={u['factorToBase']}" for u in plan["units"]))
    rebased = sum(repository.set_price_base(*item["_write"][:2], data.base_unit, item["_write"][2])
                  for item in plan["prices"])
    target = {"baseUnit": data.base_unit, "units": plan["units"]}
    rewritten = 0
    with recipes.transaction():
        for version in recipes.versions_using_material(code, for_update=True):
            formula = version["formula_json"]
            for line in formula.get("ingredients") or []:
                if line.get("materialCode") == code:
                    unit = update_document_prices.find_unit(target, line.get("unitCode"))
                    if unit is None:  # added between preview and lock; keep the snapshot, costing flags it
                        continue
                    line.update(unitCode=unit[0], baseUnit=data.base_unit, factorToBase=plain(unit[2]))
            recipes.replace_unit_snapshot(version["id"], formula)
            rewritten += 1
    logger.info("Ingredient base unit follow-up code=%s prices=%d recipe_versions=%d", code, rebased, rewritten)
    filled = update_document_prices.summarize_reprice(update_document_prices.price_code_rows(
        code, None, zero_cost_only=True, mysql_client=mysql_client, ingredient_repository=repository))
    return {**_public(plan, code, data), "rebased_prices": rebased, "rewritten_versions": rewritten,
            "reprice": filled}
