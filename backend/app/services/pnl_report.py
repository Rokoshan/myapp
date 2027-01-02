"""Branch P&L in the shape of the HaveAZeed dashboard (DATA[year][branch].months[Mon][key]).

Sources (see db/mysql/migrate_pnl_sources.sql and app/jobs/pnl_import_job.py):
- revenue: POS bills (sales_bill) excluding VAT; BV = beverage, DS = dessert, everything else = food;
  service charge = rev_service; salary deductions (salary_type 'other') = rev_other.
- COGS: carry-forward (ใบยกยอดสินค้า) on the 1st of the month (opening) and of the next month (closing) plus
  branch receipts of the month; supplies materials (WHGU/WHMS/WHPK/WHUT) go to exp_supplies instead.
- expenses: pnl_lines mapped by classify(). Rent, utilities and gas come from the rental file only; tax,
  provident fund, capex, deposits and loan principal are not P&L items. Bonus is booked in February of its
  year. Intercompany central expenses
  (ค่าใช้จ่ายส่วนกลาง) are left out because the CK allocation below already covers them.
  ค่าใช้จ่ายครัวกลาง of the central kitchen goes to hq_transport (renovation items, "ปรับปรุง", to hq_kitchen);
  booked at a branch it is left out (already costed through stock issues).
- petty cash: petty_cash_lines food/drink/dessert go to COGS (cogs_petty_*), อื่น and discounts to exp_other;
  at the central kitchen food/drink/dessert go to hq_transport (allocated like ค่าใช้จ่ายครัวกลาง);
  its ค่ารถ is left out because transport comes from expenses (ค่ารถ(อาหาร), ค่ารถ(ค่าแรง)). A branch-month
  with petty_cash data leaves out branch_expense เงินสดย่อย(เบ็ดเตล็ด); without it that amount is still used.
- HQ: every line of the central kitchen (branchkey 1) goes to an hq_* account and is allocated to branches by
  their POS revenue share of the month.
- COGS deductions (build_report deductions): stock_only items valued at recipe cost are moved out of COGS
  (cogs_tae_*) into exp_training (Training/Meeting/Testing/named staff), and "Finish Waste" items plus
  confirmed Waste documents (Records) are moved out of COGS (cogs_waste_*) into exp_waste. In months that have
  stock_only data, the branch_expense Entertain cash amount is left out (replaced by the stock_only cost).
- food_cost_recipe: recipe food cost % (menu prices without VAT) x food revenue, for comparing with COGS;
  food_cost_recipe_base is the food revenue of the months that have a recipe food cost %.
- equipment: restaurant equipment entered on the Records page (source "equipment"), before VAT.
Every branch always has all 12 months and every key (0 when there is no data); "available" lists the sources
that had data in each month.
"""

from calendar import monthrange
from collections import defaultdict
from decimal import Decimal

HQ_BRANCH = "1"
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
BONUS_MONTH = 2
CATEGORIES = ("food", "drink", "dessert")
COGS_KINDS = ("open", "pur", "petty", "close", "tae", "waste")
DEDUCTION_ACCOUNTS = {"tae": "exp_training", "waste": "exp_waste"}
# Display order of branches (shopinfo branchkey); branches not listed follow in branchkey order.
BRANCH_ORDER = ("7", "6", "3", "5", "10", "11", "12", "13", "14")
DISPLAY_NAMES = {"5": "All Seasons", "10": "Terminal Rama 3", "11": "Silom Complex"}
STOCK_ONLY_WASTE = "Finish Waste"
ENTERTAIN_GROUP = "Entertain"
ENTERTAIN_REPLACED = "ใช้ต้นทุน Training/Audit/Entertain จาก Stock Only (ราคาทุนตามสูตร) แทน"
EQUIPMENT_GROUP = "อุปกรณ์ห้องอาหาร"

