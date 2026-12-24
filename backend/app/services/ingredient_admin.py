"""Manual creation of ingredients and ingredient_prices (used by the admin API/page).

Documents follow db/mongodb/setup_schema.py. Prices are entered per unit of the
ingredient (price.unitCode must be one of its units); baseQuantity is derived as
quantity x factorToBase. Manual prices carry source.type = "manual" and are unique
per ingredient and effective date, so re-entering a date replaces that manual price.
effectiveAt is the Thai midnight of effective_date, like every other price.
"""

from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Annotated

from bson.decimal128 import Decimal128
from pydantic import BaseModel, BeforeValidator, Field, StringConstraints, model_validator

from app.repositories.ingredient_repository import THAI_TZ

MANUAL_SOURCE_TYPE = 'manual'


def _blank_to_none(value):
    return None if isinstance(value, str) and not value.strip() else value


Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
OptionalText = Annotated[Text | None, BeforeValidator(_blank_to_none)]
Note = Annotated[
    Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None,
    BeforeValidator(_blank_to_none),
]
PositiveDecimal = Annotated[Decimal, Field(gt=0, max_digits=18, decimal_places=6)]


class PriceError(ValueError):
    """The price cannot be applied to the ingredient (e.g. unknown unit)."""


class UnitIn(BaseModel):
    code: Code
    name: OptionalText = None
    factor_to_base: PositiveDecimal


class UnitUpdate(BaseModel):
    name: OptionalText = None
    factor_to_base: PositiveDecimal


class BaseUnitChange(BaseModel):
    """New base unit with every unit's factorToBase in it (existing units keep their meaning, e.g. ตัว = 850)."""
    current_base_unit: Code
    base_unit: Code
    units: list[UnitIn] = Field(min_length=1, max_length=50)

    @model_validator(mode='after')
    def _check_units(self):
        if self.base_unit == self.current_base_unit:
            raise ValueError(f"{self.base_unit} is already the base unit")
        names = [value for unit in self.units for value in dict.fromkeys((unit.code, unit.name or unit.code))]
        duplicates = sorted({value for value in names if names.count(value) > 1})
        if duplicates:
            raise ValueError(f"Duplicate unit codes/names: {', '.join(duplicates)}")
        base = next((unit for unit in self.units if unit.code == self.base_unit), None)
        if base is None:
            if self.base_unit in names:
                raise ValueError(f"Base unit {self.base_unit} is the name of another unit")
            self.units.insert(0, UnitIn(code=self.base_unit, factor_to_base=Decimal('1')))
        elif base.factor_to_base != 1:
            raise ValueError(f"Base unit {self.base_unit} must have factor_to_base 1")
        return self


class PriceIn(BaseModel):
    amount: Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=4)]
    quantity: PositiveDecimal = Decimal('1')
    unit_code: Code
    effective_date: date
    note: Note = None


class PriceCreate(PriceIn):
    ingredient_code: Code


class IngredientCreate(BaseModel):
    code: Code
    name: Text
    base_unit: Code
    units: list[UnitIn] = Field(default_factory=list, max_length=50)
    category: OptionalText = None
    cost_type: OptionalText = None
    accounting_category: OptionalText = None
    material_group: OptionalText = None
    default_yield_factor: Annotated[
        Annotated[Decimal, Field(gt=0, le=1, max_digits=7, decimal_places=6)] | None,
        BeforeValidator(_blank_to_none),
    ] = None
    active: bool = True
    price: PriceIn

    @model_validator(mode='after')
    def _check_units(self):
        codes = [unit.code for unit in self.units]
        duplicates = sorted({code for code in codes if codes.count(code) > 1})
        if duplicates:
            raise ValueError(f"Duplicate unit codes: {', '.join(duplicates)}")
        base = next((unit for unit in self.units if unit.code == self.base_unit), None)
        if base is None:
            self.units.insert(0, UnitIn(code=self.base_unit, factor_to_base=Decimal('1')))
        elif base.factor_to_base != 1:
            raise ValueError(f"Base unit {self.base_unit} must have factor_to_base 1")
        return self


def _decimal(value) -> Decimal128:
    # format 'f' keeps plain notation (normalize() alone turns 160 into 1.6E+2)
    return Decimal128(format(Decimal(str(value)).normalize(), 'f'))


def effective_at(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=THAI_TZ)


def build_price_document(ingredient: dict, price: PriceIn, now: datetime | None = None) -> dict:
    """Build an ingredient_prices document for `ingredient` (a Mongo ingredients document)."""
    unit = next((u for u in ingredient.get('units', []) if u['code'] == price.unit_code), None)
    if unit is None:
        available = ', '.join(u['code'] for u in ingredient.get('units', []))
        raise PriceError(f"Unit {price.unit_code} is not a unit of {ingredient['code']} (units: {available})")
    factor = Decimal(str(unit['factorToBase']))
    source = {'type': MANUAL_SOURCE_TYPE}
    if price.note:
        source['note'] = price.note
    return {
        'ingredientCode': ingredient['code'],
        'price': {
            'amount': _decimal(price.amount),
            'quantity': _decimal(price.quantity),
            'unitCode': unit['code'],
            'unitName': unit['name'],
            'currency': 'THB',
        },
        'baseQuantity': _decimal(price.quantity * factor),
        'baseUnit': ingredient['baseUnit'],
        'effectiveAt': effective_at(price.effective_date),
        'recordedAt': now or datetime.now(timezone.utc),
        'source': source,
    }


def build_unit_document(unit: UnitIn) -> dict:
    return {'code': unit.code, 'name': unit.name or unit.code, 'factorToBase': _decimal(unit.factor_to_base)}


def build_ingredient_document(data: IngredientCreate, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    document = {
        'code': data.code,
        'name': data.name,
        'baseUnit': data.base_unit,
        'units': [build_unit_document(unit) for unit in data.units],
        'active': data.active,
        'dataStatus': 'complete',
        'issues': [],
        'createdAt': now,
        'updatedAt': now,
    }
    optional = {
        'category': data.category,
        'costType': data.cost_type,
        'accountingCategory': data.accounting_category,
        'materialGroup': data.material_group,
    }
    document.update({key: value for key, value in optional.items() if value})
    if data.default_yield_factor is not None:
        document['defaultYieldFactor'] = _decimal(data.default_yield_factor)
    return document


def to_json(document: dict | None):
    """Mongo document -> JSON-safe dict (Decimal128 as exact string, dates ISO, no _id)."""
    def convert(value):
        if isinstance(value, Decimal128):
            return str(value.to_decimal())
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(THAI_TZ).isoformat()
        if isinstance(value, dict):
            return {k: convert(v) for k, v in value.items() if k != '_id'}
        if isinstance(value, list):
            return [convert(v) for v in value]
        return value
    return None if document is None else convert(document)
