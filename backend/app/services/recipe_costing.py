"""Recipe cost calculation (Decimal, LATEST_EFFECTIVE prices).

For each formula line:
    base_quantity  = quantity x factorToBase / yieldFactor   (snapshot in formula_json; yield blank = 1)
    price per base = price.amount / baseQuantity            (latest ingredient_prices on/before cost_date)
    line_cost      = base_quantity x price per base

quantity is the usable amount after trimming/loss; dividing by yieldFactor gives the amount bought.

A material produced by a recipe is costed from that recipe instead of ingredient_prices, choosing
the cost branch's own recipe first, then the standard branch / central kitchen recipe. A line whose
price cannot be resolved has no cost and the result is incomplete (never costed as zero).
"""

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from bson.decimal128 import Decimal128

THAI_TZ = ZoneInfo("Asia/Bangkok")
CALCULATION_VERSION = "recipe-cost-v1"
COST_SCALE = Decimal("0.00000001")  # DECIMAL(24,8) in recipe_costings
MAX_DEPTH = 10

MISSING_INGREDIENT = "ไม่พบวัตถุดิบ"
MISSING_PRICE = "ไม่พบราคา"
BASE_UNIT_CHANGED = "หน่วยฐานไม่ตรงกับราคา"
INVALID_PRICE = "ราคาไม่ถูกต้อง"
UPSTREAM_INCOMPLETE = "สูตรย่อยคิดต้นทุนไม่ครบ"
UPSTREAM_UNIT = "ไม่พบหน่วยผลผลิตของสูตรย่อย"
RECIPE_CYCLE = "สูตรอ้างอิงวน"


def to_decimal(value) -> Decimal:
    if isinstance(value, Decimal128):
        return value.to_decimal()
    return Decimal(str(value))


def plain(value) -> str | None:
    """Exact decimal string without exponent or trailing zeros (150.000000 -> 150)."""
    if value is None:
        return None
    text = format(to_decimal(value).normalize(), "f")
    return "0" if text in ("-0", "") else text


def quantize(value: Decimal) -> Decimal:
    return value.quantize(COST_SCALE, ROUND_HALF_UP)


def thai_date(value: datetime) -> date:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(THAI_TZ).date()


def find_unit(ingredient: dict, unit: str):
    """(code, name, factorToBase) of the ingredient unit matching code or name, else None."""
    unit = (unit or "").strip()
    for item in ingredient.get("units") or []:
        if unit in ((item.get("code") or "").strip(), (item.get("name") or "").strip()):
            return item["code"], item.get("name") or item["code"], to_decimal(item["factorToBase"])
    base_unit = (ingredient.get("baseUnit") or "").strip()
    if unit and unit == base_unit:
        return base_unit, base_unit, Decimal(1)
    return None


def yield_factor(line: dict) -> Decimal:
    value = line.get("yieldFactor")
    return Decimal(1) if value is None else to_decimal(value)


def line_base_quantity(line: dict) -> Decimal:
    """Base units of the material bought for a formula line (usable quantity / yield)."""
    return to_decimal(line["quantity"]) * to_decimal(line["factorToBase"]) / yield_factor(line)


@dataclass
class BasePrice:
    per_base: Decimal | None
    base_unit: str | None = None
    effective: date | None = None
    source: str | None = None
    missing: str | None = None
    detail: dict | None = None


