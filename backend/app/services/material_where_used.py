"""Recipes that use a material on a business date, directly or through semi-finished recipes.

Quantities are per batch of each recipe (its output_quantity), in the material's base unit:
    direct:   base = sum(line.quantity x line.factorToBase / line.yieldFactor) of the material's lines
    indirect: base = (material base per semi batch / semi batch in semi base units) x semi base used
A semi recipe is followed only into recipes that would actually cost it (same rule as costing:
the branch's own producer first, else the standard / central kitchen one).
"""

from datetime import date
from decimal import Decimal

from app.services.recipe_costing import (
    MAX_DEPTH, CostCalculator, find_unit, line_base_quantity, plain, quantize, to_decimal,
)

MAX_ROWS = 500
UNIT_UNKNOWN = "แปลงหน่วยผลผลิตของสูตรย่อยไม่ได้"


class WhereUsed:
    def __init__(self, recipe_repository, ingredient_repository, business_date: date):
        self.recipes = recipe_repository
        self.business_date = business_date
        self.calculator = CostCalculator(recipe_repository, ingredient_repository, business_date)
        self._versions: dict = {}
        self._producers: dict = {}
        self.rows: list[dict] = []
        self.truncated = False

    def _version(self, version_id: int) -> dict:
        if version_id not in self._versions:
            self._versions[version_id] = self.recipes.get_version(version_id)
        return self._versions[version_id]

    def _producer_id(self, material_code: str, branch_key: str | None) -> int | None:
        key = (material_code, branch_key)
        if key not in self._producers:
            found = self.recipes.find_producer(material_code, branch_key, self.business_date)
            self._producers[key] = found["recipe"]["id"] if found else None
        return self._producers[key]

    def run(self, code: str) -> dict | None:
        material = self.calculator.ingredient(code)
        if material is None:
            return None
        self.root = code
        self._expand(code, Decimal(1), None, (), material.get("baseUnit"))
        self.rows.sort(key=lambda row: (len(row["via"]), row["recipe_code"]))
        return {"code": code, "name": material.get("name"), "base_unit": material.get("baseUnit"),
                "date": self.business_date.isoformat(), "items": self.rows, "truncated": self.truncated}

    def _expand(self, used_code: str, per_used_base: Decimal | None, issue: str | None,
                via: tuple, base_unit: str | None) -> None:
        """per_used_base: base units of the root material in one base unit of `used_code`."""
        producer_id = via[-1]["recipe_id"] if via else None
        for recipe in self.recipes.effective_users_of(used_code, self.business_date):
            if any(step["recipe_id"] == recipe["id"] for step in via) or len(via) >= MAX_DEPTH:
                continue
            if producer_id is not None and self._producer_id(used_code, recipe["branch_key"]) != producer_id:
                continue
            if len(self.rows) >= MAX_ROWS:
                self.truncated = True
                return
            version = self._version(recipe["version_id"])
            lines = [line for line in version["formula_json"].get("ingredients") or []
                     if line["materialCode"] == used_code]
            used_base = sum((line_base_quantity(line) for line in lines), Decimal(0))
            base = per_used_base * used_base if per_used_base is not None else None
            row_issue, cost = issue, None
            if base is not None:
                price = self.calculator.base_price(self.root, recipe["branch_key"])
                if price.missing:
                    row_issue = price.missing
                else:
                    cost = quantize(base * price.per_base)
            self.rows.append({
                "recipe_id": recipe["id"], "recipe_code": recipe["recipe_code"],
                "recipe_name": version["recipe_name"], "recipe_type": recipe["recipe_type"],
                "branch_key": recipe["branch_key"], "version_no": version["version_no"],
                "effective_from": version["effective_from"].isoformat() if version["effective_from"] else None,
                "output_quantity": plain(to_decimal(version["output_quantity"])),
                "output_unit_code": version["output_unit_code"],
                "output_material_code": recipe["output_material_code"],
                "via": [{k: step[k] for k in ("recipe_id", "recipe_code", "recipe_name", "material_code")}
                        for step in via],
                "used_material_code": used_code,
                "used_material_name": lines[0].get("materialName") if lines else None,
                "lines": [{"quantity": plain(to_decimal(line["quantity"])), "unit_code": line["unitCode"],
                           "yield_factor": plain(line.get("yieldFactor"))}
                          for line in lines],
                "base_quantity": plain(quantize(base)) if base is not None else None,
                "base_unit": base_unit, "cost": plain(cost) if cost is not None else None, "issue": row_issue,
            })
            output_code = recipe["output_material_code"]
            if not output_code:
                continue
            output = self.calculator.ingredient(output_code)
            unit = find_unit(output, version["output_unit_code"]) if output else None
            batch_base = to_decimal(version["output_quantity"]) * unit[2] if unit else Decimal(0)
            next_per = base / batch_base if base is not None and batch_base > 0 else None
            self._expand(output_code, next_per, issue if next_per is not None or base is None else UNIT_UNKNOWN,
                         (*via, {"recipe_id": recipe["id"], "recipe_code": recipe["recipe_code"],
                                 "recipe_name": version["recipe_name"], "material_code": output_code}),
                         base_unit)
