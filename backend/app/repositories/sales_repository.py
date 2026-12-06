"""Read-only queries for the sales API; all client filters use SQL parameters."""

import calendar
from datetime import date


BILL_COLUMNS = (
    "bill_id", "branch_key", "bill_date", "openbill", "closebill", "customers",
    "table_no", "billtype", "total_sales", "discount", "service_charge",
    "net_sales", "sales_no_vat", "tax",
)


class SalesRepository:
    def __init__(self, client):
        self.client = client

    @staticmethod
    def _filters(start_date: date, end_date: date, branch_key: str | None) -> tuple[str, tuple]:
        clause = "bill_date BETWEEN %s AND %s"
        params = (start_date, end_date)
        if branch_key is not None:
            clause += " AND branch_key = %s"
            params += (branch_key,)
        return clause, params

    def list_branches(self) -> list[dict]:
        with self.client.get_cursor() as cursor:
            cursor.execute("SELECT branchkey AS branch_key, branch AS name, branch_thai AS name_thai FROM shopinfo ORDER BY branchkey")
            return cursor.fetchall()

    def list_bills(
        self, start_date: date, end_date: date, branch_key: str | None,
        page: int, page_size: int,
    ) -> tuple[list[dict], int]:
        clause, params = self._filters(start_date, end_date, branch_key)
        with self.client.get_cursor() as cursor:
            cursor.execute(f"SELECT COUNT(*) AS total FROM sales_bill WHERE {clause}", params)
            total = cursor.fetchone()["total"]
            cursor.execute(
                f"SELECT {', '.join(BILL_COLUMNS)} FROM sales_bill WHERE {clause} "
                "ORDER BY bill_date, branch_key, bill_id LIMIT %s OFFSET %s",
                params + (page_size, (page - 1) * page_size),
            )
            return cursor.fetchall(), total

    def get_bill(self, bill_id: str) -> dict | None:
        with self.client.get_cursor() as cursor:
            cursor.execute(
                f"SELECT {', '.join(BILL_COLUMNS)} FROM sales_bill WHERE bill_id = %s", (bill_id,),
            )
            bill = cursor.fetchone()
            if bill is None:
                return None
            cursor.execute(
                "SELECT product_no, product_code, product_name, unit_price, quantity, total_price, sale_time "
                "FROM sales_bill_product WHERE bill_id = %s ORDER BY product_no", (bill_id,),
            )
            bill["products"] = cursor.fetchall()
            cursor.execute(
                "SELECT discount_no, discount_name, amount_baht "
                "FROM sales_bill_discount WHERE bill_id = %s ORDER BY discount_no", (bill_id,),
            )
            bill["discounts"] = cursor.fetchall()
            cursor.execute(
                "SELECT p.payment_no, p.payment_type_id, t.name AS payment_type, "
                "p.payment_subtype_id, s.name AS payment_subtype, p.amount_baht "
                "FROM sales_bill_payment p "
                "JOIN payment_type t ON t.payment_type_id = p.payment_type_id "
                "LEFT JOIN payment_subtype s ON s.payment_type_id = p.payment_type_id "
                "AND s.payment_subtype_id = p.payment_subtype_id "
                "WHERE p.bill_id = %s ORDER BY p.payment_no", (bill_id,),
            )
            bill["payments"] = cursor.fetchall()
            return bill

    def sales_summary(
        self, start_date: date, end_date: date, branch_key: str | None,
        page: int, page_size: int,
    ) -> tuple[list[dict], int]:
        clause, params = self._filters(start_date, end_date, branch_key)
        sums = ", ".join(
            f"SUM({column}) AS {column}" for column in (
                "customers", "total_sales", "discount", "service_charge",
                "net_sales", "sales_no_vat", "tax",
            )
        )
        with self.client.get_cursor() as cursor:
            cursor.execute(
                f"SELECT COUNT(*) AS total FROM (SELECT bill_date, branch_key FROM sales_bill "
                f"WHERE {clause} GROUP BY bill_date, branch_key) AS daily_groups", params,
            )
            total = cursor.fetchone()["total"]
            cursor.execute(
                f"SELECT bill_date, branch_key, COUNT(*) AS bill_count, {sums} "
                f"FROM sales_bill WHERE {clause} GROUP BY bill_date, branch_key "
                "ORDER BY bill_date, branch_key LIMIT %s OFFSET %s",
                params + (page_size, (page - 1) * page_size),
            )
            return cursor.fetchall(), total

    def monthly_sales_summary(
        self, year: int, month: int | None, branch_key: str | None,
    ) -> list[dict]:
        start_month = month or 1
        end_month = month or 12
        start_date = date(year, start_month, 1)
        end_date = date(
            year,
            end_month,
            calendar.monthrange(year, end_month)[1],
        )
        conditions = ["bill_date BETWEEN %s AND %s"]
        params: tuple = (start_date, end_date)
        if branch_key is not None:
            conditions.append("sb.branch_key = %s")
            params += (branch_key,)

        query = f"""
            SELECT
                shop.branch,
                shop.branch_thai,
                sb.branch_key,
                YEAR(sb.bill_date) AS year,
                MONTH(sb.bill_date) AS month,
                sb.billtype AS billtype,
                COUNT(*) AS bill_count,
                SUM(sb.customers) AS customers,
                SUM(sb.total_sales) AS total_sales,
                SUM(sb.discount) AS discount,
                SUM(sb.service_charge) AS service_charge,
                SUM(sb.net_sales) AS net_sales,
                SUM(sb.sales_no_vat) AS sales_no_vat,
                SUM(sb.tax) AS tax
            FROM sales_bill AS sb
            JOIN shopinfo AS shop ON shop.branchkey = sb.branch_key
            WHERE {' AND '.join(conditions)}
            GROUP BY
                shop.branch,
                shop.branch_thai,
                sb.branch_key,
                YEAR(sb.bill_date),
                MONTH(sb.bill_date),
                sb.billtype
            ORDER BY year, month, billtype
        """
        with self.client.get_cursor() as cursor:
            cursor.execute(query, params)
            return cursor.fetchall()

    def sales_by_product_group(
        self,
        year: int,
        month: int | None = None,
        branch_key: str | None = None,
    ) -> list[dict]:
        conditions = ["YEAR(b.bill_date) = %s"]
        params: tuple = (year,)
        if month is not None:
            conditions.append("MONTH(b.bill_date) = %s")
            params += (month,)
        if branch_key is not None:
            conditions.append("b.branch_key = %s")
            params += (branch_key,)

        query = f"""
            WITH product_catalog AS (
                SELECT
                    snapshot.year,
                    snapshot.month,
                    product.product_code,
                    MIN(product.group_name) AS group_name,
                    MIN(product.department_name) AS department_name
                FROM product_monthly_snapshots AS snapshot
                JOIN JSON_TABLE(
                    snapshot.details,
                    '$[*]' COLUMNS (
                        product_code VARCHAR(100) PATH '$.product_code',
                        group_name VARCHAR(255) PATH '$.group_name',
                        department_name VARCHAR(255) PATH '$.department_name'
                    )
                ) AS product ON TRUE
                WHERE snapshot.year = %s
                  AND snapshot.month IN (11, 12)
                GROUP BY
                    snapshot.year, snapshot.month, product.product_code
            ),
            category_sales AS (
                SELECT
                    b.branch_key,
                    YEAR(b.bill_date) AS year,
                    MONTH(b.bill_date) AS month,
                    CASE
                        WHEN catalog.group_name IN ('Comment', 'Promotion', 'Food')
                            THEN 'Food'
                        WHEN catalog.group_name = 'Beverage'
                            THEN 'Beverage'
                        WHEN catalog.group_name = 'Dessert'
                            THEN 'Dessert'
                        ELSE 'etc'
                    END AS product_group,
                    SUM(p.total_price) AS gross_sales
                FROM sales_bill_product AS p
                JOIN sales_bill AS b ON b.bill_id = p.bill_id
                LEFT JOIN product_catalog AS catalog
                    ON catalog.year = YEAR(b.bill_date)
                    AND catalog.month = CASE
                        WHEN MONTH(b.bill_date) < 11 THEN 11
                        ELSE MONTH(b.bill_date)
                    END
                    AND BINARY catalog.product_code = BINARY p.product_code
                WHERE {' AND '.join(conditions)}
                GROUP BY
                    b.branch_key,
                    YEAR(b.bill_date),
                    MONTH(b.bill_date),
                    product_group
            ),
            monthly_discounts AS (
                SELECT
                    branch_key,
                    YEAR(bill_date) AS year,
                    MONTH(bill_date) AS month,
                    SUM(COALESCE(discount, 0)) AS discount
                FROM sales_bill
                WHERE YEAR(bill_date) = %s
                  {'AND MONTH(bill_date) = %s' if month is not None else ''}
                  {'AND branch_key = %s' if branch_key is not None else ''}
                GROUP BY branch_key, YEAR(bill_date), MONTH(bill_date)
            )
            SELECT
                shop.branch,
                shop.branch_thai,
                sales.year,
                sales.month,
                sales.product_group AS `group`,
                sales.gross_sales - CASE
                    WHEN sales.product_group = 'Food'
                        THEN COALESCE(discounts.discount, 0)
                    ELSE 0
                END AS totalsales
            FROM category_sales AS sales
            JOIN shopinfo AS shop ON shop.branchkey = sales.branch_key
            LEFT JOIN monthly_discounts AS discounts
                ON discounts.branch_key = sales.branch_key
                AND discounts.year = sales.year
                AND discounts.month = sales.month
            ORDER BY
                shop.branch,
                sales.year,
                sales.month,
                FIELD(
                    sales.product_group,
                    'Food', 'Beverage', 'Dessert', 'etc'
                )
        """
        discount_params: tuple = (year,)
        if month is not None:
            discount_params += (month,)
        if branch_key is not None:
            discount_params += (branch_key,)
        with self.client.get_cursor() as cursor:
            cursor.execute(query, (year,) + params + discount_params)
            return cursor.fetchall()
