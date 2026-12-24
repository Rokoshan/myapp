"""Monthly sales continuity and daily stock balance of a branch (Stock Movement report tabs).

Sales continuity (per menu, set components excluded):
    Gaps are counted in bill days (days the branch has any POS bill), so days without sales data are not
    gaps. A menu is flagged ควรตรวจสอบ only when a gap is unlikely by chance after correcting for testing many
    menus (Benjamini-Hochberg, FDR 5%):
    - longest gap between sale days: p = share of random placements of the same number of sale days whose
      longest interior gap is at least as long (simulated, depends only on sale days and bill days);
    - no sale at the start or end of the month: p = chance that all sale days fall in the other bill days
      under the same random placement, C(bill days - gap, sale days) / C(bill days, sale days).
    Menus sold on fewer than MIN_TESTED_DAYS days are listed but not tested.

Daily balance (per material used by sales or stock-only items, base unit):
    balance = opening carry-forward + receipts - transfers out - confirmed waste - sales and stock-only usage,
    receipts of a day counted before its usage. cause explains why a sold material ran out of stock in the system.
"""

import math
import random
from collections import defaultdict
from datetime import date
from decimal import Decimal

MIN_TESTED_DAYS = 5
FDR = 0.05
SIMULATIONS = 5000

PATTERN_TEXT = {"EVERY_DAY": "ขายทุกวัน", "INTERMITTENT": "ขายเป็นช่วงๆ", "LATE_START": "เริ่มขายกลางเดือน",
                "STOPPED": "ไม่ได้ขายช่วงท้ายเดือน", "RARE": "ขายนานๆ ครั้ง"}
CAUSE_TEXT = {"SHORT": "ขายเกินยอดคงเหลือ", "NO_RECEIPT": "ไม่มียอดยกมาและไม่มีใบรับ",
              "NEVER_RECEIVED": "รหัสในสูตรไม่เคยรับเข้าสาขา", "UNKNOWN_OPENING": "ไม่ทราบยอดยกมา (นอก Template)",
              "UNCONVERTIBLE": "แปลงหน่วยไม่ได้", "OK": "ปกติ"}
CAUSE_ORDER = list(CAUSE_TEXT)


def _longest_interior_gap(positions: list[int]) -> tuple[int, int | None]:
    """(length, first index) of the longest run of bill days between two sale days."""
    longest, start = 0, None
    for previous, current in zip(positions, positions[1:]):
        if current - previous - 1 > longest:
            longest, start = current - previous - 1, previous + 1
    return longest, start


class _GapNull:
    """Simulated distribution of the longest interior gap for k sale days among n bill days."""

    def __init__(self, simulations: int = SIMULATIONS, seed: int = 0):
        self.simulations, self.seed, self.cache = simulations, seed, {}

    def p_value(self, k: int, n: int, gap: int) -> float:
        if (k, n) not in self.cache:
            rng = random.Random(f"{self.seed}-{k}-{n}")
            self.cache[(k, n)] = sorted(_longest_interior_gap(sorted(rng.sample(range(n), k)))[0]
                                        for _ in range(self.simulations))
        values = self.cache[(k, n)]
        lo, hi = 0, len(values)
        while lo < hi:
            mid = (lo + hi) // 2
            if values[mid] < gap:
                lo = mid + 1
            else:
                hi = mid
        return (len(values) - lo + 1) / (len(values) + 1)


def _benjamini_hochberg(p_values: list[float], fdr: float = FDR) -> float:
    """Largest p-value that passes BH at `fdr` (0 when none passes)."""
    ordered, m, cutoff = sorted(p_values), len(p_values), 0.0
    for rank, value in enumerate(ordered, 1):
        if value <= fdr * rank / m:
            cutoff = value
    return cutoff