REVENUE_KEYS = ("rev_food", "rev_drink", "rev_dessert", "rev_service", "rev_other")
EXPENSE_KEYS = (
    "exp_salary", "exp_staff_food", "exp_training", "exp_rent", "exp_dishwasher", "exp_repair", "exp_utility",
    "exp_internet", "exp_delivery", "exp_cc_fee", "exp_supplies", "exp_gas", "exp_waste", "exp_pest",
    "exp_marketing", "exp_equipment", "exp_other_fees", "exp_transport_food", "exp_transport_staff", "exp_other",
    "exp_admin_misc", "exp_depr",
)
HQ_KEYS = ("hq_salary", "hq_transport", "hq_rent", "hq_utility", "hq_kitchen", "hq_admin", "hq_depr")

EXPENSE_GROUPS = {
    "Delivery": "exp_delivery", "Internet": "exp_internet", "บัตรเครดิต": "exp_cc_fee",
    "ค่าโฆษณา": "exp_marketing", "ค่าการตลาด": "exp_marketing", "ค่าบริการกำจัดแมลง": "exp_pest",
    "ค่าธรรมเนียม": "exp_other_fees", "อุปกรณ์ห้องอาหาร": "exp_equipment",
    "ค่ารถ(อาหาร)": "exp_transport_food", "ค่ารถ(ค่าแรง)": "exp_transport_staff", "ค่าขนส่ง": "exp_transport_food",
    "ค่าใช้จ่ายเบ็ดเตล็ด": "exp_other", "ค่าบริการ": "exp_other", "ไม่ระบุหมวด": "exp_other",
    "ค่าใช้จ่ายครัวกลาง": "hq_transport", "ค่าใช้จ่ายบริหาร": "exp_admin_misc", "ดอกเบี้ยเงินกู้": "interest",
    "วัตถุดิบเครื่องดื่ม": "cogs_pur_drink",
}
RENTAL_GROUPS = {
    "ค่าเช่า": "exp_rent", "ค่าเช่าเครื่องล้างจาน": "exp_dishwasher", "ค่าซ่อมแซมบำรุง": "exp_repair",
    "ค่าน้ำ": "exp_utility", "ค่าไฟ": "exp_utility", "ค่าแก๊ส": "exp_gas",
    "Grab": "exp_delivery", "Wongnai": "exp_delivery", "Robinhood": "exp_delivery", "การตลาด": "exp_marketing",
    "ภาษ๊ที่ดินและสิ่งปลูกสร้าง": "exp_other_fees", "ภาษีที่ดินและสิ่งปลูกสร้าง": "exp_other_fees",
    "อากรสแตมป์": "exp_other_fees",
}
BRANCH_EXPENSE_GROUPS = {
    "ค่าอาหารพนักงาน": "exp_staff_food", "Entertain": "exp_training", "เงินสดย่อย(เบ็ดเตล็ด)": "exp_admin_misc",
}
# petty_cash_lines expense_type (OneDriveExcelClient._clean_petty_cash); ส่วนลด = discount without a category.
PETTY_CASH_GROUPS = {
    "อาหาร": "cogs_petty_food", "เครื่องดื่ม": "cogs_petty_drink", "ขนมหวาน": "cogs_petty_dessert",
    "อื่น": "exp_other", "ส่วนลด": "exp_other",
}
PETTY_CASH_GROUP = "เงินสดย่อย(เบ็ดเตล็ด)"
PETTY_CASH_REPLACED = "ใช้เงินสดย่อยจากไฟล์ petty_cash แทน"
EXCLUDED_PETTY_CASH_GROUPS = {"ค่ารถ": "ใช้ค่ารถจาก expenses (ค่ารถ(อาหาร), ค่ารถ(ค่าแรง))"}
NO_PETTY_CASH = "ยังไม่มีเงินสดย่อยจากไฟล์ petty_cash ใช้เงินสดย่อย(เบ็ดเตล็ด) จาก branch_expense แทน"
SALARY_TYPES = {"salary": "exp_salary", "service": "exp_salary", "bonus": "exp_salary", "other": "rev_other"}

