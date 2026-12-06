from datetime import date, timedelta
import logging
from app.repositories.ingredient_repository import IngredientRepository
from app.repositories.transaction_repository import TransactionRepository

logger = logging.getLogger(__name__)

except_count_branches = ['BVET01010',
    'FFVF01001', 'FFVF01011', 'FFVF01045', 'DFIG01001', 'DFIG01004',
    'DFIG01005', 'FFSF01004', 'FFRM02001', 'FFIG01001', 'DFSS01001',
    'FFSF04003', 'FFVF01024', 'FGCK02107', 'WHMS01004', 'WHMS01001',
    'BVET01015', 'WHPK01023', 'WHPK01059', 'WHPK01054', 'WHPK01053',
    'WHGU01066', 'WHPK01057', 'WHPK01056', 'WHPK01060', 'WHPK01039',
    'WHGU01062', 'WHPK01062', 'WHPK01012', 'WHPK01013', 'WHPK01014',
    'WHPK01058', 'WHPK01061', 'WHGU01001', 'WHGU01002', 'WHGU01003',
    'WHGU01006', 'WHGU01007', 'WHGU01008', 'WHGU01009', 'WHGU01060', 
    'WHGU01061', 'WHGU01011', 'WHGU01012', 'WHGU01013', 'WHGU01016',
    'WHGU01065', 'WHGU01018', 'WHGU01019', 'WHGU01020', 'WHGU01068',
    'WHGU01078', 'WHGU01069', 'WHGU01021', 'WHGU01022', 'WHGU01023',
    'WHGU01036', 'WHGU01035', 'WHGU01024', 'WHGU01025', 'WHGU01038',
    'WHGU01039', 'WHGU01050', 'WHGU01071', 'WHPK01052', 'WHGU01030',
    'WHGU01031', 'WHGU01032', 'WHGU01053', 'WHGU01052', 'WHGU01015',
    'WHGU01082', 'WHGU01080', 'WHGU01047', 'WHGU01081', 'WHGU01083', 
    'WHGU01085', 'WHGU01054']

def import_ending_template(input_date: date):
    """Atomically replace the run month's template for both departments.

    template_date is the run date. Existing rows in the same month are deleted and
    re-imported in one transaction, so each month holds exactly one template.
    """
    tran_repo = TransactionRepository()
    current_date = input_date
    month = current_date.month - 1 if current_date.month > 1 else 12
    year = current_date.year if current_date.month > 1 else current_date.year - 1
    start_date = current_date.replace(day=1, month=month, year=year)
    template_month_start = current_date.replace(day=1)
    next_month_start = (template_month_start + timedelta(days=32)).replace(day=1)
    
    excluded_placeholders = ','.join(['%s'] * len(except_count_branches))

    department_conditions = {
        'ck': """
            (document_type = 'ใบรับสินค้าตรง' AND branch = 'Central Kitchen')
            OR (document_type = 'เอกสารโอนย้ายสินค้า' AND from_branch = 'Central Kitchen')
        """,
        'branch': """
            (document_type IN ('ใบรับสินค้าตรง', 'ใบรับสินค้าจากสั่งซื้อ') AND branch <> 'Central Kitchen')
            OR (document_type = 'ใบรับสินค้าจากโอนถ่าย' AND from_branch = 'Central Kitchen')
        """,
    }

    sql = """
    INSERT INTO ending_template (
        material_code,
        material_name,
        department_template,
        template_date
    )
    SELECT DISTINCT
        material_code,
        material_name,
        %s AS department_template,
        %s AS template_date
    FROM document_transactions
    WHERE ({condition})
    AND document_date BETWEEN %s AND %s
    AND material_code NOT IN ({excluded_placeholders})
    """

    inserted_by_department = {}
    with tran_repo.mysql_client.get_connection() as connection:
        cursor = None
        try:
            connection.start_transaction()
            cursor = connection.cursor()
            cursor.execute(
                "DELETE FROM ending_template WHERE template_date >= %s AND template_date < %s",
                (template_month_start, next_month_start),
            )
            replaced = cursor.rowcount
            for department, condition in department_conditions.items():
                cursor.execute(
                    sql.format(condition=condition, excluded_placeholders=excluded_placeholders),
                    (department, current_date, start_date, current_date, *except_count_branches),
                )
                inserted_by_department[department] = cursor.rowcount

            # Fill productdept/productgroup in the same transaction so new rows are covered.
            cursor.execute(
                "SELECT DISTINCT material_code FROM ending_template WHERE template_date = %s",
                (current_date,),
            )
            codes = [row[0] for row in cursor.fetchall()]
            mat_details = [
                (mat['category'], mat['materialGroup'], mat['code'], current_date)
                for mat in IngredientRepository().get_many_by_codes(codes=codes)
            ]
            details_updated = 0
            if mat_details:
                cursor.executemany(
                    """
                    UPDATE ending_template
                    SET productdept = %s, productgroup = %s
                    WHERE material_code = %s AND template_date = %s
                    """,
                    mat_details,
                )
                details_updated = cursor.rowcount
            connection.commit()
        except Exception:
            connection.rollback()
            logger.exception("Ending template import failed; transaction rolled back")
            raise
        finally:
            if cursor is not None:
                cursor.close()

    inserted = sum(inserted_by_department.values())
    logger.info(
        "Ending template import committed mode=%s rows=%s replaced=%s details_updated=%s "
        "materials=%s template_date=%s source_range=%s..%s",
        "replace" if replaced else "new", inserted, replaced, details_updated,
        len(mat_details), current_date, start_date, current_date,
    )
    return {
        'inserted': inserted,
        'inserted_ck': inserted_by_department['ck'],
        'inserted_branch': inserted_by_department['branch'],
        'replaced': replaced,
        'details_updated': details_updated,
        'template_date': current_date,
    }
