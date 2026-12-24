"""MySQL access for recipes, recipe_versions, recipe_version_materials, recipe_costings and recipe_outbox.

One repository wraps one connection (session time zone UTC). Writes run inside `transaction()`.
DATETIME columns are UTC; DATE columns (effective_from, cost_date) are Thai business dates.
"""

import json
from contextlib import contextmanager
from datetime import date, datetime, timezone

from mysql import connector

DUPLICATE_KEY = 1062

RECIPE_COLUMNS = (
    "r.id, r.recipe_code, r.recipe_type, r.branch_key, r.output_material_code, r.is_active, "
    "r.created_by, r.created_at, r.updated_at"
)
VERSION_COLUMNS = (
    "id, recipe_id, version_no, recipe_name, status, effective_from, output_quantity, output_unit_code, "
    "copied_from_version_id, change_note, lock_version, created_by, created_at, published_by, published_at, "
    "discarded_by, discarded_at, discard_reason"
)
EFFECTIVE_VERSION_ID = (
    "(SELECT ev.id FROM recipe_versions ev WHERE ev.recipe_id = r.id AND ev.status = 'PUBLISHED' "
    "AND ev.effective_from <= %s ORDER BY ev.effective_from DESC LIMIT 1)"
)


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _utc(value):
    return value.replace(tzinfo=timezone.utc) if isinstance(value, datetime) and value.tzinfo is None else value


def _row(row: dict | None) -> dict | None:
    if row is None:
        return None
    row = {key: _utc(value) for key, value in row.items()}
    if "is_active" in row:
        row["is_active"] = bool(row["is_active"])
    for key in ("formula_json", "details_json", "payload_json"):
        if isinstance(row.get(key), (str, bytes, bytearray)):
            row[key] = json.loads(row[key])
    return row


@contextmanager
def open_connection():
    from app.db import mysql_client

    connection = connector.connect(**mysql_client.setting, time_zone="+00:00")
    try:
        yield connection
    finally:
        try:
            if connection.in_transaction:
                connection.rollback()
        finally:
            connection.close()


