from app.db import mysql_client
from app.repositories.ingredient_repository import IngredientRepository
from app.repositories.transaction_repository import TransactionRepository

ingredient_repo = IngredientRepository()
transaction_repo = TransactionRepository()

mat_details = [
    {
        'code': mat['code'],
        'productdept': mat['category'],
        'productgroup': mat['materialGroup']
    }
    for mat in
    ingredient_repo.get_many_by_codes(
        codes = transaction_repo.execute_custom_query(
            '''
                SELECT DISTINCT material_code
                FROM ending_template;
            '''
        )['material_code'].to_list(),
    )
]

with transaction_repo.mysql_client.get_cursor() as cursor:
    cursor.executemany(
        '''
        UPDATE ending_template
        SET productdept = %s, productgroup = %s
        WHERE material_code = %s
        ''',
        [(mat['productdept'], mat['productgroup'], mat['code']) for mat in mat_details]
    )
    print(f"Updated {cursor.rowcount} rows from {len(mat_details)} materials")