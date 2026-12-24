"""Daily sales completeness check for the POS sales import (table sales_import_status).

A branch-day is suspect when it has no bills or fewer than SALES_SUSPECT_RATIO (default 0.65) of the median
bill count of the same weekday in the previous SALES_BASELINE_WEEKS (default 8) weeks; the median needs at
least SALES_BASELINE_MIN_SAMPLES (default 4) earlier days with bills, otherwise only the zero-bill rule applies.
Suspect days are re-scraped on every run. They become final only once they are SALES_FINAL_AFTER_DAYS
(default 3) days old and the bill count did not change since the previous check; a final day is low (needs a
person to check) and is not scraped again. A day still changing after SALES_MAX_RETRY_DAYS (default 7) stays
suspect (POS is still filling it) and is flagged overdue so the job logs a warning.
"""

import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from statistics import median

COMPLETE, SUSPECT, FINAL = 'complete', 'suspect', 'final'


@dataclass(frozen=True)
class CompletenessRules:
    suspect_ratio: Decimal = Decimal('0.65')
    baseline_weeks: int = 8
    min_samples: int = 4
    final_after_days: int = 3
    max_retry_days: int = 7

    @classmethod
    def from_env(cls) -> 'CompletenessRules':
        def number(name, default, cast):
            value = os.environ.get(name, '').strip()
            return cast(value) if value else default
        rules = cls(
            suspect_ratio=number('SALES_SUSPECT_RATIO', cls.suspect_ratio, Decimal),
            baseline_weeks=number('SALES_BASELINE_WEEKS', cls.baseline_weeks, int),
            min_samples=number('SALES_BASELINE_MIN_SAMPLES', cls.min_samples, int),
            final_after_days=number('SALES_FINAL_AFTER_DAYS', cls.final_after_days, int),
            max_retry_days=number('SALES_MAX_RETRY_DAYS', cls.max_retry_days, int),
        )
        if not (0 < rules.suspect_ratio <= 1 and rules.baseline_weeks > 0 and 0 < rules.min_samples
                <= rules.baseline_weeks and 0 < rules.final_after_days <= rules.max_retry_days):
            raise ValueError(f"Invalid sales completeness settings: {rules}")
        return rules

    @property
    def history_days(self) -> int:
        return 7 * self.baseline_weeks


def expected_count(sale_date: date, counts: dict[date, int], rules: CompletenessRules) -> Decimal | None:
    """Median bill count of the same weekday over the previous weeks (days with bills only)."""
    samples = [counts[day] for day in (sale_date - timedelta(weeks=week) for week in range(1, rules.baseline_weeks + 1))
               if counts.get(day, 0) > 0]
    if len(samples) < rules.min_samples:
        return None
    return Decimal(str(median(samples))).quantize(Decimal('0.1'), ROUND_HALF_UP)


def is_low(bill_count: int, expected: Decimal | None, rules: CompletenessRules) -> bool:
    return bill_count == 0 or (expected is not None and bill_count < expected * rules.suspect_ratio)


def next_status(branch_key: str, sale_date: date, counts: dict[date, int], previous: dict | None,
                today: date, now: datetime, rules: CompletenessRules, scraped: bool = True) -> dict:
    """sales_import_status row after checking a day; scraped=False is a check of existing data only."""
    bill_count = counts.get(sale_date, 0)
    expected = expected_count(sale_date, counts, rules)
    status = SUSPECT if is_low(bill_count, expected, rules) else COMPLETE
    overdue = False
    if status == SUSPECT and scraped:
        age = (today - sale_date).days
        unchanged = previous is not None and previous['status'] == SUSPECT and previous['bill_count'] == bill_count
        if age >= rules.final_after_days and unchanged:
            status = FINAL
        else:
            overdue = age >= rules.max_retry_days
    return {
        'branch_key': branch_key, 'sale_date': sale_date, 'bill_count': bill_count, 'expected_count': expected,
        'status': status, 'attempts': (previous['attempts'] if previous else 0) + (1 if scraped else 0),
        'last_checked_at': now, 'overdue': overdue,
    }


def plan_sales_days(branch_key: str, dates: list[date], statuses: dict[date, dict], counts: dict[date, int],
                    today: date, now: datetime, rules: CompletenessRules,
                    force: bool = False) -> tuple[list[date], list[dict]]:
    """Check before scraping: returns (dates to scrape, complete status rows from data already imported).

    complete/final days are skipped, suspect days are retried, days without a status are scraped when they
    have no bills or look low, otherwise recorded as complete without scraping. force scrapes every day.
    """
    if force:
        return list(dates), []
    to_scrape, checked = [], []
    for day in dates:
        previous = statuses.get(day)
        if previous is not None:
            if previous['status'] == SUSPECT:
                to_scrape.append(day)
            continue
        if not counts.get(day):
            to_scrape.append(day)
            continue
        row = next_status(branch_key, day, counts, None, today, now, rules, scraped=False)
        if row['status'] == COMPLETE:
            checked.append(row)
        else:
            to_scrape.append(day)
    return to_scrape, checked


def final_low_email(rows: list[dict], branch_names: dict[str, str], rules: CompletenessRules) -> tuple[str, str]:
    lines = [
        f"วันที่ยอดบิลยังต่ำกว่าปกติหลังดึงซ้ำครบเกณฑ์ (ต่ำกว่า {rules.suspect_ratio * 100:.0f}% ของมัธยฐาน"
        f" วันเดียวกันย้อนหลัง {rules.baseline_weeks} สัปดาห์ หรือไม่มีบิล)",
        "กรุณาตรวจสอบกับ POS ว่าข้อมูลครบหรือร้านปิด/ยอดน้อยจริง ระบบจะไม่ดึงวันเหล่านี้ซ้ำอัตโนมัติแล้ว",
        "",
    ]
    for row in sorted(rows, key=lambda r: (r['sale_date'], r['branch_key'])):
        expected = '-' if row['expected_count'] is None else f"{row['expected_count']}"
        lines.append(
            f"- {row['sale_date'].isoformat()} สาขา {branch_names.get(row['branch_key'], row['branch_key'])}"
            f" ({row['branch_key']}): บิล {row['bill_count']} / มัธยฐาน {expected} · ดึงแล้ว {row['attempts']} ครั้ง")
    lines += ["", "ถ้าต้องการดึงใหม่: ลบแถวใน sales_import_status ของสาขา/วันนั้น แล้วรัน sales job ของเดือนนั้นอีกครั้ง"]
    return f"[Sales import] {len(rows)} วันยอดบิลน้อยกว่าปกติ (final)", "\n".join(lines)
