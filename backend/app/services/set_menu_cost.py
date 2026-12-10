"""Set menu costing.

Standard cost: always-included lines quantity x recipe unit cost, plus for each choice_group the average
cost of its options. Options that customers pay extra for on bills (upcharges, e.g. +250 river prawn) are
left out of the average when the group also has free options and are reported in upcharge_options; when
every option of a group is priced (e.g. combo drinks) the average price is part of the set's selling price.
Actual cost: the components POS recorded after each set row in the month's bills (rows whose name ends
with **), costed with recipe unit costs, divided by the number of sets sold.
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
            "quantity": Decimal(0), "priced_quantity": Decimal(0), "amount": Decimal(0)})
        price = to_decimal(row["total_price"] or 0)
        component["quantity"] += to_decimal(row["quantity"])
        component["amount"] += price
        if price:
            component["priced_quantity"] += to_decimal(row["quantity"])
        entry["amount"] += price
    return result


def component_prices(linked: dict | None) -> dict[str, Decimal]:
    """component code -> extra price per unit, for components charged in at least half of their bill rows."""
    if not linked:
        return {}
    return {code: quantize(c["amount"] / c["priced_quantity"]) for code, c in linked["components"].items()
            if c["priced_quantity"] and c["priced_quantity"] * 2 >= c["quantity"]}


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


def standard_cost(lines: list[dict], costs: dict[str, Decimal], prices: dict[str, Decimal] | None = None) -> dict:
    """Standard cost of one set; None when any costed line has no recipe cost (listed in missing_components).

    prices (component_prices) mark upcharge options; standard_extra_price is the price customers always pay
    on top of the set price (priced fixed lines and groups whose options are all priced).
    """
    prices = prices or {}
    fixed: list[dict] = []
    groups: dict[str, list[dict]] = {}
    for line in lines:
        if line.get("choice_group"):
            groups.setdefault(line["choice_group"], []).append(line)
        else:
            fixed.append(line)
    costed, upcharges = list(fixed), []
    extra = sum((prices.get(line["product_code"], Decimal(0)) * to_decimal(line["quantity"]) for line in fixed),
                Decimal(0))
    group_lines: list[list[dict]] = []
    for group, options in groups.items():
        free = [line for line in options if line["product_code"] not in prices]
        if free and len(free) < len(options):
            upcharges += [{**line, "choice_group": group} for line in options if line["product_code"] in prices]
            options = free
        elif not free:
            extra += sum((prices[line["product_code"]] * to_decimal(line["quantity"]) for line in options),
                         Decimal(0)) / len(options)
        group_lines.append(options)
        costed += options
    missing = sorted({line["product_code"] for line in costed if line["product_code"] not in costs})

    def line_cost(line: dict) -> Decimal:
        return costs[line["product_code"]] * to_decimal(line["quantity"])

    total = None
    if lines and not missing:
        total = quantize(sum((line_cost(line) for line in fixed), Decimal(0)) + sum(
            (sum((line_cost(line) for line in options), Decimal(0)) / len(options) for options in group_lines),
            Decimal(0)))
    upcharge_options = []
    for line in upcharges:
        code, price = line["product_code"], prices[line["product_code"]] * to_decimal(line["quantity"])
        cost = quantize(line_cost(line)) if code in costs else None
        upcharge_options.append({
            "product_code": code, "choice_group": line["choice_group"], "quantity": to_decimal(line["quantity"]),
            "extra_price": price, "unit_cost": cost,
            "food_cost_percent": None if cost is None or not price else quantize(cost / price * 100)})
    return {"standard_cost": total, "missing_components": missing, "standard_extra_price": quantize(extra),
            "upcharge_options": upcharge_options}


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
