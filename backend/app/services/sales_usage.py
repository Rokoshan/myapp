"""Theoretical material usage from sales (for stock movement against receipts).

usage of a material = quantity sold x formula line base quantity / recipe output quantity, where the formula
line base quantity = quantity x factorToBase / yieldFactor (the amount bought, as in recipe costing).

- A sold product uses the active BRANCH recipe whose recipe_code equals the product_code, with the version
  effective on the bill date.
- Set rows (codes in set_menus) are skipped: the dishes served are the set component lines (names ending
  with **), which are counted as products of their own.
- A line whose material is produced by a BRANCH recipe (made in the branch; the branch's own recipe first,
  then the standard one) is expanded into that recipe's materials, down to what the branch receives.
  Central kitchen outputs are received by branches, so they are not expanded.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from app.services.recipe_costing import MAX_DEPTH, find_unit, line_base_quantity, to_decimal

NO_UNIT = "แตกสูตรย่อยไม่ได้: ไม่พบหน่วยผลผลิตในวัตถุดิบ"
CYCLE = "แตกสูตรย่อยไม่ได้: สูตรอ้างอิงวน"


@dataclass(frozen=True)
class Version:
    recipe_code: str
    branch_key: str | None
    output_material_code: str | None
    version_no: int
    effective_from: date
    output_quantity: Decimal
    output_unit_code: str
    formula: dict


def _pick(versions: list[Version], day: date) -> Version | None:
    """Latest version effective on `day` (versions sorted by effective_from)."""
    found = None
    for version in versions:
        if version.effective_from > day:
            break
        found = version
    return found


class RecipeBook:
    def __init__(self, rows: list[dict]):
        """rows: published versions of active BRANCH recipes (recipe_code, branch_key, output_material_code,
        version_no, effective_from, output_quantity, output_unit_code, formula_json)."""
        self.menus: dict[str, list[Version]] = defaultdict(list)
        self.producers: dict[tuple[str, str], list[Version]] = defaultdict(list)
        for row in rows:
            version = Version(row["recipe_code"].strip(), row["branch_key"], row["output_material_code"],
                              row["version_no"], row["effective_from"], to_decimal(row["output_quantity"]),
                              row["output_unit_code"], row["formula_json"] or {})
            self.menus[version.recipe_code].append(version)
            if version.output_material_code:
                self.producers[(version.output_material_code, version.branch_key or "")].append(version)
        for versions in (*self.menus.values(), *self.producers.values()):
            versions.sort(key=lambda v: v.effective_from)

    def menu(self, product_code: str, day: date) -> Version | None:
        return _pick(self.menus.get(product_code, []), day)

    def producer(self, material_code: str, branch_key: str, day: date) -> Version | None:
        return (_pick(self.producers.get((material_code, branch_key), []), day)
                or _pick(self.producers.get((material_code, ""), []), day))

    def material_codes(self) -> set[str]:
        return {line["materialCode"] for versions in self.menus.values() for version in versions
                for line in version.formula.get("ingredients") or []}


def _explode(book, ingredients, branch, day, version, multiplier, add, stack):
    for line in version.formula.get("ingredients") or []:
        code = line["materialCode"]
        quantity = line_base_quantity(line) * multiplier
        issue = None
        sub = book.producer(code, branch, day)
        if sub is not None:
            ingredient = ingredients.get(code)
            unit = find_unit(ingredient, sub.output_unit_code) if ingredient else None
            if sub.recipe_code in stack or len(stack) >= MAX_DEPTH:
                issue = CYCLE
            elif unit and unit[2] > 0 and sub.output_quantity > 0 and ingredient.get("baseUnit") == line["baseUnit"]:
                _explode(book, ingredients, branch, day, sub, quantity / unit[2] / sub.output_quantity, add,
                         (*stack, sub.recipe_code))
                continue
            else:
                issue = NO_UNIT
        add(code, line.get("materialName"), line["baseUnit"], quantity, issue)


def compute(sales: list[dict], book: RecipeBook, set_codes: set[str], ingredients: dict) -> tuple[list, list]:
    """sales: branch_key, bill_date, product_code, product_name, quantity (one row per branch/day/product).
    ingredients: ingredient master documents by code (needed for branch-made sub-recipe outputs).

    Returns (materials, products):
    materials: branch_key, material_code, material_name, base_unit, quantity, issues
    products: branch_key, product_code, product_name, sold_quantity, quantity_with_recipe, status, versions
              (status RECIPE / PARTIAL (no version on some days) / NO_RECIPE / SET)
    """
    materials: dict = {}
    products: dict = {}
    for row in sales:
        branch, code, day = str(row["branch_key"]), (row["product_code"] or "").strip(), row["bill_date"]
        sold = to_decimal(row["quantity"] or 0)
        product = products.setdefault((branch, code), {
            "branch_key": branch, "product_code": code, "product_name": row["product_name"],
            "sold_quantity": Decimal(0), "quantity_with_recipe": Decimal(0), "versions": set()})
        product["sold_quantity"] += sold
        if code in set_codes:
            continue
        version = book.menu(code, day)
        if version is None or version.output_quantity <= 0:
            continue
        product["quantity_with_recipe"] += sold
        product["versions"].add(f"V{version.version_no}")

        def add(material_code, name, base_unit, quantity, issue, branch=branch):
            item = materials.setdefault((branch, material_code, base_unit), {
                "branch_key": branch, "material_code": material_code, "material_name": name,
                "base_unit": base_unit, "quantity": Decimal(0), "issues": set()})
            item["quantity"] += quantity
            if issue:
                item["issues"].add(issue)

        _explode(book, ingredients, branch, day, version, sold / version.output_quantity, add, (version.recipe_code,))

    for product in products.values():
        product["status"] = ("SET" if product["product_code"] in set_codes
                             else "NO_RECIPE" if not product["quantity_with_recipe"]
                             else "PARTIAL" if product["quantity_with_recipe"] < product["sold_quantity"]
                             else "RECIPE")
        product["versions"] = ", ".join(sorted(product["versions"], key=lambda v: int(v[1:])))
    for item in materials.values():
        item["issues"] = ", ".join(sorted(item["issues"])) or None
    order = lambda key: (int(key[0]) if key[0].isdigit() else 0, key)  # noqa: E731
    return ([materials[key] for key in sorted(materials, key=order)],
            [products[key] for key in sorted(products, key=order)])
