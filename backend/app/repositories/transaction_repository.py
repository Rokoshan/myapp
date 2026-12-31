"""
MySQL Repository for Transaction Data
Handles all MySQL operations related to transactions and templates
"""
import sys
from pathlib import Path
root_dir = Path(__file__).resolve().parent.parent.parent.parent.parent
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))

from typing import List, Dict, Optional, Any
import logging
import calendar
import re
import datetime as dt
import json
import math
from decimal import Decimal, ROUND_HALF_UP
from time import perf_counter
import pandas as pd
from pandas.api import types as ptypes
from app.db import mysql_client
from app.repositories import document_overrides, sales_summary
logger = logging.getLogger(__name__)

class TransactionRepository:
    """Repository for handling transaction-related database operations"""

    def __init__(self):
        self.mysql_client = mysql_client
        
    @staticmethod
    def _validate_sql_identifier(identifier: str, label: str = "identifier") -> str:
        """Validate table/column names to avoid SQL injection in dynamic DDL."""
        if not isinstance(identifier, str) or not identifier.strip():
            raise ValueError(f"{label} ต้องเป็น string ที่ไม่ว่าง")

        normalized = identifier.strip()
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", normalized):
            raise ValueError(
                f"{label} '{identifier}' ไม่ถูกต้อง (อนุญาตเฉพาะ a-z, A-Z, 0-9, _)"
            )
        return normalized
        
    @staticmethod
    def _infer_mysql_column_type(series: pd.Series) -> str:
        """Infer a MySQL type from a pandas Series dtype and values."""
        if ptypes.is_integer_dtype(series):
            return "BIGINT"
        if ptypes.is_float_dtype(series):
            return "DOUBLE"
        if ptypes.is_bool_dtype(series):
            return "TINYINT(1)"
        if ptypes.is_datetime64_any_dtype(series):
            return "DATETIME"
        if ptypes.is_timedelta64_dtype(series):
            return "BIGINT"

        non_null = series.dropna()
        if non_null.empty:
            return "TEXT"

        max_length = int(non_null.astype(str).map(len).max())
        if max_length <= 255:
            return f"VARCHAR({max(1, max_length)})"
        if max_length <= 65535:
            return "TEXT"
        if max_length <= 16777215:
            return "MEDIUMTEXT"
        return "LONGTEXT"
    
    @staticmethod
    def _to_python_value(value: Any) -> Any:
        """Convert numpy/pandas scalar values into Python-native values for MySQL connector."""
        if value is None:
            return None

        if pd.isna(value):
            return None

        if isinstance(value, (pd.Timestamp, dt.datetime)):
            return value.to_pydatetime() if isinstance(value, pd.Timestamp) else value

        if isinstance(value, pd.Timedelta):
            return int(value.total_seconds())

        # numpy scalar types expose item() to convert into python native scalars
        if hasattr(value, "item") and callable(getattr(value, "item")):
            try:
                value = value.item()
            except Exception:
                pass

        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return None

        return value

    def _normalize_params_row(self, values: List[Any]) -> tuple:
        """Normalize a row/list of SQL params for cursor.execute/executemany."""
        return tuple(self._to_python_value(v) for v in values)
    
    def run_daily_sales_import(self, records: List[dict], run_id: Optional[str] = None) -> None:
        """
        Atomically upsert bills and replace their products, discounts and payments.
        Payment subtypes are numbered within their payment type.
        """
        if not records:
            logger.info("Sales DB import skipped run_id=%s reason=no_bills", run_id or '-')
            return
        
        started = perf_counter()
        first_bill = records[0]['billDetails']
        context = (
            f"run_id={run_id or '-'} branch={first_bill.get('branch_key')} "
            f"date={first_bill.get('bill_date')} bills={len(records)}"
        )
        stage = 'validation'
        current_bill_id = None
        logger.info("Sales DB import started %s", context)
        try:
            query, bill_rows, columns = self._prepare_sales_records([item['billDetails'] for item in records])
            discounts = []
            products = []
            payments = []
            bill_ids = [row[0] for row in bill_rows]
            if len(set(bill_ids)) != len(bill_ids):
                raise ValueError("Duplicate bill IDs in daily import")
            for record in records:
                bill = record['billDetails']
                bill_id = bill['bill_id']
                current_bill_id = bill_id
                for number, item in enumerate(bill.get('discount', []), 1):
                    discounts.append((
                        bill_id, number, self._require_name(item['discount_name'], 'discount_name'),
                        self._decimal_value(item['value'], 'discount'),
                    ))
                for number, product in enumerate(record['product'], 1):
                    if len(product) != 6:
                        raise ValueError(f"Invalid product row for bill {bill_id}")
                    code, name, price, quantity, total, sale_time = product
                    time_format = '%H:%M:%S' if sale_time.count(':') == 2 else '%H:%M'
                    dt.datetime.strptime(sale_time, time_format)
                    products.append((
                        bill_id, number, self._require_name(code, 'product_code'),
                        self._require_name(name, 'product_name'),
                        self._decimal_value(price, 'unit_price'),
                        self._decimal_value(quantity, 'quantity'),
                        self._decimal_value(total, 'total_price'), sale_time,
                    ))
                for number, payment in enumerate(bill.get('payment', []), 1):
                    subtype = payment['payment_subtype']
                    payments.append((
                        bill_id, number,
                        self._require_name(payment['payment_type'], 'payment_type'),
                        None if subtype is None else self._require_name(subtype, 'payment_subtype'),
                        self._decimal_value(payment['amount'], 'payment amount'),
                    ))

            logger.info(
                "Sales DB records validated %s products=%d discounts=%d payments=%d",
                context, len(products), len(discounts), len(payments),
            )
            stage = 'connect'
            current_bill_id = None
            with self.mysql_client.get_connection() as connection:
                cursor = None
                try:
                    stage = 'ensure_sales_summary'
                    sales_summary.ensure_tables(connection)
                    stage = 'begin_transaction'
                    # Avoid gap locks on empty child ranges during concurrent imports.
                    connection.start_transaction(isolation_level='READ COMMITTED')
                    cursor = connection.cursor(dictionary=True)
                    update = ', '.join(f'{column} = %s' for column in columns[1:])
                    for row in sorted(bill_rows, key=lambda row: row[0]):
                        stage = 'upsert_bill'
                        current_bill_id = row[0]
                        cursor.execute(query + " ON DUPLICATE KEY UPDATE bill_id = bill_id", row)
                        cursor.execute(
                            "SELECT branch_key, bill_date FROM sales_bill WHERE bill_id = %s FOR UPDATE",
                            (row[0],),
                        )
                        existing = cursor.fetchone()
                        bill_date = row[2].date() if isinstance(row[2], dt.datetime) else row[2]
                        if existing['branch_key'] != row[1] or existing['bill_date'] != bill_date:
                            raise ValueError(f"Bill ID {row[0]} belongs to a different branch or date")
                        cursor.execute(f"UPDATE sales_bill SET {update} WHERE bill_id = %s", row[1:] + (row[0],))
                        stage = 'replace_bill_details'
                        for table in ('sales_bill_product', 'sales_bill_discount', 'sales_bill_payment'):
                            cursor.execute(f"DELETE FROM {table} WHERE bill_id = %s", (row[0],))

                    current_bill_id = None
                    stage = 'delete_stale_bills'
                    # A re-scrape of a branch/day is authoritative: bills no longer in POS (voided) are removed.
                    for branch_key, bill_date in {
                        (row[1], row[2].date() if isinstance(row[2], dt.datetime) else row[2]) for row in bill_rows
                    }:
                        cursor.execute(
                            "SELECT bill_id FROM sales_bill WHERE branch_key = %s AND bill_date = %s",
                            (branch_key, bill_date),
                        )
                        stale = sorted({item['bill_id'] for item in cursor.fetchall()} - set(bill_ids))
                        if not stale:
                            continue
                        marks = ', '.join(['%s'] * len(stale))
                        for table in ('sales_bill_product', 'sales_bill_discount', 'sales_bill_payment', 'sales_bill'):
                            cursor.execute(f"DELETE FROM {table} WHERE bill_id IN ({marks})", tuple(stale))
                        logger.info("Sales DB stale bills removed %s bill_ids=%s", context, stale)

                    stage = 'insert_products'
                    if products:
                        cursor.executemany(
                            "INSERT INTO sales_bill_product "
                            "(bill_id, product_no, product_code, product_name, unit_price, quantity, total_price, sale_time) "
                            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)", products,
                        )
                    stage = 'insert_discounts'
                    if discounts:
                        cursor.executemany(
                            "INSERT INTO sales_bill_discount (bill_id, discount_no, discount_name, amount_baht) "
                            "VALUES (%s, %s, %s, %s)", discounts,
                        )
                    payment_rows = []
                    stage = 'resolve_payment_types'
                    for bill_id, number, name, subtype, amount in sorted(
                        payments, key=lambda payment: payment[2].casefold(),
                    ):
                        current_bill_id = bill_id
                        type_id, subtype_id = self._resolve_payment(cursor, name, subtype)
                        payment_rows.append((bill_id, number, type_id, subtype_id, amount))
                    stage = 'insert_payments'
                    current_bill_id = None
                    if payment_rows:
                        cursor.executemany(
                            "INSERT INTO sales_bill_payment "
                            "(bill_id, payment_no, payment_type_id, payment_subtype_id, amount_baht) "
                            "VALUES (%s, %s, %s, %s, %s)", payment_rows,
                        )
                    stage = 'refresh_sales_summary'
                    sales_summary.refresh_days(cursor, {
                        (row[1], row[2].date() if isinstance(row[2], dt.datetime) else row[2]) for row in bill_rows
                    })
                    stage = 'commit'
                    connection.commit()
                    logger.info(
                        "Sales DB import committed %s products=%d discounts=%d payments=%d elapsed_seconds=%.3f",
                        context, len(products), len(discounts), len(payment_rows), perf_counter() - started,
                    )
                except Exception:
                    connection.rollback()
                    logger.warning(
                        "Sales DB transaction rolled back %s stage=%s bill_id=%s elapsed_seconds=%.3f",
                        context, stage, current_bill_id, perf_counter() - started,
                    )
                    raise
                finally:
                    if cursor is not None:
                        cursor.close()
        except Exception:
            logger.exception(
                "Sales DB import failed %s stage=%s bill_id=%s elapsed_seconds=%.3f",
                context, stage, current_bill_id, perf_counter() - started,
            )
            raise

    def delete_voided_bills(self, branch_key: str, bill_date: dt.date, bill_ids: List[str],
                            run_id: Optional[str] = None) -> int:
        """Remove bills POS marks as voided; scoped to the branch/day so other bills are never touched."""
        if not bill_ids:
            return 0
        marks = ', '.join(['%s'] * len(bill_ids))
        scope = f"branch_key = %s AND bill_date = %s AND bill_id IN ({marks})"
        params = (branch_key, bill_date, *bill_ids)
        with self.mysql_client.get_connection() as connection:
            cursor = None
            try:
                sales_summary.ensure_tables(connection)
                connection.start_transaction(isolation_level='READ COMMITTED')
                cursor = connection.cursor(dictionary=True)
                cursor.execute(f"SELECT bill_id FROM sales_bill WHERE {scope}", params)
                found = sorted(row['bill_id'] for row in cursor.fetchall())
                if found:
                    found_marks = ', '.join(['%s'] * len(found))
                    for table in ('sales_bill_product', 'sales_bill_discount', 'sales_bill_payment', 'sales_bill'):
                        cursor.execute(f"DELETE FROM {table} WHERE bill_id IN ({found_marks})", tuple(found))
                    sales_summary.refresh_days(cursor, {(branch_key, bill_date)})
                connection.commit()
            except Exception:
                connection.rollback()
                logger.exception("Sales DB voided bill removal failed run_id=%s branch=%s date=%s",
                                 run_id or '-', branch_key, bill_date)
                raise
            finally:
                if cursor is not None:
                    cursor.close()
        logger.info("Sales DB voided bills removed run_id=%s branch=%s date=%s voided=%d removed=%s",
                    run_id or '-', branch_key, bill_date, len(bill_ids), found)
        return len(found)

    def upsert_product_monthly_snapshot(
        self,
        product_info_key: str,
        year: int,
        month: int,
        details: List[dict],
    ) -> None:
        key = self._require_name(product_info_key, 'product_info_key')
        if len(key) > 100:
            raise ValueError('product_info_key must not exceed 100 characters')
        if not isinstance(year, int) or not 1 <= year <= 65535:
            raise ValueError(f'Invalid snapshot year: {year}')
        if not isinstance(month, int) or not 1 <= month <= 12:
            raise ValueError(f'Invalid snapshot month: {month}')
        if not isinstance(details, list) or any(
            not isinstance(detail, dict) for detail in details
        ):
            raise ValueError('details must be a list of objects')

        payload = json.dumps(
            details,
            ensure_ascii=False,
            allow_nan=False,
            separators=(',', ':'),
        )
        query = (
            "INSERT INTO product_monthly_snapshots "
            "(product_info_key, year, month, details) "
            "VALUES (%s, %s, %s, %s) "
            "ON DUPLICATE KEY UPDATE details = VALUES(details)"
        )
        started = perf_counter()
        try:
            with self.mysql_client.get_cursor() as cursor:
                cursor.execute(query, (key, year, month, payload))
        except Exception:
            logger.exception(
                "Product snapshot DB import failed product_info_key=%s "
                "year=%d month=%d products=%d",
                key, year, month, len(details),
            )
            raise
        logger.info(
            "Product snapshot DB import completed product_info_key=%s "
            "year=%d month=%d products=%d elapsed_seconds=%.3f",
            key, year, month, len(details), perf_counter() - started,
        )

    @staticmethod
    def _require_name(value: str, label: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{label} must be a non-empty string")
        return value.strip()

    def run_document_transactions_import(
        self, payloads: List[dict], month: int, year: int,
        run_id: Optional[str] = None,
    ) -> None:
        """Validate all report groups, then atomically replace only the requested month.

        Headers document_group/create_by/approve_by map to the schema names.
        document_group 'Group::Dept' is split into material_group and material_dept.
        line_no starts at 1 per document and preserves report row order.
        Empty successful reports clear the month; malformed reports never do.
        """
        started = perf_counter()
        context = f"run_id={run_id or '-'} month={month} year={year}"
        stage = 'validation'
        logger.info("Document transactions DB import started %s", context)
        try:
            if type(month) is not int or not 1 <= month <= 12:
                raise ValueError("month must be an integer between 1 and 12")
            if type(year) is not int or not 1 <= year <= 9999:
                raise ValueError("year must be a Gregorian year between 1 and 9999")
            start_date = dt.date(year, month, 1)
            end_date = dt.date(year, month, calendar.monthrange(year, month)[1])
            if not isinstance(payloads, list) or not payloads:
                raise ValueError("payloads must be a non-empty list of report objects")
            columns = (
                'document_no', 'line_no', 'document_date', 'invoice_ref',
                'document_type', 'material_group', 'material_dept', 'material_code', 'material_name',
                'material_unit', 'qty', 'material_cost', 'total_cost', 'remark',
                'from_branch', 'branch', 'created_by', 'approved_by',
            )
            aliases = {
                'document_group': 'material_group',
                'create_by': 'created_by', 'approve_by': 'approved_by',
            }
            lengths = {
                'document_no': 25, 'invoice_ref': 100, 'document_type': 50,
                'material_group': 255, 'material_dept': 255,
                'material_code': 15, 'material_name': 255,
                'material_unit': 25, 'remark': 255, 'from_branch': 25,
                'branch': 25, 'created_by': 50, 'approved_by': 50,
            }
            nullable = {'remark', 'from_branch', 'created_by', 'approved_by', 'material_dept'}
            required = set(columns) - nullable - {'line_no'}
            rows = []
            line_numbers = {}
            document_dates = {}
            for group_number, payload in enumerate(payloads, 1):
                if not isinstance(payload, dict):
                    raise ValueError(f"Invalid report object at group {group_number}")
                header, data = payload.get('header'), payload.get('dataRows')
                if not isinstance(header, list) or not all(isinstance(key, str) for key in header):
                    raise ValueError(f"Invalid header at group {group_number}")
                header = [aliases.get(key, key) for key in header]
                if len(set(header)) != len(header):
                    raise ValueError(f"Duplicate headers at group {group_number}")
                if required - set(header):
                    raise ValueError(f"Missing headers at group {group_number}: {sorted(required - set(header))}")
                if not isinstance(data, list):
                    raise ValueError(f"Invalid dataRows at group {group_number}")
                for row_number, values in enumerate(data, 1):
                    label = f"group={group_number} row={row_number}"
                    if not isinstance(values, (list, tuple)) or len(values) != len(header):
                        size = len(values) if isinstance(values, (list, tuple)) else type(values).__name__
                        raise ValueError(
                            f"Row length does not match header: {label} "
                            f"header_columns={len(header)} row_columns={size} header={header}"
                        )
                    record = dict(zip(header, values))
                    if isinstance(record['material_group'], str):
                        group, _, dept = record['material_group'].partition('::')
                        record['material_group'], record['material_dept'] = group, dept
                    record['document_date'] = self._document_date(record['document_date'])
                    if not start_date <= record['document_date'] <= end_date:
                        raise ValueError(f"Document date outside requested month: {label}")
                    for key, limit in lengths.items():
                        value = record.get(key)
                        if key in nullable and (value is None or value == ''):
                            record[key] = None
                            continue
                        if not isinstance(value, str) or len(value.strip()) > limit:
                            raise ValueError(f"Invalid {key} (maximum {limit} characters): {label}")
                        record[key] = value.strip()
                        if key in {'document_no', 'material_code', 'branch'} and not record[key]:
                            raise ValueError(f"Empty {key}: {label}")
                    for key, scale in (('qty', 3), ('material_cost', 2), ('total_cost', 2)):
                        raw = record[key]
                        try:
                            amount = self._report_amount(raw)
                        except (ArithmeticError, ValueError) as exc:
                            raise ValueError(f"Invalid {key} value {raw!r}: {label}") from exc
                        if abs(amount) >= Decimal(10) ** (15 - scale):
                            raise ValueError(f"{key} exceeds DECIMAL(15,{scale}): {label}")
                        if amount != amount.quantize(Decimal(10) ** -scale):
                            raise ValueError(f"{key} has more than {scale} decimal places: {label}")
                        record[key] = amount
                    number = record['document_no']
                    if number in document_dates and document_dates[number] != record['document_date']:
                        raise ValueError(f"Inconsistent date for document {number}")
                    document_dates[number] = record['document_date']
                    line_numbers[number] = line_numbers.get(number, 0) + 1
                    record['line_no'] = line_numbers[number]
                    rows.append(tuple(record.get(key) for key in columns))
            logger.info(
                "Document transactions DB validated %s documents=%d rows=%d",
                context, len(line_numbers), len(rows),
            )
            stage = 'connect'
            with self.mysql_client.get_connection() as connection:
                cursor = None
                try:
                    stage = 'begin_transaction'
                    connection.start_transaction()
                    cursor = connection.cursor()
                    stage = 'delete_month'
                    cursor.execute(
                        "DELETE FROM document_transactions WHERE document_date BETWEEN %s AND %s",
                        (start_date, end_date),
                    )
                    stage = 'insert_rows'
                    if rows:
                        cursor.executemany(
                            f"INSERT INTO document_transactions ({', '.join(columns)}) "
                            f"VALUES ({', '.join(['%s'] * len(columns))})", rows,
                        )
                    stage = 'commit'
                    connection.commit()
                except Exception:
                    connection.rollback()
                    logger.warning("Document transactions DB rolled back %s stage=%s", context, stage)
                    raise
                finally:
                    if cursor is not None:
                        cursor.close()
            logger.info(
                "Document transactions DB committed %s documents=%d rows=%d elapsed_seconds=%.3f",
                context, len(line_numbers), len(rows), perf_counter() - started,
            )
        except Exception:
            logger.exception(
                "Document transactions DB import failed %s stage=%s elapsed_seconds=%.3f",
                context, stage, perf_counter() - started,
            )
            raise

    DOCUMENT_COLUMNS_V2 = (
        'document_no', 'line_no', 'document_date', 'invoice_ref', 'document_ref',
        'document_type', 'material_code', 'material_name', 'material_unit', 'qty',
        'material_cost', 'discount', 'vat', 'remark', 'from_branch', 'branch',
    )
    # Order of each dataTable row produced by the V2 scraper (detail page columns 1-7).
    DOCUMENT_LINE_FIELDS_V2 = (
        'material_code', 'material_name', 'qty', 'material_cost', 'material_unit', 'discount', 'vat',
    )
    CARRY_FORWARD_DOCUMENT_TYPE = 'ใบยกยอดสินค้า'
    CENTRAL_KITCHEN_BRANCH = 'Central Kitchen'

    def _filter_carry_forward_rows(self, cursor, rows: list, start_date: dt.date, context: str) -> list:
        """Keep carry-forward lines only for materials in the previous month's ending_template.

        Central Kitchen documents use the 'ck' template, other branches the 'branch' template.
        Fails when a needed department has no template in the previous month.
        """
        columns = self.DOCUMENT_COLUMNS_V2
        type_i, code_i, branch_i = (columns.index(k) for k in ('document_type', 'material_code', 'branch'))

        def department(row):
            return 'ck' if row[branch_i] == self.CENTRAL_KITCHEN_BRANCH else 'branch'

        carry_forward = [row for row in rows if row[type_i] == self.CARRY_FORWARD_DOCUMENT_TYPE]
        if not carry_forward:
            return rows
        template_start = (start_date - dt.timedelta(days=1)).replace(day=1)
        cursor.execute(
            "SELECT department_template, material_code FROM ending_template "
            "WHERE template_date >= %s AND template_date < %s",
            (template_start, start_date),
        )
        templates: Dict[str, set] = {}
        for template_department, code in cursor.fetchall():
            templates.setdefault(template_department, set()).add(code)
        missing = sorted({department(row) for row in carry_forward} - templates.keys())
        if missing:
            raise ValueError(
                f"ending_template {template_start:%Y-%m} has no department_template {missing}; "
                f"cannot filter {self.CARRY_FORWARD_DOCUMENT_TYPE} of {start_date:%Y-%m}. "
                "Import the previous month's ending_template first."
            )
        kept = [
            row for row in rows
            if row[type_i] != self.CARRY_FORWARD_DOCUMENT_TYPE or row[code_i] in templates[department(row)]
        ]
        removed = len(rows) - len(kept)
        logger.info(
            "Document transactions V2 carry-forward lines filtered by ending_template %s template_month=%s "
            "kept=%d removed=%d",
            context, f"{template_start:%Y-%m}", len(carry_forward) - removed, removed,
        )
        return kept

    def _skip_locked_documents(self, cursor, rows: list, context: str) -> list:
        """Drop POS rows of documents locked by an admin edit; log locked documents whose POS lines changed
        since the edit (compared with the POS lines stored at the first edit)."""
        cursor.execute("SELECT document_no, original_json FROM document_overrides")
        locked = dict(cursor.fetchall())
        if not locked:
            return rows
        columns = self.DOCUMENT_COLUMNS_V2
        no_i = columns.index('document_no')
        pos_lines: Dict[str, list] = {}
        kept = []
        for row in rows:
            if row[no_i] in locked:
                pos_lines.setdefault(row[no_i], []).append(dict(zip(columns, row)))
            else:
                kept.append(row)
        changed = sorted(
            number for number, lines in pos_lines.items()
            if document_overrides.line_signature(lines)
            != document_overrides.line_signature(locked[number])
        )
        logger.info(
            "Document transactions V2 locked documents kept %s documents=%d skipped_rows=%d",
            context, len(pos_lines), len(rows) - len(kept),
        )
        if changed:
            logger.warning(
                "Document transactions V2 POS changed locked documents %s count=%d documents=%s",
                context, len(changed), ",".join(changed[:50]),
            )
        return kept

    @staticmethod
    def _document_text(value: Any, key: str, limit: int, required: bool, label: str) -> Optional[str]:
        """Trim text; '' and '-' (the report's empty marker) become NULL or fail when required."""
        if value is None:
            text = ''
        elif isinstance(value, str):
            text = re.sub(r'\s+', ' ', value).strip()
        else:
            raise ValueError(f"Invalid {key} (expected text): {label}")
        if text in {'', '-'}:
            if required:
                raise ValueError(f"Missing {key}: {label}")
            return None
        if len(text) > limit:
            raise ValueError(f"{key} exceeds {limit} characters ({len(text)}): {label}")
        return text

    def _document_amount(
        self, value: Any, key: str, scale: int, required: bool, label: str,
        rounded: Optional[dict] = None,
    ) -> Optional[Decimal]:
        """Parse an amount and round half-up to the column scale, counting rounded values per key."""
        if not required and (value is None or (isinstance(value, str) and value.strip() in {'', '-'})):
            return None
        try:
            amount = self._report_amount(value)
        except (ArithmeticError, ValueError) as exc:
            raise ValueError(f"Invalid {key} value {value!r}: {label}") from exc
        result = amount.quantize(Decimal(10) ** -scale, rounding=ROUND_HALF_UP)
        if result != amount and rounded is not None:
            rounded[key] = rounded.get(key, 0) + 1
        if abs(result) >= Decimal(10) ** (15 - scale):
            raise ValueError(f"{key} value {value!r} exceeds DECIMAL(15,{scale}): {label}")
        return result

    def run_document_transactions_import_v2(
        self, documents: List[dict], month: int, year: int,
        run_id: Optional[str] = None, batch_size: int = 5000,
    ) -> None:
        """Validate every scraped document, then atomically replace only the requested month.

        Each item is {'index', 'url', 'data': {document header fields..., 'dataTable': [[...], ...]}}.
        dataTable rows follow DOCUMENT_LINE_FIELDS_V2; line_no is the row position (1-based).
        Amounts are rounded half-up to the column scale (e.g. VAT 490.6542 -> 490.65); text that
        would need truncation or invalid values fail the whole import before the database is touched.
        Carry-forward (ใบยกยอดสินค้า) lines whose material is not in the previous month's
        ending_template are dropped; a missing template fails the import without changes.
        Documents locked by an admin edit (document_overrides) are kept as edited: their rows are
        neither deleted nor replaced, and POS changes to them are only logged.
        """
        started = perf_counter()
        context = f"run_id={run_id or '-'} month={month} year={year}"
        stage = 'validation'
        logger.info("Document transactions V2 DB import started %s documents=%d", context, len(documents or []))
        try:
            if type(month) is not int or not 1 <= month <= 12:
                raise ValueError("month must be an integer between 1 and 12")
            if type(year) is not int or not 1 <= year <= 9999:
                raise ValueError("year must be a Gregorian year between 1 and 9999")
            if not isinstance(documents, list):
                raise ValueError("documents must be a list")
            start_date = dt.date(year, month, 1)
            end_date = dt.date(year, month, calendar.monthrange(year, month)[1])
            header_fields = (
                # key, max length, required
                ('document_no', 25, True), ('document_type', 50, True),
                ('invoice_ref', 25, False), ('document_ref', 25, False),
                ('remark', 255, False), ('from_branch', 25, False), ('branch', 25, True),
            )
            line_fields = {
                'material_code': (15, True), 'material_name': (255, True), 'material_unit': (25, True),
            }
            amounts = {'qty': (3, True), 'material_cost': (2, True), 'discount': (2, False), 'vat': (2, False)}
            rows = []
            seen_documents = {}
            empty_documents = 0
            rounded = {}
            for position, item in enumerate(documents, 1):
                source = item.get('url') if isinstance(item, dict) else None
                doc_label = f"document={position} url={source or '-'}"
                data = item.get('data') if isinstance(item, dict) else None
                if not isinstance(data, dict):
                    raise ValueError(f"Missing document data: {doc_label}")
                header = {
                    key: self._document_text(data.get(key), key, limit, required, doc_label)
                    for key, limit, required in header_fields
                }
                number = header['document_no']
                doc_label = f"document_no={number} url={source or '-'}"
                if number in seen_documents:
                    raise ValueError(f"Duplicate document_no (also {seen_documents[number]}): {doc_label}")
                seen_documents[number] = source or '-'
                try:
                    header['document_date'] = self._document_date(data.get('document_date'))
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"Invalid document_date {data.get('document_date')!r}: {doc_label}") from exc
                if not start_date <= header['document_date'] <= end_date:
                    raise ValueError(f"document_date {header['document_date']} outside requested month: {doc_label}")
                lines = data.get('dataTable')
                if not isinstance(lines, list):
                    raise ValueError(f"Invalid dataTable: {doc_label}")
                if not lines:
                    empty_documents += 1
                for line_no, values in enumerate(lines, 1):
                    label = f"{doc_label} line_no={line_no}"
                    if not isinstance(values, (list, tuple)) or len(values) != len(self.DOCUMENT_LINE_FIELDS_V2):
                        size = len(values) if isinstance(values, (list, tuple)) else type(values).__name__
                        raise ValueError(
                            f"dataTable row must have {len(self.DOCUMENT_LINE_FIELDS_V2)} columns "
                            f"{list(self.DOCUMENT_LINE_FIELDS_V2)}, got {size}: {label}"
                        )
                    raw = dict(zip(self.DOCUMENT_LINE_FIELDS_V2, values))
                    record = dict(header, line_no=line_no)
                    for key, (limit, required) in line_fields.items():
                        record[key] = self._document_text(raw[key], key, limit, required, label)
                    for key, (scale, required) in amounts.items():
                        record[key] = self._document_amount(raw[key], key, scale, required, label, rounded)
                    rows.append(tuple(record[key] for key in self.DOCUMENT_COLUMNS_V2))
            if empty_documents:
                logger.warning(
                    "Document transactions V2 documents without lines %s count=%d", context, empty_documents,
                )
            if rounded:
                logger.info(
                    "Document transactions V2 values rounded half-up to column scale %s counts=%s",
                    context, rounded,
                )
            logger.info(
                "Document transactions V2 DB validated %s documents=%d rows=%d",
                context, len(seen_documents), len(rows),
            )
            stage = 'connect'
            with self.mysql_client.get_connection() as connection:
                cursor = None
                try:
                    stage = 'ensure_document_overrides'
                    document_overrides.ensure_tables(connection)
                    stage = 'begin_transaction'
                    connection.start_transaction()
                    cursor = connection.cursor()
                    stage = 'filter_carry_forward'
                    rows = self._filter_carry_forward_rows(cursor, rows, start_date, context)
                    stage = 'skip_locked_documents'
                    rows = self._skip_locked_documents(cursor, rows, context)
                    stage = 'delete_month'
                    cursor.execute(
                        "DELETE FROM document_transactions WHERE document_date BETWEEN %s AND %s AND "
                        + document_overrides.UNLOCKED_SQL,
                        (start_date, end_date),
                    )
                    deleted = cursor.rowcount
                    stage = 'insert_rows'
                    insert_sql = (
                        f"INSERT INTO document_transactions ({', '.join(self.DOCUMENT_COLUMNS_V2)}) "
                        f"VALUES ({', '.join(['%s'] * len(self.DOCUMENT_COLUMNS_V2))})"
                    )
                    for offset in range(0, len(rows), batch_size):
                        cursor.executemany(insert_sql, rows[offset:offset + batch_size])
                        logger.debug(
                            "Document transactions V2 DB batch inserted %s rows=%d/%d",
                            context, min(offset + batch_size, len(rows)), len(rows),
                        )
                    stage = 'commit'
                    connection.commit()
                except Exception:
                    connection.rollback()
                    logger.warning("Document transactions V2 DB rolled back %s stage=%s", context, stage)
                    raise
                finally:
                    if cursor is not None:
                        cursor.close()
            logger.info(
                "Document transactions V2 DB committed %s deleted_rows=%s documents=%d rows=%d "
                "elapsed_seconds=%.3f",
                context, deleted, len(seen_documents), len(rows), perf_counter() - started,
            )
        except Exception:
            logger.exception(
                "Document transactions V2 DB import failed %s stage=%s elapsed_seconds=%.3f",
                context, stage, perf_counter() - started,
            )
            raise

    WEEKLY_ORDER_COLUMNS = (
        'document_no', 'line_no', 'branch', 'order_date', 'delivery_date',
        'material_code', 'material_name', 'material_unit', 'qty',
    )

    def run_weekly_orders_import(self, documents: List[dict], run_id: Optional[str] = None) -> None:
        """Validate every order, then atomically replace the lines of those documents in weekly_orders.

        Each item is {'order_branch', 'document_no', 'order_date', 'delivery_date',
        'payload': [[line_no, material_code, material_name, qty, unit], ...]}.
        Items sharing a document_no are merged into one document; only exact duplicate rows are dropped.
        line_no is renumbered 1..n per document (ordered by POS line, then appearance) because
        merged payloads can repeat a POS line number while the table key is (document_no, line_no).
        Re-running replaces a document's lines, so lines removed in the POS are removed here too.
        """
        started = perf_counter()
        context = f"run_id={run_id or '-'}"
        stage = 'validation'
        logger.info("Weekly orders DB import started %s documents=%d", context, len(documents or []))
        try:
            if not isinstance(documents, list):
                raise ValueError("documents must be a list")
            merged = {}
            for document in documents:
                label = f"document_no={document.get('document_no')}"
                number = self._document_text(document.get('document_no'), 'document_no', 25, True, label)
                header = [self._document_text(document.get('order_branch'), 'branch', 25, True, label)]
                for key in ('order_date', 'delivery_date'):
                    value = document.get(key)
                    if not isinstance(value, dt.date) or isinstance(value, dt.datetime):
                        raise ValueError(f"Invalid {key} {value!r}: {label}")
                    header.append(value)
                header = tuple(header)
                entry = merged.setdefault(number, {'header': header, 'lines': {}})
                if entry['header'] != header:
                    raise ValueError(
                        f"Conflicting branch/order_date/delivery_date {entry['header']!r} vs {header!r}: {label}"
                    )
                payload = document.get('payload')
                if not isinstance(payload, list):
                    raise ValueError(f"Invalid payload: {label}")
                for values in payload:
                    if not isinstance(values, (list, tuple)) or len(values) != 5:
                        raise ValueError(f"payload row must have 5 columns, got {values!r}: {label}")
                    line_no, code, name, qty, unit = values
                    try:
                        line_no = int(str(line_no).strip())
                    except ValueError as exc:
                        raise ValueError(f"Invalid line_no {line_no!r}: {label}") from exc
                    line_label = f"{label} line_no={line_no}"
                    if line_no < 1:
                        raise ValueError(f"Invalid line_no: {line_label}")
                    line = (
                        line_no,
                        self._document_text(code, 'material_code', 15, True, line_label),
                        self._document_text(name, 'material_name', 255, True, line_label),
                        self._document_text(unit, 'material_unit', 25, True, line_label),
                        self._document_amount(qty, 'qty', 3, True, line_label),
                    )
                    if line in entry['lines']:
                        logger.warning(
                            "Weekly orders duplicate line skipped %s %s material_code=%s",
                            context, line_label, line[1],
                        )
                        continue
                    entry['lines'][line] = len(entry['lines'])
            rows = []
            for number, entry in merged.items():
                branch, order_date, delivery_date = entry['header']
                ordered = sorted(entry['lines'], key=lambda line: (line[0], entry['lines'][line]))
                for new_line_no, (_, code, name, unit, qty) in enumerate(ordered, start=1):
                    rows.append((number, new_line_no, branch, order_date, delivery_date, code, name, unit, qty))
            seen_documents = list(merged)
            if not seen_documents:
                logger.info("Weekly orders DB import skipped %s reason=no_documents", context)
                return
            stage = 'connect'
            with self.mysql_client.get_connection() as connection:
                cursor = None
                try:
                    stage = 'begin_transaction'
                    connection.start_transaction()
                    cursor = connection.cursor()
                    stage = 'delete_documents'
                    cursor.execute(
                        f"DELETE FROM weekly_orders WHERE document_no IN ({', '.join(['%s'] * len(seen_documents))})",
                        tuple(seen_documents),
                    )
                    deleted = cursor.rowcount
                    if rows:
                        stage = 'insert_rows'
                        cursor.executemany(
                            f"INSERT INTO weekly_orders ({', '.join(self.WEEKLY_ORDER_COLUMNS)}) "
                            f"VALUES ({', '.join(['%s'] * len(self.WEEKLY_ORDER_COLUMNS))})",
                            rows,
                        )
                    stage = 'commit'
                    connection.commit()
                except Exception:
                    connection.rollback()
                    logger.warning("Weekly orders DB rolled back %s stage=%s", context, stage)
                    raise
                finally:
                    if cursor is not None:
                        cursor.close()
            logger.info(
                "Weekly orders DB committed %s deleted_rows=%s documents=%d rows=%d elapsed_seconds=%.3f",
                context, deleted, len(seen_documents), len(rows), perf_counter() - started,
            )
        except Exception:
            logger.exception(
                "Weekly orders DB import failed %s stage=%s elapsed_seconds=%.3f",
                context, stage, perf_counter() - started,
            )
            raise

    @staticmethod
    def _document_date(value: Any) -> dt.date:
        if isinstance(value, dt.datetime):
            return value.date()
        if isinstance(value, dt.date):
            return value
        if not isinstance(value, str):
            raise ValueError("document_date must be a date or a date string")
        value = value.strip()
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
            return dt.date.fromisoformat(value)
        months = (
            'มกราคม', 'กุมภาพันธ์', 'มีนาคม', 'เมษายน', 'พฤษภาคม', 'มิถุนายน',
            'กรกฎาคม', 'สิงหาคม', 'กันยายน', 'ตุลาคม', 'พฤศจิกายน', 'ธันวาคม',
        )
        parts = value.split()
        if len(parts) != 3 or parts[1] not in months:
            raise ValueError(f"Invalid document_date: {value}")
        return dt.date(int(parts[2]) - 543, months.index(parts[1]) + 1, int(parts[0]))

    @classmethod
    def _report_amount(cls, value: Any) -> Decimal:
        """Parse report numbers such as '1,234.50' and '(12.00)' (negative).

        Blank, '-' and None are rejected because their meaning in the report is unconfirmed.
        """
        if value is None:
            raise ValueError("missing amount")
        if not isinstance(value, str):
            return cls._decimal_value(value, 'amount')
        text = re.sub(r'[\s,\u00a0]', '', value)
        if text in {'', '-'}:
            raise ValueError("missing amount")
        negative = text.startswith('(') and text.endswith(')')
        amount = cls._decimal_value(text[1:-1] if negative else text, 'amount')
        return -amount if negative else amount

    @staticmethod
    def _decimal_value(value: Any, label: str) -> Decimal:
        amount = Decimal(str(value))
        if not amount.is_finite():
            raise ValueError(f"Invalid {label}")
        return amount

    def _resolve_payment(self, cursor, name: str, subtype: Optional[str]) -> tuple[int, Optional[int]]:
        cursor.execute(
            "INSERT INTO payment_type (name, isactive) VALUES (%s, 1) "
            "ON DUPLICATE KEY UPDATE payment_type_id = payment_type_id", (name,),
        )
        # Lock the parent before allocating subtype IDs to serialize concurrent imports.
        cursor.execute(
            "SELECT payment_type_id, isactive FROM payment_type WHERE name = %s FOR UPDATE", (name,),
        )
        payment_type = cursor.fetchone()
        if not payment_type['isactive']:
            raise ValueError(f"Inactive payment type: {name}")
        type_id = payment_type['payment_type_id']
        logger.debug("Payment type resolved payment_type_id=%s", type_id)
        if subtype is None:
            return type_id, None
        cursor.execute(
            "SELECT payment_subtype_id, isactive FROM payment_subtype "
            "WHERE payment_type_id = %s AND name = %s FOR UPDATE", (type_id, subtype),
        )
        payment_subtype = cursor.fetchone()
        if payment_subtype:
            if not payment_subtype['isactive']:
                raise ValueError(f"Inactive payment subtype: {name}/{subtype}")
            return type_id, payment_subtype['payment_subtype_id']
        cursor.execute(
            "SELECT payment_subtype_id FROM payment_subtype WHERE payment_type_id = %s "
            "ORDER BY payment_subtype_id DESC LIMIT 1 FOR UPDATE", (type_id,),
        )
        last_subtype = cursor.fetchone()
        subtype_id = last_subtype['payment_subtype_id'] + 1 if last_subtype else 1
        cursor.execute(
            "INSERT INTO payment_subtype (payment_type_id, payment_subtype_id, name, isactive) "
            "VALUES (%s, %s, %s, 1)", (type_id, subtype_id, subtype),
        )
        logger.debug("Payment subtype created in transaction payment_type_id=%s payment_subtype_id=%s", type_id, subtype_id)
        return type_id, subtype_id
    
    def insert_sales_records(self, records: List[dict]) -> None:
        """
        Insert multiple sales records into the database.
        
        Args:
            records: List of sales record dictionaries
        """

        try:
            if not records:
                return
            query, values, _ = self._prepare_sales_records(records)
            with self.mysql_client.get_cursor() as cursor:
                cursor.executemany(query, values)
                logger.debug(f"Inserted {len(records)} sales records")
        except Exception as e:
            logger.error(f"Error inserting sales records: {e}")
            raise

    def _prepare_sales_records(self, records: List[dict]) -> tuple[str, list[tuple], tuple[str, ...]]:
        columns = (
            'bill_id', 'branch_key', 'bill_date', 'openbill', 'closebill',
            'customers', 'table_no', 'billtype', 'total_sales', 'discount',
            'service_charge', 'net_sales', 'sales_no_vat', 'tax',
        )
        required = (
            'bill_id', 'branch_key', 'bill_date', 'openbill',
            'closebill', 'customers', 'billtype',
        )
        query = (
            f"INSERT INTO sales_bill ({', '.join(columns)}) "
            f"VALUES ({', '.join(['%s'] * len(columns))})"
        )
        values = []
        for record in records:
            missing = [key for key in required if record.get(key) is None]
            if missing:
                raise ValueError(
                    f"Missing sales bill fields for {record.get('bill_id')}: "
                    f"{', '.join(missing)}"
                )
            discount = Decimal('0')
            for item in record.get('discount', []):
                discount += self._decimal_value(item['value'], 'discount')
            row = [
                discount if column == 'discount' else record.get(column)
                for column in columns
            ]
            values.append(self._normalize_params_row(row))
        return query, values, columns
    
    def execute_custom_query(self, query: str, params: Optional[tuple] = None, to_df: bool = True) -> pd.DataFrame | list:
        """
        Execute custom SQL query
        
        Args:
            query: SQL query string
            params: Query parameters (optional)
            to_df: Whether to return results as a DataFrame (default True)
            
        Returns:
            DataFrame of results if to_df is True, otherwise list of results
        """
            
        try:
            with self.mysql_client.get_cursor() as cursor:
                cursor.execute(query, params or ())
                results = cursor.fetchall()
                
                if to_df:
                    df = pd.DataFrame(results)
                    logger.debug(f"Executed custom query, returned {len(df)} rows")
                    return df
                else:
                    logger.debug(f"Executed custom query, returned {len(results)} rows")
                    return results
                
        except  Exception as e:
            logger.error(f"Error executing custom query: {e}")
            raise
        
    def get_sales_by_month(self, month: int, year: int) -> pd.DataFrame:
        start_date = dt.date(year, month, 1)
        end_date = dt.date(year + 1 if month == 12 else year, month + 1 if month != 12 else 1, 1) - dt.timedelta(days=1)
        query = """
            SELECT *
            FROM sales_bill sb
            WHERE sb.bill_date BETWEEN %s AND %s
        """
        return self.execute_custom_query(query, params=(start_date, end_date))