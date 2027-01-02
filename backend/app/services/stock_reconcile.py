"""Monthly stock reconciliation of a branch, per material and in the ingredient base unit.

expected_closing = opening + receive_direct + receive_transfer + receive_purchase
                   - transfer_out - waste - sales_usage - stockonly_usage
difference = actual_closing - expected_closing

opening is the carry-forward (ใบยกยอดสินค้า) dated the 1st of the month and actual_closing the one dated the 1st
of the next month. Materials are the union of the branch ending_template of the previous month (which filters
the opening carry-forward) and of the month (which filters the closing one), so both sides list the same
materials; a material missing on one side counts as 0. Without a closing carry-forward actual_closing is 0 and
every status is UNRESOLVED (ไม่สามารถสรุปได้), as is any material whose quantities do not all convert.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal

from app.services.recipe_costing import find_unit

START_YEAR_MONTH = (2026, 12)
TOLERANCE_PERCENT = Decimal(5)
PERCENT_MIN_BASE = Decimal("0.0000005")

CARRY_FORWARD = "ใบยกยอดสินค้า"
RECEIPTS = {"ใบรับสินค้าตรง": "receive_direct", "ใบรับสินค้าจากโอนถ่าย": "receive_transfer",
            "ใบรับสินค้าจากสั่งซื้อ": "receive_purchase"}
TRANSFER_OUT = "เอกสารโอนย้ายสินค้า"
INFLOWS = ("opening", "receive_direct", "receive_transfer", "receive_purchase")
OUTFLOWS = ("transfer_out", "waste", "sales_usage", "stockonly_usage")
COMPONENTS = (*INFLOWS, *OUTFLOWS)
QUANTITIES = (*COMPONENTS, "expected_closing", "actual_closing", "difference")
LABELS = {"opening": "ยกยอดต้นเดือน", "receive_direct": "รับสินค้าตรง", "receive_transfer": "รับจากโอนถ่าย",
          "receive_purchase": "รับจากสั่งซื้อ", "transfer_out": "โอนออก", "waste": "Waste",
          "sales_usage": "ยอดใช้จากการขาย", "stockonly_usage": "ยอดใช้ stockonly",
          "actual_closing": "ยกยอดเดือนถัดไป"}
STATUS_TEXT = {"MATCH": "ตรง", "OVER": "เกิน", "SHORT": "ขาด", "UNRESOLVED": "ไม่สามารถสรุปได้"}


@dataclass
class Material:
    code: str
    name: str | None = None
    quantities: dict = field(default_factory=lambda: defaultdict(Decimal))
    issues: list = field(default_factory=list)

    def issue(self, text: str) -> None:
        if text not in self.issues:
            self.issues.append(text)


class Reconciliation:
    """Collects movements of one branch and month; add quantities in the unit they were recorded in."""

    def __init__(self, ingredients: dict[str, dict]):
        self.ingredients = ingredients
        self.materials: dict[str, Material] = {}

    def material(self, code: str, name: str | None = None) -> Material:
        item = self.materials.setdefault(code, Material(code))
        item.name = item.name or name
        return item

    def base_unit(self, code: str) -> str | None:
        return ((self.ingredients.get(code) or {}).get("baseUnit") or "").strip() or None

    def add(self, component: str, code: str, name: str | None, unit: str | None, quantity: Decimal) -> None:
        """Add a quantity in a unit name or code of the ingredient master (documents and waste)."""
        item = self.material(code, name)
        ingredient = self.ingredients.get(code)
        found = find_unit(ingredient, unit or "") if ingredient else None
        if found is None:
            item.issue(f"{LABELS[component]}: แปลงหน่วย {unit or '-'} เป็นหน่วยฐานไม่ได้"
                       if ingredient else "ไม่พบวัตถุดิบใน Ingredient")
            return
        item.quantities[component] += Decimal(quantity) * found[2]

    def add_base(self, component: str, code: str, name: str | None, base_unit: str | None, quantity: Decimal,
                 issues: str | None = None) -> None:
        """Add a recipe usage already in the recipe line's base unit (app.services.sales_usage.compute)."""
        item = self.material(code, name)
        if issues:
            item.issue(f"{LABELS[component]}: {issues}")
        master = self.base_unit(code)
        if master is None:
            item.issue("ไม่พบวัตถุดิบใน Ingredient")
        elif (base_unit or "").strip() != master:
            item.issue(f"{LABELS[component]}: หน่วยฐานในสูตร {base_unit or '-'} ไม่ตรงกับ {master}")
        else:
            item.quantities[component] += Decimal(quantity)

    def rows(self, scope: dict[str, str | None], has_closing: bool,
             tolerance: Decimal = TOLERANCE_PERCENT) -> tuple[list[dict], list[dict]]:
        """(rows of the template materials in `scope` {code: name}, materials moved outside the templates)."""
        rows = []
        for code in sorted(scope):
            item = self.materials.get(code) or Material(code)
            q = {key: item.quantities.get(key, Decimal(0)) for key in (*COMPONENTS, "actual_closing")}
            expected = sum((q[key] for key in INFLOWS), Decimal(0)) - sum((q[key] for key in OUTFLOWS), Decimal(0))
            actual = q["actual_closing"] if has_closing else Decimal(0)
            difference = actual - expected
            status = "UNRESOLVED" if not has_closing or item.issues else _status(expected, actual, tolerance)
            # Recipe usage can leave residues like 1E-20; a percentage of them overflows the 6-decimal rounding.
            percent = difference * 100 / abs(expected) if abs(expected) >= PERCENT_MIN_BASE else None
            rows.append({"material_code": code, "material_name": scope[code] or item.name,
                         "base_unit": self.base_unit(code), **q, "expected_closing": expected,
                         "actual_closing": actual, "difference": difference,
                         "difference_percent": percent,
                         "status": status, "status_text": STATUS_TEXT[status], "issues": item.issues})
        outside = [{"material_code": item.code, "material_name": item.name, "base_unit": self.base_unit(item.code),
                    **{key: value for key, value in item.quantities.items() if value}, "issues": item.issues}
                   for code, item in sorted(self.materials.items())
                   if code not in scope and (any(item.quantities.values()) or item.issues)]
        return rows, outside


def _status(expected: Decimal, actual: Decimal, tolerance: Decimal) -> str:
    """MATCH when |difference| <= tolerance% of the larger of |expected| and |actual|."""
    difference = actual - expected
    if abs(difference) * 100 <= tolerance * max(abs(expected), abs(actual)):
        return "MATCH"
    return "OVER" if difference > 0 else "SHORT"


def display_factor(ingredient: dict | None, unit: str | None) -> Decimal | None:
    """Base units per display unit, or None when the unit is not one of the ingredient's units."""
    found = find_unit(ingredient, unit) if ingredient and unit else None
    return found[2] if found and found[2] else None