class CostCalculator:
    """Costs formulas on one cost date; caches Mongo lookups and sub-recipe costs per request."""

    def __init__(self, recipe_repository, ingredient_repository, cost_date: date):
        self.recipes = recipe_repository
        self.ingredient_repository = ingredient_repository
        self.cost_date = cost_date
        self._ingredients: dict = {}
        self._history: dict = {}
        self._sub_costs: dict = {}

    def _load(self, codes) -> None:
        missing = sorted({c for c in codes if c not in self._ingredients})
        if not missing:
            return
        found = self.ingredient_repository.find_ingredients(missing)
        history = self.ingredient_repository.get_price_history_by_codes(missing, self.cost_date)
        for code in missing:
            self._ingredients[code] = found.get(code)
            self._history[code] = history.get(code, [])

    def ingredient(self, code: str) -> dict | None:
        self._load([code])
        return self._ingredients[code]

    def cost(self, formula: dict, output_quantity, branch_key: str | None, *, recipe_id: int | None = None,
             stack: tuple = ()) -> dict:
        """Cost a formula_json; returns CostResult fields (Decimals) plus `lines` and `is_complete`."""
        stack = (*stack, recipe_id) if recipe_id is not None else stack
        lines = formula.get("ingredients") or []
        self._load(line["materialCode"] for line in lines)
        result_lines, material_cost, complete = [], Decimal(0), True
        for line in lines:
            base_quantity = line_base_quantity(line)
            price = self._base_price(line["materialCode"], branch_key, stack)
            if price.missing is None and price.base_unit != line["baseUnit"]:
                price = BasePrice(None, missing=BASE_UNIT_CHANGED,
                                  detail={"formulaBaseUnit": line["baseUnit"], "priceBaseUnit": price.base_unit})
            line_cost = None
            if price.missing is None:
                line_cost = quantize(base_quantity * price.per_base)
                material_cost += line_cost
            else:
                complete = False
            result_lines.append({
                "line_no": line["lineNo"], "material_code": line["materialCode"],
                "material_name": line["materialName"], "quantity": to_decimal(line["quantity"]),
                "unit_code": line["unitCode"], "factor_to_base": to_decimal(line["factorToBase"]),
                "yield_factor": yield_factor(line),
                "base_quantity": base_quantity, "base_unit": line["baseUnit"],
                "unit_price": price.per_base, "line_cost": line_cost, "price_effective_at": price.effective,
                "price_source": price.source, "missing_reason": price.missing, "price_detail": price.detail,
            })
        output_quantity = to_decimal(output_quantity)
        additional_cost = Decimal(0)
        total = material_cost + additional_cost
        return {
            "cost_date": self.cost_date, "cost_branch_key": branch_key,
            "material_cost": material_cost, "additional_cost": additional_cost, "total_cost": total,
            "output_quantity": output_quantity,
            "unit_cost": quantize(total / output_quantity) if complete else None,
            "is_complete": complete, "lines": result_lines,
        }

    def base_price(self, code: str, branch_key: str | None) -> BasePrice:
        """Price per base unit of `code` on cost_date, as a formula line would be costed."""
        self._load([code])
        return self._base_price(code, branch_key, ())

    def _base_price(self, code: str, branch_key: str | None, stack: tuple) -> BasePrice:
        ingredient = self._ingredients.get(code)
        if ingredient is None:
            return BasePrice(None, missing=MISSING_INGREDIENT)
        producer = self.recipes.find_producer(code, branch_key, self.cost_date)
        if producer is not None:
            return self._recipe_price(ingredient, producer, branch_key, stack)
        history = self._history.get(code) or []
        if not history:
            return BasePrice(None, missing=MISSING_PRICE)
        doc = history[-1]  # oldest first, all effective on or before cost_date
        base_quantity = to_decimal(doc.get("baseQuantity", 0))
        if base_quantity <= 0:
            return BasePrice(None, missing=INVALID_PRICE)
        source_type = (doc.get("source") or {}).get("type") or "legacy"
        return BasePrice(
            to_decimal(doc["price"]["amount"]) / base_quantity, doc.get("baseUnit"),
            thai_date(doc["effectiveAt"]), f"ingredient_prices:{source_type}",
            detail={"priceId": str(doc.get("_id")), "amount": plain(doc["price"]["amount"]),
                    "quantity": plain(doc["price"].get("quantity")), "unitCode": doc["price"].get("unitCode"),
                    "baseQuantity": plain(base_quantity), "sourceType": source_type})

    def _recipe_price(self, ingredient: dict, producer: dict, branch_key: str | None, stack: tuple) -> BasePrice:
        recipe, version = producer["recipe"], producer["version"]
        source = f"recipe:{recipe['recipe_code']} V{version['version_no']}"
        detail = {"recipeId": recipe["id"], "recipeCode": recipe["recipe_code"], "versionId": version["id"],
                  "versionNo": version["version_no"]}
        if recipe["id"] in stack or len(stack) >= MAX_DEPTH:
            return BasePrice(None, source=source, missing=RECIPE_CYCLE, detail=detail)
        unit = find_unit(ingredient, version["output_unit_code"])
        if unit is None:
            return BasePrice(None, source=source, missing=UPSTREAM_UNIT, detail=detail)
        # Central kitchen output has no branch context; standard recipes keep the caller's branch.
        sub_branch = None if recipe["recipe_type"] == "CENTRAL_KITCHEN" else (recipe["branch_key"] or branch_key)
        key = (version["id"], sub_branch)
        if key not in self._sub_costs:
            self._sub_costs[key] = self.cost(version["formula_json"], version["output_quantity"], sub_branch,
                                             recipe_id=recipe["id"], stack=stack)
        sub = self._sub_costs[key]
        if not sub["is_complete"]:
            return BasePrice(None, source=source, missing=UPSTREAM_INCOMPLETE, detail=detail)
        detail.update(unitCost=plain(sub["unit_cost"]), outputUnitCode=unit[0], factorToBase=plain(unit[2]))
        return BasePrice(sub["unit_cost"] / unit[2], ingredient.get("baseUnit"), version["effective_from"],
                         source, detail=detail)


def details_json(cost: dict, version: dict, recipe: dict) -> dict:
    """Snapshot stored in recipe_costings.details_json."""
    return {
        "calculationVersion": CALCULATION_VERSION,
        "recipeId": recipe["id"], "recipeCode": recipe["recipe_code"],
        "versionId": version["id"], "versionNo": version["version_no"],
        "lines": [{
            "lineNo": line["line_no"], "materialCode": line["material_code"], "materialName": line["material_name"],
            "quantity": plain(line["quantity"]), "unitCode": line["unit_code"],
            "factorToBase": plain(line["factor_to_base"]), "yieldFactor": plain(line["yield_factor"]),
            "baseQuantity": plain(line["base_quantity"]),
            "baseUnit": line["base_unit"], "unitPrice": plain(line["unit_price"]),
            "lineCost": plain(line["line_cost"]),
            "priceEffectiveAt": line["price_effective_at"].isoformat() if line["price_effective_at"] else None,
            "priceSource": line["price_source"], "price": line["price_detail"],
        } for line in cost["lines"]],
        "additionalCosts": [],
    }