def sales_continuity(rows: list[dict], calendar: list[date], bill_days: list[date],
                     simulations: int = SIMULATIONS) -> list[dict]:
    """rows: product_code, product_name, bill_date, quantity (one per day and product, no set components).
    Returns one row per menu with `daily` quantities aligned to `calendar` (None on days without bills)."""
    index = {day: i for i, day in enumerate(bill_days)}
    n = len(bill_days)
    sold: dict[str, dict[date, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    names: dict[str, str | None] = {}
    for row in rows:
        code = (row["product_code"] or "").strip()
        sold[code][row["bill_date"]] += Decimal(row["quantity"] or 0)
        names[code] = names.get(code) or row["product_name"]
    null = _GapNull(simulations)
    products, tests = [], []
    for code, days in sold.items():
        positions = sorted(index[day] for day, quantity in days.items() if day in index and quantity > 0)
        k = len(positions)
        if not k:
            continue
        gap, gap_start = _longest_interior_gap(positions)
        head, tail = positions[0], n - 1 - positions[-1]
        interval = n / k
        threshold = max(4, math.ceil(2 * interval))
        pattern = ("EVERY_DAY" if k == n else "RARE" if k < MIN_TESTED_DAYS else "STOPPED" if tail >= threshold
                   else "LATE_START" if head >= threshold else "INTERMITTENT")
        total = sum(days.values(), Decimal(0))
        item = {"product_code": code, "product_name": names[code], "sold_days": k, "bill_days": n,
                "total_quantity": total, "average_per_sold_day": total / k,
                "longest_gap_days": gap, "longest_gap_start": bill_days[gap_start] if gap_start is not None else None,
                "gap_ratio": Decimal(gap) / Decimal(str(interval)) if gap else Decimal(0),
                "head_gap_days": head, "tail_gap_days": tail, "last_sold": bill_days[positions[-1]],
                "pattern": pattern, "pattern_text": PATTERN_TEXT[pattern], "flagged": False, "reasons": [],
                "p_value": None, "note": None,
                "daily": [days.get(day, Decimal(0)) if day in index else None for day in calendar]}
        if MIN_TESTED_DAYS <= k < n:
            if gap >= 2:
                tests.append((null.p_value(k, n, gap), item,
                              f"ไม่ได้ขาย {gap} วันติดกันตั้งแต่ {bill_days[gap_start]:%d/%m}"))
            for edge, text in ((tail, f"ไม่ได้ขาย {tail} วันสุดท้าย"), (head, f"ไม่ได้ขาย {head} วันแรก")):
                if edge >= 2:
                    tests.append((math.comb(n - edge, k) / math.comb(n, k), item, text))
        products.append(item)
    cutoff = _benjamini_hochberg([test[0] for test in tests]) if tests else 0.0
    for p_value, item, reason in tests:
        if item["p_value"] is None or p_value < item["p_value"]:
            item["p_value"], item["note"] = p_value, reason
        if p_value <= cutoff:
            item["flagged"] = True
            item["reasons"].append(reason)
    products.sort(key=lambda p: (not p["flagged"], 1.0 if p["p_value"] is None else p["p_value"],
                                 -p["gap_ratio"], p["product_code"]))
    return products


def daily_balance(calendar: list[date], opening: dict[str, Decimal], known_opening: set[str],
                  receipts: dict[str, dict[date, Decimal]], outflows: dict[str, dict[date, Decimal]],
                  usage: dict[str, dict[date, Decimal]], ever_received: set[str],
                  tolerance: dict[str, Decimal], issues: dict[str, list[str]]) -> list[dict]:
    """One row per material with usage in the month; quantities in the base unit.

    known_opening: materials of the previous month's template (their carry-forward, even 0, is known).
    tolerance: base quantity a balance may go below 0 before it counts (e.g. one order unit)."""
    rows = []
    for code, used_by_day in usage.items():
        used = sum(used_by_day.values(), Decimal(0))
        if used <= 0:
            continue
        balance = start = opening.get(code, Decimal(0))
        received = sum(receipts.get(code, {}).values(), Decimal(0))
        out = sum(outflows.get(code, {}).values(), Decimal(0))
        minimum, first_negative, daily = balance, None, []
        limit = -tolerance.get(code, Decimal(0))
        for day in calendar:
            got = receipts.get(code, {}).get(day, Decimal(0))
            sent = outflows.get(code, {}).get(day, Decimal(0))
            sold = used_by_day.get(day, Decimal(0))
            balance += got - sent - sold
            if balance < minimum:
                minimum = balance
            if first_negative is None and balance < limit:
                first_negative = day
            if got or sent or sold:
                daily.append({"day": day, "received": got, "out": sent, "used": sold, "balance": balance})
        if issues.get(code):
            cause = "UNCONVERTIBLE"
        elif not start and not received:
            cause = ("NEVER_RECEIVED" if code not in ever_received
                     else "NO_RECEIPT" if code in known_opening else "UNKNOWN_OPENING")
        elif first_negative is not None:
            cause = "SHORT" if code in known_opening else "UNKNOWN_OPENING"
        else:
            cause = "OK"
        rows.append({"material_code": code, "opening": start, "opening_known": code in known_opening,
                     "received": received, "out": out, "used": used, "closing": balance, "minimum": minimum,
                     "first_negative": first_negative, "cause": cause, "cause_text": CAUSE_TEXT[cause],
                     "issues": issues.get(code, []), "daily": daily})
    rows.sort(key=lambda r: (CAUSE_ORDER.index(r["cause"]), r["minimum"] / r["used"], r["material_code"]))
    return rows