EXCLUDED_EXPENSE_GROUPS = {
    "VAT": "ภาษีมูลค่าเพิ่ม ไม่ใช่ค่าใช้จ่าย",
    "กองทุนสำรอง": "กองทุนสำรอง เป็นรายการงบดุล",
    "งานระบบ": "งานระบบ เป็นสินทรัพย์ (Capex)",
    "น้ำ ไฟฟ้า": "ใช้ค่าน้ำ ค่าไฟ จากไฟล์ค่าเช่า",
    "แก๊ส": "ใช้ค่าแก๊ส จากไฟล์ค่าเช่า",
}
EXCLUDED_RENTAL_GROUPS = {"เงินมัดจำ": "เงินมัดจำ เป็นรายการงบดุล"}
CK_EXPENSE_GROUP = "ค่าใช้จ่ายครัวกลาง"
CK_EXPENSE_AT_BRANCH = "ค่าใช้จ่ายครัวกลางที่บันทึกในสาขา คิดแล้วในการเบิกสินค้า"
# (cost_group, keyword in item, account): checked before the group mapping.
EXPENSE_ITEM_ACCOUNTS = ((CK_EXPENSE_GROUP, "ปรับปรุง", "hq_kitchen"),)
# (cost_group, keyword in item, reason): checked before the group mapping.
EXCLUDED_EXPENSE_ITEMS = (
    ("ดอกเบี้ยเงินกู้", "ชำระเงินกู้", "เงินต้นเงินกู้ เป็นรายการงบดุล"),
    ("ค่าบริการ", "ค่าเช่า", "ใช้ค่าเช่า/ค่าบริการพื้นที่ จากไฟล์ค่าเช่า"),
    ("ค่าใช้จ่ายบริหาร", "ค่าใช้จ่ายส่วนกลาง",
     "ค่าใช้จ่ายส่วนกลางระหว่างบริษัท ซ้ำกับการปันส่วนค่าใช้จ่ายส่วนกลาง (CK)"),
)
# (cost_group, keyword in item, note): still counted in the P&L with the normal mapping, but listed under
# pending_review until the owner decides how to treat it.
PENDING_EXPENSE_ITEMS: tuple[tuple[str, str, str], ...] = ()

# Account of a central kitchen line after classify(); accounts not listed go to hq_admin.
HQ_ACCOUNTS = {
    "exp_salary": "hq_salary", "exp_staff_food": "hq_salary",
    "exp_transport_food": "hq_transport", "exp_transport_staff": "hq_transport", "exp_delivery": "hq_transport",
    "exp_rent": "hq_rent", "exp_dishwasher": "hq_rent", "exp_utility": "hq_utility", "exp_gas": "hq_utility",
    "exp_repair": "hq_kitchen", "hq_kitchen": "hq_kitchen", "hq_transport": "hq_transport", "interest": "interest",
    "rev_other": "rev_other",
    # Central kitchen petty cash for food/drink/dessert: the CK has no COGS, so it is allocated with the other
    # central kitchen expenses (ค่าใช้จ่ายครัวกลาง) under hq_transport.
    "cogs_petty_food": "hq_transport", "cogs_petty_drink": "hq_transport", "cogs_petty_dessert": "hq_transport",
}
EQUIPMENT_GROUPS = {EQUIPMENT_GROUP: "exp_equipment"}
SOURCE_GROUPS = {"expenses": EXPENSE_GROUPS, "rental": RENTAL_GROUPS, "branch_expense": BRANCH_EXPENSE_GROUPS,
                 "equipment": EQUIPMENT_GROUPS, "petty_cash": PETTY_CASH_GROUPS}
FALLBACK = {"expenses": "exp_other", "rental": "exp_other", "branch_expense": "exp_admin_misc",
            "equipment": "exp_equipment", "petty_cash": "exp_other"}


