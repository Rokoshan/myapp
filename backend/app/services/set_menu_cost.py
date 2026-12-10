"""Set menu costing.

Standard cost: always-included lines quantity x recipe unit cost, plus for each choice_group the average
cost of its options. Actual cost: the components POS recorded after each set row in the month's bills
(rows whose name ends with **), costed with recipe unit costs, divided by the number of sets sold.
"""

from decimal import Decimal

from app.repositories.set_menu_repository import is_component_name
from app.services.recipe_costing import quantize, to_decimal


def component_display_name(name: str | None) -> str | None:
    return name.rstrip().rstrip("*").rstrip() if name else name


def link_components(rows: list[dict]) -> dict[str, dict]:
    """Attach each component row to the closest non-component row before it on the same bill.

    Returns set_code -> {set_name, set_quantity, amount (priced components), components: {code: {...}}}.
    """
    result: dict[str, dict] = {}
    bill = parent = None
    counted: set = set()
    for row in rows:
        if row["bill_id"] != bill:
            bill, parent = row["bill_id"], None
        if not is_component_name(row["product_name"]):
            parent = row
            continue
        if parent is None:
            continue
        entry = result.setdefault(parent["product_code"], {
            "set_name": parent["product_name"], "set_quantity": Decimal(0), "amount": Decimal(0), "components": {}})
        key = (parent["bill_id"], parent["product_no"])
        if key not in counted:
            counted.add(key)
            entry["set_quantity"] += to_decimal(parent["quantity"])
        component = entry["components"].setdefault(row["product_code"], {
            "product_code": row["product_code"], "product_name": component_display_name(row["product_name"]),
            "quantity": Decimal(0), "amount": Decimal(0)})
        component["quantity"] += to_decimal(row["quantity"])
        component["amount"] += to_decimal(row["total_price"] or 0)
        entry["amount"] += to_decimal(row["total_price"] or 0)
    return result


def recipe_cost_map(recipes: list[dict], shop: str | None = None) -> dict[str, Decimal]:
    """recipe_code -> unit cost, preferring the selected branch's recipe, then the standard recipe."""
    best: dict[str, tuple[int, Decimal]] = {}
    for row in recipes:
        if row.get("unit_cost") is None:
            continue
        rank = 0 if shop and row.get("branch_key") == shop else 1 if row.get("branch_key") is None else 2
        code = row["recipe_code"]
        if code not in best or rank < best[code][0]:
            best[code] = (rank, to_decimal(row["unit_cost"]))
    return {code: cost for code, (_, cost) in best.items()}


def standard_cost(lines: list[dict], costs: dict[str, Decimal]) -> dict:
    """Standard cost of one set; None when any line has no recipe cost (listed in missing_components)."""
    missing = sorted({line["product_code"] for line in lines if line["product_code"] not in costs})
    fixed = Decimal(0)
    groups: dict[str, list[Decimal]] = {}
    for line in lines:
        cost = costs.get(line["product_code"])
        if cost is None:
            continue
        line_cost = cost * to_decimal(line["quantity"])
        if line.get("choice_group"):
            groups.setdefault(line["choice_group"], []).append(line_cost)
        else:
            fixed += line_cost
    total = fixed + sum((sum(options) / len(options) for options in groups.values()), Decimal(0))
    return {"standard_cost": None if missing or not lines else quantize(total), "missing_components": missing}


def actual_cost(linked: dict | None, costs: dict[str, Decimal]) -> dict:
    """Average cost per set from the components recorded on bills; None if any used component has no cost."""
    if not linked or not linked["set_quantity"]:
        return {"actual_cost": None, "actual_missing_components": [], "component_amount": Decimal(0),
                "actual_set_quantity": Decimal(0)}
    missing = sorted(code for code in linked["components"] if code not in costs)
    total = sum((costs[code] * c["quantity"] for code, c in linked["components"].items() if code in costs),
                Decimal(0))
    return {"actual_cost": None if missing else quantize(total / linked["set_quantity"]),
            "actual_missing_components": missing, "component_amount": linked["amount"],
            "actual_set_quantity": linked["set_quantity"]}