class RecipeRepository:
    def __init__(self, connection):
        self.connection = connection

    @contextmanager
    def transaction(self):
        if self.connection.in_transaction:
            self.connection.rollback()
        self.connection.start_transaction()
        try:
            yield
            self.connection.commit()
        except BaseException:
            self.connection.rollback()
            raise

    def _all(self, sql: str, params=()) -> list[dict]:
        cursor = self.connection.cursor(dictionary=True)
        try:
            cursor.execute(sql, params)
            return [_row(row) for row in cursor.fetchall()]
        finally:
            cursor.close()

    def _one(self, sql: str, params=()) -> dict | None:
        rows = self._all(sql, params)
        return rows[0] if rows else None

    def _execute(self, sql: str, params=()) -> tuple[int, int]:
        cursor = self.connection.cursor()
        try:
            cursor.execute(sql, params)
            return cursor.lastrowid, cursor.rowcount
        finally:
            cursor.close()

    # --- branches -------------------------------------------------------------------------------

    def list_branches(self) -> list[dict]:
        return self._all(
            "SELECT branchkey AS branch_key, COALESCE(NULLIF(TRIM(branch_thai), ''), branch) AS branch_name "
            "FROM shopinfo ORDER BY CAST(branchkey AS UNSIGNED), branchkey")

    def branch_exists(self, branch_key: str) -> bool:
        return self._one("SELECT 1 AS found FROM shopinfo WHERE branchkey = %s", (branch_key,)) is not None

    # --- recipes --------------------------------------------------------------------------------

    def list_recipes(self, *, today: date, q: str | None, recipe_type: str | None, branch_key: str | None,
                     active: bool | None, page: int, page_size: int,
                     status: str | None = None) -> tuple[list[dict], int]:
        """branch_key: None = all, '' = standard (no branch), else that branch only.
        status: DRAFT = has an open draft; COMPLETE = no draft and at least one published version."""
        conditions, params = [], []
        if q:
            pattern = f"%{_escape_like(q)}%"
            conditions.append(
                "(r.recipe_code LIKE %s OR r.output_material_code LIKE %s OR EXISTS ("
                "SELECT 1 FROM recipe_versions nv WHERE nv.recipe_id = r.id AND nv.recipe_name LIKE %s))")
            params += [pattern, pattern, pattern]
        if recipe_type:
            conditions.append("r.recipe_type = %s")
            params.append(recipe_type)
        if branch_key is not None:
            conditions.append("r.branch_scope = %s")
            params.append(branch_key)
        if active is not None:
            conditions.append("r.is_active = %s")
            params.append(active)
        has_draft = "EXISTS (SELECT 1 FROM recipe_versions sd WHERE sd.draft_recipe_id = r.id)"
        if status == "DRAFT":
            conditions.append(has_draft)
        elif status == "COMPLETE":
            conditions.append(f"NOT {has_draft} AND EXISTS (SELECT 1 FROM recipe_versions sp "
                              "WHERE sp.recipe_id = r.id AND sp.status = 'PUBLISHED')")
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        total = self._one(f"SELECT COUNT(*) AS total FROM recipes r {where}", params)["total"]
        rows = self._all(
            f"SELECT {RECIPE_COLUMNS}, cur.id AS current_version_id, cur.version_no AS current_version_no, "
            "cur.effective_from AS current_effective_from, dr.id AS draft_version_id, "
            "COALESCE(cur.recipe_name, (SELECT lv.recipe_name FROM recipe_versions lv WHERE lv.recipe_id = r.id "
            "ORDER BY lv.version_no DESC LIMIT 1)) AS recipe_name "
            f"FROM recipes r LEFT JOIN recipe_versions cur ON cur.id = {EFFECTIVE_VERSION_ID} "
            f"LEFT JOIN recipe_versions dr ON dr.draft_recipe_id = r.id {where} "
            "ORDER BY r.recipe_code LIMIT %s OFFSET %s",
            [today, *params, page_size, (page - 1) * page_size])
        return rows, total

    def get_recipe(self, recipe_id: int, *, for_update: bool = False) -> dict | None:
        lock = " FOR UPDATE" if for_update else ""
        return self._one(f"SELECT {RECIPE_COLUMNS} FROM recipes r WHERE r.id = %s{lock}", (recipe_id,))

    def get_recipe_by_code(self, recipe_code: str) -> dict | None:
        return self._one(f"SELECT {RECIPE_COLUMNS} FROM recipes r WHERE r.recipe_code = %s", (recipe_code,))

    def producers_of(self, material_code: str, *, for_update: bool = False) -> list[dict]:
        lock = " FOR UPDATE" if for_update else ""
        return self._all(f"SELECT {RECIPE_COLUMNS} FROM recipes r WHERE r.output_material_code = %s{lock}",
                         (material_code,))

    def insert_recipe(self, *, recipe_code: str, recipe_type: str, branch_key: str | None,
                      output_material_code: str | None, created_by: str) -> int:
        recipe_id, _ = self._execute(
            "INSERT INTO recipes (recipe_code, recipe_type, branch_key, output_material_code, created_by) "
            "VALUES (%s, %s, %s, %s, %s)",
            (recipe_code, recipe_type, branch_key, output_material_code, created_by))
        return recipe_id

    # --- versions -------------------------------------------------------------------------------

    def list_versions(self, recipe_id: int) -> list[dict]:
        return self._all(f"SELECT {VERSION_COLUMNS} FROM recipe_versions WHERE recipe_id = %s "
                         "ORDER BY version_no DESC", (recipe_id,))

    def get_version(self, version_id: int, *, for_update: bool = False) -> dict | None:
        lock = " FOR UPDATE" if for_update else ""
        return self._one(f"SELECT {VERSION_COLUMNS}, formula_json FROM recipe_versions WHERE id = %s{lock}",
                         (version_id,))

    def draft_of(self, recipe_id: int) -> dict | None:
        return self._one(f"SELECT {VERSION_COLUMNS} FROM recipe_versions WHERE draft_recipe_id = %s", (recipe_id,))

    def list_drafts(self, recipe_types: list[str]) -> list[dict]:
        """Open drafts of recipes of the given types, with the latest published effective date."""
        if not recipe_types:
            return []
        marks = ", ".join(["%s"] * len(recipe_types))
        return self._all(
            "SELECT v.id, v.recipe_id, v.version_no, v.recipe_name, v.lock_version, v.change_note, v.created_by, "
            "v.created_at, r.recipe_code, r.recipe_type, r.branch_key, r.output_material_code, r.is_active, "
            "(SELECT MAX(p.effective_from) FROM recipe_versions p WHERE p.recipe_id = r.id "
            "AND p.status = 'PUBLISHED') AS last_effective_from "
            "FROM recipe_versions v JOIN recipes r ON r.id = v.draft_recipe_id "
            f"WHERE r.recipe_type IN ({marks}) ORDER BY r.recipe_type, r.recipe_code",
            tuple(recipe_types))

    def next_version_no(self, recipe_id: int) -> int:
        row = self._one("SELECT COALESCE(MAX(version_no), 0) + 1 AS next_no FROM recipe_versions "
                        "WHERE recipe_id = %s", (recipe_id,))
        return int(row["next_no"])

    def effective_version(self, recipe_id: int, business_date: date) -> dict | None:
        return self._one(
            f"SELECT {VERSION_COLUMNS}, formula_json FROM recipe_versions WHERE recipe_id = %s "
            "AND status = 'PUBLISHED' AND effective_from <= %s ORDER BY effective_from DESC LIMIT 1",
            (recipe_id, business_date))

    def published_on(self, recipe_id: int, effective_from: date) -> dict | None:
        return self._one(f"SELECT {VERSION_COLUMNS} FROM recipe_versions WHERE recipe_id = %s "
                         "AND effective_from = %s", (recipe_id, effective_from))

    def insert_version(self, *, recipe_id: int, version_no: int, draft: dict, formula: dict,
                       copied_from_version_id: int | None, created_by: str) -> int:
        version_id, _ = self._execute(
            "INSERT INTO recipe_versions (recipe_id, version_no, recipe_name, output_quantity, output_unit_code, "
            "formula_json, copied_from_version_id, change_note, created_by) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (recipe_id, version_no, draft["recipe_name"], draft["output_quantity"], draft["output_unit_code"],
             json.dumps(formula, ensure_ascii=False), copied_from_version_id, draft.get("change_note"),
             created_by))
        self.replace_materials(version_id, formula)
        return version_id

    def update_draft(self, version_id: int, draft: dict, formula: dict) -> None:
        self._execute(
            "UPDATE recipe_versions SET recipe_name = %s, output_quantity = %s, output_unit_code = %s, "
            "formula_json = %s, change_note = %s, lock_version = lock_version + 1 "
            "WHERE id = %s AND status = 'DRAFT'",
            (draft["recipe_name"], draft["output_quantity"], draft["output_unit_code"],
             json.dumps(formula, ensure_ascii=False), draft.get("change_note"), version_id))
        self.replace_materials(version_id, formula)

    def replace_materials(self, version_id: int, formula: dict) -> None:
        self._execute("DELETE FROM recipe_version_materials WHERE recipe_version_id = %s", (version_id,))
        rows = [(version_id, line["lineNo"], line["materialCode"]) for line in formula["ingredients"]]
        if rows:
            cursor = self.connection.cursor()
            try:
                cursor.executemany("INSERT INTO recipe_version_materials (recipe_version_id, line_no, material_code) "
                                   "VALUES (%s, %s, %s)", rows)
            finally:
                cursor.close()

    def publish(self, version_id: int, *, effective_from: date, published_by: str, formula: dict) -> None:
        self._execute(
            "UPDATE recipe_versions SET status = 'PUBLISHED', effective_from = %s, formula_json = %s, "
            "published_by = %s, published_at = UTC_TIMESTAMP(6), lock_version = lock_version + 1 "
            "WHERE id = %s AND status = 'DRAFT'",
            (effective_from, json.dumps(formula, ensure_ascii=False), published_by, version_id))
        self.replace_materials(version_id, formula)

    def update_teaching(self, version_id: int, formula: dict) -> None:
        """Replace formula_json of a published version (display-only fields changed; materials stay the same)."""
        self._execute(
            "UPDATE recipe_versions SET formula_json = %s, lock_version = lock_version + 1 "
            "WHERE id = %s AND status = 'PUBLISHED'",
            (json.dumps(formula, ensure_ascii=False), version_id))

    def versions_using_material(self, material_code: str, *, for_update: bool = False) -> list[dict]:
        """DRAFT and PUBLISHED versions with a formula line of `material_code` (with the recipe code)."""
        lock = " FOR UPDATE" if for_update else ""
        return self._all(
            "SELECT v.id, v.recipe_id, v.version_no, v.recipe_name, v.status, v.effective_from, v.lock_version, "
            "v.formula_json, r.recipe_code FROM recipe_versions v JOIN recipes r ON r.id = v.recipe_id "
            "WHERE v.status IN ('DRAFT', 'PUBLISHED') AND v.id IN (SELECT recipe_version_id FROM "
            "recipe_version_materials WHERE material_code = %s) ORDER BY r.recipe_code, v.version_no" + lock,
            (material_code,))

    def replace_unit_snapshot(self, version_id: int, formula: dict) -> None:
        """Replace formula_json after the base unit of a material changed (quantities and units are unchanged)."""
        self._execute(
            "UPDATE recipe_versions SET formula_json = %s, lock_version = lock_version + 1 "
            "WHERE id = %s AND status IN ('DRAFT', 'PUBLISHED')",
            (json.dumps(formula, ensure_ascii=False), version_id))

    # --- PDF display names ----------------------------------------------------------------------

    _display_names_ready = False

    def ensure_display_names_table(self) -> None:
        if RecipeRepository._display_names_ready:
            return
        self._execute(
            "CREATE TABLE IF NOT EXISTS ingredient_display_names ("
            " material_code VARCHAR(50) NOT NULL PRIMARY KEY,"
            " display_name VARCHAR(255) NOT NULL,"
            " updated_by VARCHAR(100) NULL,"
            " updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,"
            " KEY ix_ingredient_display_names_name (display_name)"
            ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4")
        RecipeRepository._display_names_ready = True

    def list_display_names(self) -> list[dict]:
        self.ensure_display_names_table()
        return self._all("SELECT material_code, display_name, updated_by, updated_at FROM ingredient_display_names "
                         "ORDER BY display_name, material_code")

    def display_names(self, material_codes: list[str]) -> dict[str, str]:
        self.ensure_display_names_table()
        codes = list(dict.fromkeys(material_codes))
        if not codes:
            return {}
        rows = self._all("SELECT material_code, display_name FROM ingredient_display_names WHERE material_code IN "
                         f"({', '.join(['%s'] * len(codes))})", codes)
        return {row["material_code"]: row["display_name"] for row in rows}

    def save_display_names(self, display_name: str, material_codes: list[str], updated_by: str) -> None:
        self.save_display_name_rows(
            [{"material_code": code, "display_name": display_name} for code in dict.fromkeys(material_codes)],
            updated_by)

    def save_display_name_rows(self, rows: list[dict], updated_by: str) -> None:
        self.ensure_display_names_table()
        with self.transaction():
            for row in rows:
                self._execute(
                    "INSERT INTO ingredient_display_names (material_code, display_name, updated_by) VALUES (%s, %s, %s) "
                    "ON DUPLICATE KEY UPDATE display_name = VALUES(display_name), updated_by = VALUES(updated_by)",
                    (row["material_code"], row["display_name"], updated_by))

    def delete_display_name(self, material_code: str) -> bool:
        self.ensure_display_names_table()
        with self.transaction():
            _, count = self._execute("DELETE FROM ingredient_display_names WHERE material_code = %s", (material_code,))
        return count > 0

    def discard(self, version_id: int, *, discarded_by: str, reason: str) -> None:
        self._execute(
            "UPDATE recipe_versions SET status = 'DISCARDED', effective_from = NULL, discarded_by = %s, "
            "discarded_at = UTC_TIMESTAMP(6), discard_reason = %s, lock_version = lock_version + 1 "
            "WHERE id = %s AND status IN ('DRAFT', 'PUBLISHED')",
            (discarded_by, reason, version_id))

    # --- costing graph --------------------------------------------------------------------------

    def find_producer(self, material_code: str, branch_key: str | None, business_date: date) -> dict | None:
        """Active recipe producing `material_code` with a version effective on `business_date`.

        A recipe of `branch_key` wins over a standard branch / central kitchen recipe.
        """
        row = self._one(
            f"SELECT {RECIPE_COLUMNS}, {EFFECTIVE_VERSION_ID} AS version_id FROM recipes r "
            "WHERE r.output_material_code = %s AND r.is_active AND r.branch_scope IN (%s, '') "
            f"HAVING version_id IS NOT NULL ORDER BY r.branch_scope = '' LIMIT 1",
            (business_date, material_code, branch_key or ""))
        if row is None:
            return None
        return {"recipe": row, "version": self.get_version(row["version_id"])}

    def published_materials_of_producers(self, material_codes: list[str]) -> list[dict]:
        """(recipe_id, output_material_code, material_code) used by published versions of recipes
        producing any of `material_codes`."""
        if not material_codes:
            return []
        marks = ", ".join(["%s"] * len(material_codes))
        return self._all(
            "SELECT DISTINCT r.id AS recipe_id, r.output_material_code, rvm.material_code FROM recipes r "
            "JOIN recipe_versions rv ON rv.recipe_id = r.id AND rv.status = 'PUBLISHED' "
            "JOIN recipe_version_materials rvm ON rvm.recipe_version_id = rv.id "
            f"WHERE r.output_material_code IN ({marks})", material_codes)

    def recipes_using_materials(self, material_codes: list[str]) -> list[dict]:
        """Active recipes whose published versions use any of `material_codes` (one row per recipe/code)."""
        if not material_codes:
            return []
        marks = ", ".join(["%s"] * len(material_codes))
        return self._all(
            f"SELECT DISTINCT {RECIPE_COLUMNS}, rvm.material_code AS used_material_code FROM recipes r "
            "JOIN recipe_versions rv ON rv.recipe_id = r.id AND rv.status = 'PUBLISHED' "
            "JOIN recipe_version_materials rvm ON rvm.recipe_version_id = rv.id "
            f"WHERE r.is_active AND rvm.material_code IN ({marks}) ORDER BY r.id", material_codes)

    def effective_users_of(self, material_code: str, business_date: date) -> list[dict]:
        """Active recipes whose version effective on `business_date` uses `material_code` (with version_id)."""
        return self._all(
            f"SELECT DISTINCT {RECIPE_COLUMNS}, v.id AS version_id FROM recipes r "
            f"JOIN recipe_versions v ON v.id = {EFFECTIVE_VERSION_ID} "
            "JOIN recipe_version_materials rvm ON rvm.recipe_version_id = v.id "
            "WHERE r.is_active AND rvm.material_code = %s ORDER BY r.recipe_code",
            (business_date, material_code))

    def materials_in_use(self, material_codes: list[str], business_date: date) -> set[str]:
        """Codes used by an active recipe's version effective on `business_date`."""
        if not material_codes:
            return set()
        marks = ", ".join(["%s"] * len(material_codes))
        rows = self._all(
            "SELECT DISTINCT rvm.material_code FROM recipes r "
            f"JOIN recipe_versions v ON v.id = {EFFECTIVE_VERSION_ID} "
            "JOIN recipe_version_materials rvm ON rvm.recipe_version_id = v.id "
            f"WHERE r.is_active AND rvm.material_code IN ({marks})", (business_date, *material_codes))
        return {row["material_code"] for row in rows}

    def published_versions(self, recipe_id: int) -> list[dict]:
        return self._all(f"SELECT {VERSION_COLUMNS}, formula_json FROM recipe_versions WHERE recipe_id = %s "
                         "AND status = 'PUBLISHED' ORDER BY effective_from", (recipe_id,))

    def costing_keys_since(self, recipe_id: int, since: date) -> list[dict]:
        """Distinct (cost_branch_key, cost_date) of stored costings of the recipe dated on/after `since`."""
        return self._all(
            "SELECT DISTINCT c.cost_branch_key, c.cost_date FROM recipe_costings c "
            "JOIN recipe_versions v ON v.id = c.recipe_version_id "
            "WHERE v.recipe_id = %s AND c.cost_date >= %s ORDER BY c.cost_date", (recipe_id, since))

    def costing_in_effect(self, version_id: int, cost_branch_key: str | None, cost_date: date) -> dict | None:
        """Latest stored costing of the version/branch dated on or before `cost_date`."""
        return self._one(
            "SELECT id, cost_date, total_cost, unit_cost FROM recipe_costings WHERE recipe_version_id = %s "
            "AND cost_branch_scope = %s AND cost_date <= %s "
            "ORDER BY cost_date DESC, calculated_at DESC, id DESC LIMIT 1",
            (version_id, cost_branch_key or "", cost_date))

    # --- costings and outbox --------------------------------------------------------------------

    def insert_costing(self, *, version_id: int, cost_branch_key: str | None, cost_date: date,
                       calculation_version: str, trigger_type: str, material_cost, additional_cost,
                       output_quantity, output_unit_code: str, unit_cost, details: dict,
                       calculated_by: str) -> int:
        costing_id, _ = self._execute(
            "INSERT INTO recipe_costings (recipe_version_id, cost_branch_key, cost_date, calculation_version, "
            "trigger_type, material_cost, additional_cost, output_quantity, output_unit_code, unit_cost, "
            "details_json, calculated_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (version_id, cost_branch_key, cost_date, calculation_version, trigger_type, material_cost,
             additional_cost, output_quantity, output_unit_code, unit_cost,
             json.dumps(details, ensure_ascii=False), calculated_by))
        return costing_id

    def get_costing(self, costing_id: int) -> dict | None:
        return self._one("SELECT * FROM recipe_costings WHERE id = %s", (costing_id,))

    def latest_costing_id(self, version_id: int, cost_branch_key: str | None, cost_date: date) -> int | None:
        row = self._one(
            "SELECT id FROM recipe_costings WHERE recipe_version_id = %s AND cost_branch_scope = %s "
            "AND cost_date = %s ORDER BY calculated_at DESC, id DESC LIMIT 1",
            (version_id, cost_branch_key or "", cost_date))
        return row["id"] if row else None

    def insert_outbox(self, *, event_key: str, costing_id: int, material_code: str, effective_date: date,
                      payload: dict) -> int:
        outbox_id, _ = self._execute(
            "INSERT INTO recipe_outbox (event_key, event_type, recipe_costing_id, material_code, effective_date, "
            "payload_json) VALUES (%s, 'PUBLISH_MATERIAL_PRICE', %s, %s, %s, %s)",
            (event_key, costing_id, material_code, effective_date, json.dumps(payload, ensure_ascii=False)))
        return outbox_id

    def claim_outbox(self, *, limit: int, outbox_ids: list[int] | None = None) -> list[dict]:
        """Lock ready PENDING rows (or the given ids) and mark them PROCESSING; call inside a transaction."""
        conditions, params = ["status = 'PENDING'"], []
        if outbox_ids:
            conditions.append(f"id IN ({', '.join(['%s'] * len(outbox_ids))})")
            params += outbox_ids
        else:
            conditions.append("next_attempt_at <= UTC_TIMESTAMP(6)")
        rows = self._all(f"SELECT * FROM recipe_outbox WHERE {' AND '.join(conditions)} ORDER BY id "
                         "LIMIT %s FOR UPDATE SKIP LOCKED", [*params, limit])
        for row in rows:
            self._execute("UPDATE recipe_outbox SET status = 'PROCESSING', locked_at = UTC_TIMESTAMP(6), "
                          "attempts = attempts + 1 WHERE id = %s", (row["id"],))
            row["attempts"] += 1
        return rows

    def complete_outbox(self, outbox_id: int, note: str | None = None) -> None:
        self._execute("UPDATE recipe_outbox SET status = 'COMPLETED', locked_at = NULL, "
                      "processed_at = UTC_TIMESTAMP(6), last_error = %s WHERE id = %s", (note, outbox_id))

    def fail_outbox(self, outbox_id: int, error: str, *, retry_minutes: int | None) -> None:
        if retry_minutes is None:
            self._execute("UPDATE recipe_outbox SET status = 'FAILED', locked_at = NULL, last_error = %s "
                          "WHERE id = %s", (error[:2000], outbox_id))
        else:
            self._execute("UPDATE recipe_outbox SET status = 'PENDING', locked_at = NULL, last_error = %s, "
                          "next_attempt_at = UTC_TIMESTAMP(6) + INTERVAL %s MINUTE WHERE id = %s",
                          (error[:2000], retry_minutes, outbox_id))

    def reset_stale_outbox(self, minutes: int) -> int:
        """Return PROCESSING rows locked longer than `minutes` (crashed worker) to PENDING."""
        _, count = self._execute(
            "UPDATE recipe_outbox SET status = 'PENDING', locked_at = NULL "
            "WHERE status = 'PROCESSING' AND locked_at < UTC_TIMESTAMP(6) - INTERVAL %s MINUTE", (minutes,))
        return count
