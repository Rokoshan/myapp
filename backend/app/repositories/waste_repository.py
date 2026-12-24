from datetime import date

from app.repositories.order_template_repository import MATERIAL_ORDER_FROM_SQL, OrderTemplateRepository


class WasteRepository(OrderTemplateRepository):
    def order_materials(self, codes: list[str] | None = None) -> list[dict]:
        self.ensure_tables()
        sql = f"SELECT material_code, material_name, material_unit FROM ({MATERIAL_ORDER_FROM_SQL}) AS m"
        if codes:
            sql += " WHERE material_code IN (" + ", ".join(["%s"] * len(codes)) + ")"
        return self._all(sql, codes or ())

    def order_sources(self, codes: list[str]) -> dict[str, dict]:
        """{material_code: {material_unit, orderfrom (None while unresolved)}} of the Order From materials
        among codes."""
        if not codes:
            return {}
        self.ensure_tables()
        return {row["material_code"]: row for row in self._all(
            f"SELECT material_code, material_unit, orderfrom FROM ({MATERIAL_ORDER_FROM_SQL}) AS m "
            "WHERE material_code IN (" + ", ".join(["%s"] * len(codes)) + ")", codes)}

    def list_documents(self, branch: str, start: date, end: date) -> list[dict]:
        return self._all(
            "SELECT id, document_no, document_date, status, total, revision, created_by, confirmed_by, confirmed_at,"
            " cancelled_by, cancelled_at FROM waste_documents "
            "WHERE branch_code=%s AND document_date BETWEEN %s AND %s ORDER BY document_date DESC, id DESC",
            (branch, start, end),
        )

    def document(self, branch: str, doc_id: int, *, lock: bool = False) -> dict | None:
        return self._one(
            "SELECT * FROM waste_documents WHERE id=%s AND branch_code=%s" + (" FOR UPDATE" if lock else ""),
            (doc_id, branch),
        )

    def lines(self, doc_id: int) -> list[dict]:
        return self._all("SELECT * FROM waste_lines WHERE document_id=%s ORDER BY line_no", (doc_id,))

    def create_document(self, branch, day, total, actor) -> int:
        period = f"{day.year:04d}{day.month:02d}"
        self._execute(
            "INSERT INTO waste_sequences (branch_code, period, last_number) VALUES (%s,%s,1) "
            "ON DUPLICATE KEY UPDATE last_number=last_number+1", (branch, period),
        )
        sequence = self._one("SELECT last_number FROM waste_sequences WHERE branch_code=%s AND period=%s",
                             (branch, period))
        doc_id, _ = self._execute(
            "INSERT INTO waste_documents (document_no, branch_code, document_date, total, created_by, updated_by) "
            "VALUES (%s,%s,%s,%s,%s,%s)",
            (f"{branch}-{period}-{sequence['last_number']:04d}", branch, day, total, actor, actor),
        )
        return doc_id

    def update_document(self, doc_id, total, actor):
        self._execute("UPDATE waste_documents SET total=%s, updated_by=%s, revision=revision+1 WHERE id=%s",
                      (total, actor, doc_id))

    def replace_lines(self, doc_id, lines):
        self._execute("DELETE FROM waste_lines WHERE document_id=%s", (doc_id,))
        with self.connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO waste_lines (document_id,line_no,material_code,material_name,material_unit,"
                "quantity,unit_price,price_date,amount) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                [(doc_id, i, *line) for i, line in enumerate(lines, start=1)],
            )

    def confirm(self, doc_id, actor):
        self._execute(
            "UPDATE waste_documents SET status='CONFIRMED', confirmed_by=%s, confirmed_at=UTC_TIMESTAMP(6), "
            "revision=revision+1 WHERE id=%s", (actor, doc_id),
        )

    def cancel(self, doc_id, actor):
        self._execute(
            "UPDATE waste_documents SET status='CANCELLED', cancelled_by=%s, cancelled_at=UTC_TIMESTAMP(6), "
            "revision=revision+1 WHERE id=%s", (actor, doc_id),
        )
