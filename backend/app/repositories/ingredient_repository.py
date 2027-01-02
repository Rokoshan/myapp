import re

from app.db import mongo_client
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo
from bson.decimal128 import Decimal128
from pymongo import ASCENDING, DESCENDING, ReturnDocument

THAI_TZ = ZoneInfo("Asia/Bangkok")
LATEST_PRICE_SORT = [('effectiveAt', DESCENDING), ('recordedAt', DESCENDING), ('_id', DESCENDING)]


def _ensure_source_price_index(collection):
    collection.create_index(
        [('source.type', ASCENDING), ('ingredientCode', ASCENDING), ('effectiveAt', ASCENDING)],
        name='unique_source_daily_price', unique=True,
        partialFilterExpression={'source.type': {'$exists': True}},
    )


class IngredientRepository:
    ingredients_collection = 'ingredients'
    prices_collection = 'ingredient_prices'

    def __init__(self, client=None):
        self.mongo_client = client or mongo_client
        self.year = date.today().year

    def get_all_by_year(self, year=None):
        with self.mongo_client.get_database() as db:
            collection = db['ingredients']  
            return list(collection.find({'updatedAt':  {'$gte': datetime(year or self.year, 1, 1), '$lt': datetime((year or self.year) + 1, 1, 1)}}))
        
    def get_by_code(self, code: str, year: int = None):
        with self.mongo_client.get_database() as db:
            collection = db['ingredients']
            return collection.find_one({
                'code': code,
                'updatedAt': {
                    '$gte': datetime(year or self.year, 1, 1),
                    '$lt': datetime((year or self.year) + 1, 1, 1)
                },
            })
    
    def get_many_by_codes(self, codes: list, year: int = None):
        with self.mongo_client.get_database() as db:
            collection = db['ingredients']
            return list(collection.find({
                'code': {'$in': codes},
                'updatedAt': {
                    '$gte': datetime(year or self.year, 1, 1),
                    '$lt': datetime((year or self.year) + 1, 1, 1)
                }
            }))
    
    def get_price_by_code(self, code: str, year: int = None) -> dict:
        year = year or self.year
        with self.mongo_client.get_database() as db:
            collection = db['ingredient_prices']
            doc = collection.find_one(
                {
                    'ingredientCode': code,
                    # effectiveAt is stored as Thai local midnight, so bound the year in Thai time
                    'effectiveAt': {
                        '$gte': datetime(year, 1, 1, tzinfo=THAI_TZ),
                        '$lt': datetime(year + 1, 1, 1, tzinfo=THAI_TZ)
                    },
                },
                sort=[('effectiveAt', DESCENDING), ('recordedAt', DESCENDING), ('_id', DESCENDING)],
            )
            if doc and 'price' in doc:
                return doc['price']
            return None
    
    def get_prices_by_codes(self, codes: list, year: int = None):
        year = year or self.year
        with self.mongo_client.get_database() as db:
            collection = db['ingredient_prices']
            cursor = collection.find(
                {
                    'ingredientCode': {'$in': codes},
                    'effectiveAt': {
                        '$gte': datetime(year, 1, 1, tzinfo=THAI_TZ),
                        '$lt': datetime(year + 1, 1, 1, tzinfo=THAI_TZ)
                    },
                },
                sort=[('effectiveAt', DESCENDING), ('recordedAt', DESCENDING), ('_id', DESCENDING)]
            )
            prices = {}
            for doc in cursor:
                code = doc['ingredientCode']
                if code not in prices and 'price' in doc:
                    prices[code] = doc['price']
            return prices

    def get_units_by_codes(self, codes: list) -> dict:
        """{code: ingredient} with code, name, baseUnit and units, regardless of updatedAt."""
        with self.mongo_client.get_database() as db:
            cursor = db['ingredients'].find(
                {'code': {'$in': list(codes)}},
                {'code': 1, 'name': 1, 'baseUnit': 1, 'units': 1},
            )
            return {doc['code']: doc for doc in cursor}

    def get_price_history_by_codes(self, codes: list, until: date) -> dict:
        """{code: [price docs]} effective on or before `until` (Thai date), oldest first."""
        end = datetime(until.year, until.month, until.day, tzinfo=THAI_TZ) + timedelta(days=1)
        with self.mongo_client.get_database() as db:
            cursor = db['ingredient_prices'].find(
                {'ingredientCode': {'$in': list(codes)}, 'effectiveAt': {'$lt': end}},
                sort=[('effectiveAt', ASCENDING), ('recordedAt', ASCENDING), ('_id', ASCENDING)],
            )
            history = {}
            for doc in cursor:
                history.setdefault(doc['ingredientCode'], []).append(doc)
            return history

    def get_price_dates(self, codes: list, since: date) -> set:
        """Thai dates on/after `since` on which any of `codes` has a price."""
        if not codes:
            return set()
        start = datetime(since.year, since.month, since.day, tzinfo=THAI_TZ)
        with self.mongo_client.get_database() as db:
            values = db[self.prices_collection].distinct(
                'effectiveAt', {'ingredientCode': {'$in': list(codes)}, 'effectiveAt': {'$gte': start}})
        return {(v if v.tzinfo else v.replace(tzinfo=timezone.utc)).astimezone(THAI_TZ).date() for v in values}

    def get_next_price_date(self, code: str, after: date):
        """Thai date of the earliest price of `code` effective after `after`, else None."""
        start = datetime(after.year, after.month, after.day, tzinfo=THAI_TZ) + timedelta(days=1)
        with self.mongo_client.get_database() as db:
            doc = db[self.prices_collection].find_one(
                {'ingredientCode': code, 'effectiveAt': {'$gte': start}},
                {'effectiveAt': 1}, sort=[('effectiveAt', ASCENDING)],
            )
        if doc is None:
            return None
        effective = doc['effectiveAt']
        if effective.tzinfo is None:
            effective = effective.replace(tzinfo=timezone.utc)
        return effective.astimezone(THAI_TZ).date()

    RECIPE_FIELDS = {'_id': 0, 'code': 1, 'name': 1, 'baseUnit': 1, 'units': 1, 'active': 1}

    def search_ingredients(self, text: str, limit: int) -> list:
        """Active ingredients whose code or name contains `text` (case-insensitive), by code."""
        pattern = {'$regex': re.escape(text.strip()), '$options': 'i'}
        with self.mongo_client.get_database() as db:
            return list(db[self.ingredients_collection].find(
                {'$or': [{'code': pattern}, {'name': pattern}], 'active': {'$ne': False}},
                self.RECIPE_FIELDS, sort=[('code', ASCENDING)], limit=limit))

    def find_ingredients(self, codes: list) -> dict:
        """{code: ingredient} with code, name, baseUnit, units and active (any updatedAt)."""
        with self.mongo_client.get_database() as db:
            cursor = db[self.ingredients_collection].find({'code': {'$in': list(codes)}}, self.RECIPE_FIELDS)
            return {doc['code']: doc for doc in cursor}

    def find_cost_types(self, codes: list) -> dict:
        """{code: costType} for material report grouping."""
        if not codes:
            return {}
        with self.mongo_client.get_database() as db:
            cursor = db[self.ingredients_collection].find(
                {'code': {'$in': list(codes)}}, {'_id': 0, 'code': 1, 'costType': 1})
            return {doc['code']: doc.get('costType') for doc in cursor}

    def find_accounting_categories(self, codes: list) -> dict:
        """{code: accountingCategory or None} for the accounting invoice sheets."""
        if not codes:
            return {}
        with self.mongo_client.get_database() as db:
            cursor = db[self.ingredients_collection].find(
                {'code': {'$in': list(codes)}}, {'_id': 0, 'code': 1, 'accountingCategory': 1})
            return {doc['code']: doc.get('accountingCategory') for doc in cursor}

    def accounting_categories(self) -> list:
        """Distinct non-empty accountingCategory values of the ingredients."""
        with self.mongo_client.get_database() as db:
            values = db[self.ingredients_collection].distinct('accountingCategory')
        return sorted({value.strip() for value in values if isinstance(value, str) and value.strip()})

    def delete_source_prices(self, source_type: str, code: str, source_match: dict) -> int:
        """Delete every `source_type` price of code whose source also matches `source_match`."""
        query = {'source.type': source_type, 'ingredientCode': code}
        query.update({f'source.{key}': value for key, value in source_match.items()})
        with self.mongo_client.get_database() as db:
            return db[self.prices_collection].delete_many(query).deleted_count

    def get_codes_with_prices(self, codes: list) -> set:
        with self.mongo_client.get_database() as db:
            return set(db['ingredient_prices'].distinct('ingredientCode', {'ingredientCode': {'$in': list(codes)}}))

    def sync_source_prices(self, source_type: str, prices: list, start: date, end: date) -> dict:
        """Make `source_type` prices effective start..end (Thai dates) equal `prices`.

        One document per (ingredientCode, effectiveAt). Unchanged documents keep their recordedAt,
        changed ones are replaced with a new recordedAt, and documents of this source in the range
        that are no longer produced are deleted. Returns per-key outcomes and the deleted count.
        """
        lower = datetime(start.year, start.month, start.day, tzinfo=THAI_TZ)
        upper = datetime(end.year, end.month, end.day, tzinfo=THAI_TZ) + timedelta(days=1)
        recorded_at = datetime.now(timezone.utc)
        compared = ('price', 'baseQuantity', 'baseUnit', 'source')
        outcomes = {}
        with self.mongo_client.get_database() as db:
            collection = db[self.prices_collection]
            _ensure_source_price_index(collection)
            for price in prices:
                key = {'source.type': source_type, 'ingredientCode': price['ingredientCode'],
                       'effectiveAt': price['effectiveAt']}
                previous = collection.find_one(key)
                document = dict(price, recordedAt=recorded_at)
                if previous is None:
                    collection.insert_one(document)
                    outcome = 'inserted'
                elif any(previous.get(k) != price.get(k) for k in compared):
                    collection.replace_one({'_id': previous['_id']}, document)
                    outcome = 'updated'
                else:
                    outcome = 'unchanged'
                outcomes[(price['ingredientCode'], price['effectiveAt'])] = outcome
            stale = {
                'source.type': source_type,
                'effectiveAt': {'$gte': lower, '$lt': upper},
                '$nor': [{'ingredientCode': code, 'effectiveAt': effective} for code, effective in outcomes],
            } if outcomes else {'source.type': source_type, 'effectiveAt': {'$gte': lower, '$lt': upper}}
            stale_docs = list(collection.find(stale, {'ingredientCode': 1, 'effectiveAt': 1}))
            deleted = collection.delete_many({'_id': {'$in': [doc['_id'] for doc in stale_docs]}}).deleted_count \
                if stale_docs else 0
        return {'outcomes': outcomes, 'deleted': deleted,
                'deleted_keys': [(doc['ingredientCode'], doc['effectiveAt']) for doc in stale_docs]}

    def get_ingredient(self, code: str) -> dict | None:
        with self.mongo_client.get_database() as db:
            return db[self.ingredients_collection].find_one({'code': code})

    def list_material_options(self) -> list:
        with self.mongo_client.get_database() as db:
            return list(db[self.ingredients_collection].find(
                {}, {'_id': 0, 'code': 1, 'name': 1, 'baseUnit': 1, 'active': 1},
                sort=[('code', ASCENDING)]))

    def monthly_price_history(self, start: datetime, end: datetime, codes: list | None,
                              page: int, page_size: int) -> dict:
        """Include all price changes in Thai month and ingredients without changes."""
        pipeline = [
            {'$match': {} if codes is None else {'code': {'$in': list(dict.fromkeys(codes))}}},
            {'$lookup': {
                'from': self.prices_collection, 'let': {'code': '$code'},
                'pipeline': [
                    {'$match': {'$expr': {'$eq': ['$ingredientCode', '$$code']},
                                'effectiveAt': {'$gte': start, '$lt': end}}},
                    {'$sort': {'effectiveAt': 1, 'recordedAt': 1, '_id': 1}},
                    {'$project': {'price': 1, 'baseQuantity': 1, 'baseUnit': 1,
                                  'effectiveAt': 1, 'recordedAt': 1, 'source.type': 1}},
                ], 'as': 'history',
            }},
            {'$unwind': {'path': '$history', 'preserveNullAndEmptyArrays': True}},
            {'$sort': {'code': 1, 'history.effectiveAt': 1, 'history.recordedAt': 1, 'history._id': 1}},
            {'$facet': {
                'items': [{'$skip': (page - 1) * page_size}, {'$limit': page_size},
                          {'$project': {'_id': 0, 'code': 1, 'name': 1, 'baseUnit': 1, 'history': 1}}],
                'count': [{'$count': 'total'}],
            }},
        ]
        with self.mongo_client.get_database() as db:
            result = next(db[self.ingredients_collection].aggregate(pipeline))
        return {'items': result['items'], 'total': result['count'][0]['total'] if result['count'] else 0}

    def get_latest_price(self, code: str) -> dict | None:
        with self.mongo_client.get_database() as db:
            return db[self.prices_collection].find_one({'ingredientCode': code}, sort=LATEST_PRICE_SORT)

    def get_ingredient_options(self) -> dict:
        """Distinct values used by existing ingredients, for form suggestions."""
        with self.mongo_client.get_database() as db:
            collection = db[self.ingredients_collection]
            options = {
                field: sorted(v for v in collection.distinct(field) if isinstance(v, str) and v)
                for field in ('category', 'costType', 'accountingCategory', 'materialGroup', 'baseUnit')
            }
            options['units'] = sorted(v for v in collection.distinct('units.code') if isinstance(v, str) and v)
            return options

    def create_ingredient_with_price(self, ingredient: dict, price: dict) -> None:
        """Insert both documents; the ingredient is removed again if the price insert fails.

        Raises pymongo DuplicateKeyError when the ingredient code already exists.
        """
        with self.mongo_client.get_database() as db:
            inserted = db[self.ingredients_collection].insert_one(dict(ingredient))
            try:
                prices = db[self.prices_collection]
                _ensure_source_price_index(prices)
                prices.insert_one(dict(price))
            except Exception:
                db[self.ingredients_collection].delete_one({'_id': inserted.inserted_id})
                raise

    def add_unit(self, code: str, unit: dict) -> bool:
        """Append `unit` unless its code/name is already a unit code, unit name or baseUnit.

        Existing units are never changed. Returns False if the ingredient is missing or the unit clashes.
        """
        names = list({unit['code'], unit['name']})
        with self.mongo_client.get_database() as db:
            result = db[self.ingredients_collection].update_one(
                {'code': code, 'baseUnit': {'$nin': names},
                 'units.code': {'$nin': names}, 'units.name': {'$nin': names}},
                {'$push': {'units': unit}, '$set': {'updatedAt': datetime.now(timezone.utc)}},
            )
        return result.modified_count == 1

    def count_prices_in_unit(self, code: str, unit_code: str) -> int:
        with self.mongo_client.get_database() as db:
            return db[self.prices_collection].count_documents(
                {'ingredientCode': code, 'price.unitCode': unit_code})

    def update_unit(self, code: str, unit_code: str, previous: dict, unit: dict) -> bool:
        """Replace unit `unit_code` if it still equals `previous` and the new name does not clash."""
        clash = list({unit['name']} - {previous['name'], unit_code})
        query = {'code': code, 'units': {'$elemMatch': {
            'code': unit_code, 'name': previous['name'], 'factorToBase': previous['factorToBase']}}}
        if clash:
            query.update({'baseUnit': {'$nin': clash}, 'units.code': {'$nin': clash}, 'units.name': {'$nin': clash}})
        with self.mongo_client.get_database() as db:
            result = db[self.ingredients_collection].update_one(query, {'$set': {
                'units.$[unit]': unit, 'updatedAt': datetime.now(timezone.utc)}},
                array_filters=[{'unit.code': unit_code}])
        return result.matched_count == 1

    def rebase_prices(self, code: str, unit: dict) -> int:
        """Recalculate baseQuantity (= quantity x factorToBase) and unitName of prices in `unit`."""
        factor = Decimal128(str(unit['factorToBase'])).to_decimal()
        updated = 0
        with self.mongo_client.get_database() as db:
            collection = db[self.prices_collection]
            for doc in collection.find({'ingredientCode': code, 'price.unitCode': unit['code']},
                                       {'price.quantity': 1}):
                quantity = Decimal128(str(doc['price']['quantity'])).to_decimal()
                base = Decimal128(format((quantity * factor).normalize(), 'f'))
                updated += collection.update_one({'_id': doc['_id']}, {'$set': {
                    'baseQuantity': base, 'price.unitName': unit['name']}}).modified_count
        return updated

    def list_prices(self, code: str) -> list:
        with self.mongo_client.get_database() as db:
            return list(db[self.prices_collection].find(
                {'ingredientCode': code}, sort=[('effectiveAt', ASCENDING), ('recordedAt', ASCENDING)]))

    def replace_base_unit(self, code: str, previous: dict, base_unit: str, units: list) -> bool:
        """Set baseUnit and units if they still equal `previous` (the ingredient read for the preview)."""
        with self.mongo_client.get_database() as db:
            result = db[self.ingredients_collection].update_one(
                {'code': code, 'baseUnit': previous['baseUnit'], 'units': previous.get('units') or []},
                {'$set': {'baseUnit': base_unit, 'units': units, 'updatedAt': datetime.now(timezone.utc)}})
        return result.matched_count == 1

    def set_price_base(self, price_id, base_quantity: Decimal, base_unit: str, unit_name: str) -> int:
        with self.mongo_client.get_database() as db:
            return db[self.prices_collection].update_one({'_id': price_id}, {'$set': {
                'baseQuantity': Decimal128(format(base_quantity.normalize(), 'f')), 'baseUnit': base_unit,
                'price.unitName': unit_name}}).modified_count

    def remove_unit(self, code: str, unit_code: str) -> bool:
        """Remove a non-base unit while another unit remains; False if not removable."""
        with self.mongo_client.get_database() as db:
            result = db[self.ingredients_collection].update_one(
                {'code': code, 'baseUnit': {'$ne': unit_code}, 'units.code': unit_code, 'units.1': {'$exists': True}},
                {'$pull': {'units': {'code': unit_code}}, '$set': {'updatedAt': datetime.now(timezone.utc)}},
            )
        return result.modified_count == 1

    def upsert_source_price(self, price: dict) -> str:
        """Insert or replace the price of (source.type, ingredientCode, effectiveAt): 'inserted'/'replaced'."""
        key = {'source.type': price['source']['type'], 'ingredientCode': price['ingredientCode'],
               'effectiveAt': price['effectiveAt']}
        with self.mongo_client.get_database() as db:
            collection = db[self.prices_collection]
            _ensure_source_price_index(collection)
            previous = collection.find_one_and_replace(
                key, dict(price), upsert=True, return_document=ReturnDocument.BEFORE,
            )
        return 'inserted' if previous is None else 'replaced'

if __name__ == "__main__":
    repo = IngredientRepository()
    print(repo.get_prices_by_codes(['BVAL01002', 'BVAL01003']))