def classify(source: str, branchkey: str, line_type: str, cost_group: str | None, item: str | None,
             stock_only: bool = False, petty_cash: bool = False):
    """(account, None, mapped) for a P&L line or (None, reason, True) for a line left out of the P&L.
    mapped is False when an unknown cost_group fell back to a catch-all account.
    stock_only: the line's month has stock_only data, which replaces the branch_expense Entertain amount.
    petty_cash: the line's branch and month have petty_cash data, which replaces the branch_expense
    เงินสดย่อย(เบ็ดเตล็ด) amount."""
    group = (cost_group or "").strip()
    text = item or ""
    if source == "petty_cash" and group in EXCLUDED_PETTY_CASH_GROUPS:
        return None, EXCLUDED_PETTY_CASH_GROUPS[group], True
    if source == "branch_expense" and group == PETTY_CASH_GROUP and petty_cash:
        return None, PETTY_CASH_REPLACED, True
    if source == "branch_expense" and group == ENTERTAIN_GROUP and stock_only:
        return None, ENTERTAIN_REPLACED, True
    if source == "salary":
        account = SALARY_TYPES.get(line_type)
        mapped = account is not None
        account = account or "exp_salary"
    elif source == "expenses" and group in EXCLUDED_EXPENSE_GROUPS:
        return None, EXCLUDED_EXPENSE_GROUPS[group], True
    elif source == "rental" and group in EXCLUDED_RENTAL_GROUPS:
        return None, EXCLUDED_RENTAL_GROUPS[group], True
    else:
        if source == "expenses":
            if group == CK_EXPENSE_GROUP and branchkey != HQ_BRANCH:
                return None, CK_EXPENSE_AT_BRANCH, True
            for excluded_group, keyword, reason in EXCLUDED_EXPENSE_ITEMS:
                if group == excluded_group and keyword in text:
                    return None, reason, True
        groups = SOURCE_GROUPS.get(source, {})
        mapped = group in groups
        account = groups.get(group) or FALLBACK.get(source, "exp_other")
        if source == "expenses":
            account = next((item_account for item_group, keyword, item_account in EXPENSE_ITEM_ACCOUNTS
                            if group == item_group and keyword in text), account)
    if branchkey == HQ_BRANCH:
        account = HQ_ACCOUNTS.get(account, "hq_admin")
    elif account in ("hq_kitchen", "hq_transport"):
        account = "exp_other"
    return account, None, mapped


def pending_review(source: str, cost_group: str | None, item: str | None) -> str | None:
    """Note for a counted line whose treatment the owner has not confirmed yet, else None."""
    if source != "expenses":
        return None
    group, text = (cost_group or "").strip(), item or ""
    for pending_group, keyword, note in PENDING_EXPENSE_ITEMS:
        if group == pending_group and keyword in text:
            return note
    return None


def stock_category(material_code: str) -> str:
    code = (material_code or "").upper()
    if code.startswith("BV"):
        return "drink"
    if code.startswith("DS"):
        return "dessert"
    if code[:4] in ("WHGU", "WHMS", "WHPK", "WHUT"):
        return "supplies"
    return "food"


def stock_only_kind(payment_type: str | None) -> str:
    """'waste' for Finish Waste, otherwise 'tae' (Training/Meeting/Testing and staff names)."""
    return "waste" if (payment_type or "").strip().casefold() == STOCK_ONLY_WASTE.casefold() else "tae"


def branch_sort_key(branchkey: str) -> tuple:
    key = str(branchkey)
    if key in BRANCH_ORDER:
        return 0, BRANCH_ORDER.index(key), ""
    return 1, int(key) if key.isdigit() else 0, key


def _empty_month() -> dict:
    keys = ("revenue", "cogs", "gross_profit", "direct_expense", "profit_before", "interest", "net_profit",
            "ebitda", "depreciation", "cogs_before_hq", "food_cost_recipe", "food_cost_recipe_base",
            *REVENUE_KEYS, *EXPENSE_KEYS, *HQ_KEYS,
            *(f"cogs_{c}" for c in CATEGORIES),
            *(f"cogs_{kind}_{c}" for kind in COGS_KINDS for c in (*CATEGORIES, "total")))
    return {key: Decimal(0) for key in keys}


def _line_month(line: dict) -> int | None:
    month = line.get("month")
    if month is None and line["source"] == "salary" and line["line_type"] == "bonus":
        return BONUS_MONTH
    return month


