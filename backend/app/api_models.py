"""Public JSON contracts: exact decimals are strings; dates/times use ISO format."""

from datetime import date, time, timedelta
from decimal import Decimal
from typing import Annotated, Generic, TypeVar

from pydantic import BaseModel, BeforeValidator, Field


def mysql_time(value):
    # mysql-connector returns TIME as timedelta, including for time-of-day columns.
    if isinstance(value, timedelta):
        seconds = value.total_seconds()
        if seconds < 0 or seconds >= 86400:
            raise ValueError("Expected a time of day between 00:00:00 and 23:59:59")
        return time(
            int(seconds // 3600), int(seconds % 3600 // 60), int(seconds % 60),
            value.microseconds,
        )
    return value


TimeOfDay = Annotated[time, BeforeValidator(mysql_time)]


class Branch(BaseModel):
    branch_key: str
    name: str


class Bill(BaseModel):
    bill_id: str
    branch_key: str
    bill_date: date
    openbill: TimeOfDay
    closebill: TimeOfDay
    customers: int
    table_no: str | None
    billtype: str
    total_sales: Decimal | None
    discount: Decimal | None
    service_charge: Decimal | None
    net_sales: Decimal | None
    sales_no_vat: Decimal | None
    tax: Decimal | None


class Product(BaseModel):
    product_no: int
    product_code: str
    product_name: str
    unit_price: Decimal
    quantity: Decimal
    total_price: Decimal
    sale_time: TimeOfDay


class Discount(BaseModel):
    discount_no: int
    discount_name: str
    amount_baht: Decimal


class Payment(BaseModel):
    payment_no: int
    payment_type_id: int
    payment_type: str
    payment_subtype_id: int | None
    payment_subtype: str | None
    amount_baht: Decimal


class BillDetail(Bill):
    products: list[Product]
    discounts: list[Discount]
    payments: list[Payment]


class DailySummary(BaseModel):
    bill_date: date
    branch_key: str
    bill_count: int
    customers: int | None
    total_sales: Decimal | None
    discount: Decimal | None
    service_charge: Decimal | None
    net_sales: Decimal | None
    sales_no_vat: Decimal | None
    tax: Decimal | None


class MonthlySummary(BaseModel):
    branch: str
    branch_thai: str | None
    branch_key: str
    year: int
    month: int
    billtype: str
    bill_count: int
    customers: int | None
    total_sales: Decimal | None
    discount: Decimal | None
    service_charge: Decimal | None
    net_sales: Decimal | None
    sales_no_vat: Decimal | None
    tax: Decimal | None


class ProductGroupSales(BaseModel):
    branch: str
    branch_thai: str | None
    year: int
    month: int
    group: str
    totalsales: Decimal


T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    data: list[T]
    total: int
    page: int
    page_size: int
    total_pages: int


class SalesFilters(BaseModel):
    start_date: date
    end_date: date
    branch_key: str | None = Field(default=None, min_length=1, max_length=3)
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=100, ge=1, le=1000)
