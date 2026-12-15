"""Where each material is ordered from (orderfrom), from POS order templates plus manual supplier items.

POS templates (ck, store, market, weekly) are scraped daily; a template is rewritten only when the
SHA-256 of its normalized items changes. Supplier items are maintained by portal admins.
"""

import hashlib
import json
from datetime import datetime
from zoneinfo import ZoneInfo

POS_ORDERFROMS = ("ck", "store", "market", "weekly")
SUPPLIER = "supplier"
ORDERFROMS = (*POS_ORDERFROMS, SUPPLIER)
COMPARED = ("material_name", "material_unit", "pos_document_id")


def bangkok_month() -> tuple[int, int]:
    today = datetime.now(ZoneInfo("Asia/Bangkok")).date()
    return today.year, today.month


def _text(value) -> str | None:
    text = " ".join(str(value).split()) if value is not None else ""
    return text or None


def normalize_items(rows: list[dict]) -> list[dict]:
    """Trimmed items keyed by material_code; blank codes are skipped and the first duplicate wins."""
    items, seen = [], set()
    for row in rows:
        code = _text(row.get("material_code"))
        if not code or code in seen:
            continue
        seen.add(code)
        items.append({"material_code": code, "material_name": _text(row.get("material_name")),
                      "material_unit": _text(row.get("material_unit")),
                      "pos_document_id": row.get("pos_document_id"), "line_no": row.get("line_no")})
    return items


def content_hash(items: list[dict]) -> str:
    """Order-independent hash of normalized items (line_no is ignored so reordering is not a change)."""
    payload = sorted(([i["material_code"], i["material_name"], i["material_unit"], i["pos_document_id"]]
                      for i in items), key=lambda row: row[0])
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode("utf-8")).hexdigest()


def diff_items(old: list[dict], new: list[dict]) -> dict[str, list]:
    """{added: [new], removed: [old], updated: [(old, new)]} by material_code."""
    before = {item["material_code"]: item for item in old}
    after = {item["material_code"]: item for item in new}
    return {
        "added": [after[code] for code in after if code not in before],
        "removed": [before[code] for code in before if code not in after],
        "updated": [(before[code], after[code]) for code in after
                    if code in before and any(before[code].get(k) != after[code].get(k) for k in COMPARED)],
    }