def build_report(year: int, branches: list[dict], lines: list[dict], sales: list[dict], stock: list[dict],
                 stock_dates: set[int] | None = None, sales_last_day: dict[int, int] | None = None,
                 deductions: list[dict] | None = None, recipe: list[dict] | None = None,
                 stock_only_months: set[int] | None = None, notes: dict[str, list[str]] | None = None) -> dict:
    """branches: selling branches {branchkey, key, name_en, name_th}.
    lines: {source, month (1-12 or None), branchkey, line_type, cost_group, item, amount}.
    sales: {branchkey, month, category (food/drink/dessert/service), amount} excluding VAT.
    stock: {branchkey, month, kind (open/pur/close), category (food/drink/dessert/supplies), amount};
    open/close are stock values (positive), month is the P&L month they belong to.
    stock_dates: months (1-13, 13 = 1 Jan next year) with a carry-forward or usable mockup value; a month
    with a value for its closing stock gets "stock_close" in available.
    sales_last_day: last bill day of each month with POS sales.
    deductions: {branchkey, month, kind (tae/waste), category (food/drink/dessert/supplies), amount} costs
    (positive) moved out of COGS (supplies: out of exp_supplies) into exp_training / exp_waste.
    recipe: {branchkey, month, percent} recipe food cost % of the branch's menus sold in the month.
    stock_only_months: months with stock_only data (branch_expense Entertain is left out in those months).
    notes: extra warnings {text: items}."""
    by_key = dict(sorted(((b["branchkey"], b) for b in branches), key=lambda kv: branch_sort_key(kv[0])))
    stock_only_months = stock_only_months or set()
    data = defaultdict(lambda: defaultdict(_empty_month))
    hq = defaultdict(lambda: defaultdict(Decimal))
    excluded = defaultdict(Decimal)
    unmapped = defaultdict(Decimal)
    pending = defaultdict(Decimal)
    issues = defaultdict(list)
    unknown_branches = set()
    active = defaultdict(set)
    no_petty_cash = defaultdict(set)
    mockup_stock = defaultdict(lambda: defaultdict(set))
    unpriced_stock = set()

    for row in sales:
        if row["branchkey"] not in by_key:
            unknown_branches.add(row["branchkey"])
            continue
        account = "rev_service" if row["category"] == "service" else f"rev_{row['category']}"
        data[row["branchkey"]][row["month"]][account] += Decimal(row["amount"] or 0)
        active[row["month"]].add("sales")

    for row in stock:
        if row["branchkey"] not in by_key:
            continue
        source = row.get("source")
        if source == "unpriced":
            unpriced_stock.add((row["month"], row["branchkey"], row["kind"]))
            if row["amount"] is None:
                continue
        amount = Decimal(row["amount"] or 0)
        month = data[row["branchkey"]][row["month"]]
        if row["kind"] == "close":
            amount = -amount
        if row["category"] == "supplies":
            account = "exp_supplies"
        else:
            account = f"cogs_{row['kind']}_{row['category']}"
        month[account] += amount
        if source in ("mockup", "unpriced"):
            mockup_stock[row["branchkey"]][row["month"]].add(account)
        active[row["month"]].add("stock")

    for row in deductions or ():
        if row["branchkey"] not in by_key:
            continue
        amount = Decimal(row["amount"] or 0)
        month = data[row["branchkey"]][row["month"]]
        if row["category"] == "supplies":
            month["exp_supplies"] -= amount
        else:
            month[f"cogs_{row['kind']}_{row['category']}"] -= amount
        month[DEDUCTION_ACCOUNTS[row["kind"]]] += amount
        active[row["month"]].add("stock_only" if row.get("source") == "stock_only" else "waste")

    petty_cash_months = {(line["branchkey"], _line_month(line)) for line in lines if line["source"] == "petty_cash"}
    for line in lines:
        month = _line_month(line)
        if month is None:
            continue
        account, reason, mapped = classify(line["source"], line["branchkey"], line["line_type"],
                                           line["cost_group"], line["item"], month in stock_only_months,
                                           (line["branchkey"], month) in petty_cash_months)
        amount = Decimal(line["amount"] or 0)
        if (line["source"] == "branch_expense" and account is not None
                and (line["cost_group"] or "").strip() == PETTY_CASH_GROUP and amount):
            no_petty_cash[month].add(line["branchkey"])
        if account is None:
            excluded[(line["source"], line["cost_group"], reason)] += amount
            continue
        if not mapped:
            unmapped[(line["source"], line["cost_group"], account)] += amount
        note = pending_review(line["source"], line["cost_group"], line["item"])
        if note:
            pending[(line["source"], line["cost_group"], account, note)] += amount
        active[month].add(line["source"])
        if line["branchkey"] == HQ_BRANCH:
            hq[month][account] += amount
        elif line["branchkey"] in by_key:
            data[line["branchkey"]][month][account] += amount
        else:
            unknown_branches.add(line["branchkey"])

    for month_no, accounts in sorted(hq.items()):
        revenue = {key: sum(data[key][month_no][k] for k in ("rev_food", "rev_drink", "rev_dessert", "rev_service"))
                   for key in by_key}
        total = sum(revenue.values())
        if not total:
            issues["ไม่มียอดขาย จึงยังไม่ได้ปันส่วนค่าใช้จ่ายส่วนกลาง (CK)"].append(
                f"{MONTHS[month_no - 1]} {sum(accounts.values()):,.2f}")
            continue
        for key, branch_revenue in revenue.items():
            for account, amount in accounts.items():
                data[key][month_no][account] += amount * branch_revenue / total

    for row in recipe or ():
        if row["branchkey"] in by_key and row["percent"] is not None:
            month = data[row["branchkey"]][row["month"]]
            base = month["rev_food"] + month["rev_drink"] + month["rev_dessert"]
            month["food_cost_recipe"] = base * Decimal(row["percent"]) / 100
            month["food_cost_recipe_base"] = base

    for month_no in sorted(active):
        name = MONTHS[month_no - 1]
        if "sales" not in active[month_no]:
            issues["ไม่มียอดขายจาก POS"].append(name)
        elif sales_last_day and sales_last_day.get(month_no, 31) < monthrange(year, month_no)[1]:
            issues["ยอดขาย POS ยังไม่ครบเดือน (มีถึงวันที่)"].append(f"{name} {sales_last_day[month_no]}")
        if stock_dates is not None:
            if month_no not in stock_dates:
                issues["ไม่มีมูลค่าสินค้ายกยอดต้นงวด ต้นทุนขายยังไม่ครบ"].append(name)
            if month_no + 1 not in stock_dates:
                issues["ไม่มีมูลค่าสินค้ายกยอดปลายงวด ต้นทุนขายยังไม่ครบ"].append(name)
    for month_no, keys in sorted(no_petty_cash.items()):
        names = [DISPLAY_NAMES.get(str(k), by_key[k]["name_en"]) for k in sorted(keys, key=branch_sort_key)
                 if k in by_key]
        if names:
            issues[NO_PETTY_CASH].append(f"{MONTHS[month_no - 1]} ({', '.join(names)})")
    if unknown_branches:
        issues["branchkey ไม่อยู่ในรายชื่อสาขาที่ขาย ข้อมูลไม่ถูกนำมาคิด"] = sorted(unknown_branches)
    for (_, group, _, note), amount in sorted(pending.items()):
        issues["รายการรอยืนยันการลงบัญชี (ยังนับใน P&L)"].append(f"{group} {amount:,.2f} — {note}")
    for text, items in (notes or {}).items():
        issues[text].extend(items)
    for month_no, key, kind in sorted(unpriced_stock, key=lambda entry: (entry[0], branch_sort_key(entry[1]), entry[2])):
        branch = DISPLAY_NAMES.get(str(key), by_key[key]["name_en"])
        label = "ต้นงวด" if kind == "open" else "ปลายงวด"
        issues["ยอดสต็อกเบื้องต้นยังตีราคาไม่ครบ จึงรวมเฉพาะรายการที่มีต้นทุนใน P&L"].append(
            f"{MONTHS[month_no - 1]} {branch} ({label})")

    result = {}
    for key, branch in by_key.items():
        months = {name: _totals(data[key][month_no]) for month_no, name in enumerate(MONTHS, start=1)}
        result[branch["key"]] = {"branchkey": key, "name_en": DISPLAY_NAMES.get(str(key), branch["name_en"]),
                                 "name_th": branch["name_th"], "months": months}
        if key in mockup_stock:
            result[branch["key"]]["mockup_stock"] = {
                MONTHS[month_no - 1]: sorted(accounts) for month_no, accounts in mockup_stock[key].items()
            }
    return {
        "year": year, "year_be": year + 543, "branches": result,
        "branch_order": [branch["key"] for branch in by_key.values()],
        "available": {name: sorted(active.get(month_no, set())
                                   | ({"stock_close"} if stock_dates and month_no + 1 in stock_dates else set()))
                      for month_no, name in enumerate(MONTHS, start=1)},
        "warnings": [f"{text}: {', '.join(items)}" for text, items in issues.items()],
        "excluded": [{"source": s, "cost_group": g, "reason": r, "amount": _money(a)}
                     for (s, g, r), a in sorted(excluded.items(), key=lambda kv: kv[0][:2])],
        "unmapped": [{"source": s, "cost_group": g, "account": acc, "amount": _money(a)}
                     for (s, g, acc), a in sorted(unmapped.items())],
        "pending_review": [{"source": s, "cost_group": g, "account": acc, "note": n, "amount": _money(a)}
                           for (s, g, acc, n), a in sorted(pending.items())],
    }


