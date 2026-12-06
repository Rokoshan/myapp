import os

from pymongo import ASCENDING, DESCENDING, MongoClient
from dotenv import load_dotenv

load_dotenv()

DATABASE_NAME = "haveazeed"
APP_USER = "haveazeed_app"

TEXT = {
    "bsonType": "string",
    "minLength": 1,
}

POSITIVE_DECIMAL = {
    "bsonType": "decimal",
    "minimum": 0,
    "exclusiveMinimum": True,
}

INGREDIENT_SCHEMA = {
    "bsonType": "object",
    "required": [
        "code",
        "name",
        "baseUnit",
        "units",
        "active",
        "createdAt",
        "updatedAt",
    ],
    "properties": {
        "code": TEXT,
        "name": TEXT,
        "baseUnit": TEXT,
        "units": {
            "bsonType": "array",
            "minItems": 1,
            "items": {
                "bsonType": "object",
                "required": ["code", "name", "factorToBase"],
                "properties": {
                    "code": TEXT,
                    "name": TEXT,
                    "factorToBase": POSITIVE_DECIMAL,
                },
            },
        },
        "defaultYieldFactor": {
            **POSITIVE_DECIMAL,
            "maximum": 1,
        },
        "category": TEXT,
        "costType": TEXT,
        "accountingCategory": TEXT,
        "materialGroup": TEXT,
        "active": {"bsonType": "bool"},
        "createdAt": {"bsonType": "date"},
        "updatedAt": {"bsonType": "date"},
    },
}

PRICE_SCHEMA = {
    "bsonType": "object",
    "required": [
        "ingredientCode",
        "price",
        "baseQuantity",
        "baseUnit",
        "effectiveAt",
        "recordedAt",
    ],
    "properties": {
        "ingredientCode": TEXT,
        "price": {
            "bsonType": "object",
            "required": [
                "amount",
                "quantity",
                "unitCode",
                "unitName",
                "currency",
            ],
            "properties": {
                "amount": {
                    "bsonType": "decimal",
                    "minimum": 0,
                },
                "quantity": POSITIVE_DECIMAL,
                "unitCode": TEXT,
                "unitName": TEXT,
                "currency": {"enum": ["THB"]},
            },
        },
        "baseQuantity": POSITIVE_DECIMAL,
        "baseUnit": TEXT,
        "effectiveAt": {"bsonType": "date"},
        "recordedAt": {"bsonType": "date"},
    },
}

def apply_schema(database, name, schema):
    options = {
        "validator": {"$jsonSchema": schema},
        "validationLevel": "strict",
        "validationAction": "error",
    }

    if name in database.list_collection_names():
        database.command({"collMod": name, **options})
    else:
        database.create_collection(name, **options)

    print(f"Schema ready: {name}")


def main():
    with MongoClient(
        host=f'{os.environ["MONGO_HOST"]}:28017',
        username=os.environ["MONGO_ADMIN_USER"],
        password=os.environ["MONGO_ADMIN_PASSWORD"],
        authSource="admin",
        serverSelectionTimeoutMS=30000,
    ) as client:
        client.admin.command("ping")
        database = client[DATABASE_NAME]

        apply_schema(database, "ingredients", INGREDIENT_SCHEMA)
        apply_schema(database, "ingredient_prices", PRICE_SCHEMA)

        database.ingredients.create_index(
            [("code", ASCENDING)],
            unique=True,
        )

        database.ingredient_prices.create_index([
            ("ingredientCode", ASCENDING),
            ("effectiveAt", DESCENDING),
            ("recordedAt", DESCENDING),
            ("_id", DESCENDING),
        ])

        # One price per ingredient per day for each automatic source (e.g. pos_direct_receipt)
        database.ingredient_prices.create_index(
            [("source.type", ASCENDING), ("ingredientCode", ASCENDING), ("effectiveAt", ASCENDING)],
            name="unique_source_daily_price",
            unique=True,
            partialFilterExpression={"source.type": {"$exists": True}},
        )

        user_info = database.command("usersInfo", APP_USER)

        if not user_info["users"]:
            database.command(
                "createUser",
                APP_USER,
                pwd=os.environ["MONGO_APP_PASSWORD"],
                roles=[{"role": "readWrite", "db": DATABASE_NAME}],
            )
            print("Application user created")
        else:
            print("Application user already exists; unchanged")

        # ตรวจสอบว่ารหัสผ่านแอปใน configuration ใช้งานได้จริง
        with MongoClient(
            host=f'{os.environ["MONGO_HOST"]}:28017',
            username=APP_USER,
            password=os.environ["MONGO_APP_PASSWORD"],
            authSource=DATABASE_NAME,
            serverSelectionTimeoutMS=30000,
        ) as app_client:
            app_client[DATABASE_NAME].list_collection_names()

        print("MongoDB setup completed successfully")

if __name__ == "__main__":
    main()