def _totals(values: dict) -> dict:
    v = dict(values)
    for kind in COGS_KINDS:
        v[f"cogs_{kind}_total"] = sum(v[f"cogs_{kind}_{c}"] for c in CATEGORIES)
    for c in CATEGORIES:
        v[f"cogs_{c}"] = sum(v[f"cogs_{kind}_{c}"] for kind in COGS_KINDS)
    v["revenue"] = sum(v[k] for k in REVENUE_KEYS)
    v["cogs"] = v["cogs_before_hq"] = sum(v[f"cogs_{c}"] for c in CATEGORIES)
    v["gross_profit"] = v["revenue"] - v["cogs"]
    v["direct_expense"] = sum(v[k] for k in EXPENSE_KEYS)
    v["profit_before"] = v["gross_profit"] - v["direct_expense"]
    v["depreciation"] = v["exp_depr"] + v["hq_depr"]
    v["net_profit"] = v["profit_before"] - sum(v[k] for k in HQ_KEYS) - v["interest"]
    v["ebitda"] = v["net_profit"] + v["interest"] + v["depreciation"]
    return {key: _money(value) for key, value in v.items()}


def _money(value) -> float:
    return float(round(Decimal(value), 2))


def mapping_rules() -> dict:
    """The mapping tables, for display on the web report."""
    return {
        "expenses": EXPENSE_GROUPS, "rental": RENTAL_GROUPS, "branch_expense": BRANCH_EXPENSE_GROUPS,
        "equipment": EQUIPMENT_GROUPS, "deductions": DEDUCTION_ACCOUNTS, "stock_only_waste": STOCK_ONLY_WASTE,
        "replaced_by_stock_only": {"branch_expense": {ENTERTAIN_GROUP: ENTERTAIN_REPLACED}},
        "salary": SALARY_TYPES, "hq": HQ_ACCOUNTS, "hq_default": "hq_admin", "bonus_month": BONUS_MONTH,
        "excluded_groups": {"expenses": EXCLUDED_EXPENSE_GROUPS, "rental": EXCLUDED_RENTAL_GROUPS,
                            "petty_cash": EXCLUDED_PETTY_CASH_GROUPS},
        "petty_cash": PETTY_CASH_GROUPS,
        "replaced_by_petty_cash": {"branch_expense": {PETTY_CASH_GROUP: PETTY_CASH_REPLACED}},
        "excluded_items": [{"cost_group": g, "keyword": k, "reason": r} for g, k, r in EXCLUDED_EXPENSE_ITEMS],
        "excluded_at_branch": {"expenses": {CK_EXPENSE_GROUP: CK_EXPENSE_AT_BRANCH}},
        "item_accounts": [{"cost_group": g, "keyword": k, "account": a} for g, k, a in EXPENSE_ITEM_ACCOUNTS],
        "pending_items": [{"cost_group": g, "keyword": k, "note": n} for g, k, n in PENDING_EXPENSE_ITEMS],
        "fallback": FALLBACK,
    }
