# Run once on an existing table before using the document transactions importer.
# Existing documents become line 1. Imports replace only the selected month,
# after every report group succeeds, within one transaction.
ALTER TABLE document_transactions
    DROP PRIMARY KEY,
    ADD COLUMN line_no INT UNSIGNED NOT NULL DEFAULT 1 AFTER document_no,
    ADD PRIMARY KEY (document_no, line_no),
    ADD KEY ix_document_transactions_date (document_date);

ALTER TABLE document_transactions ALTER COLUMN line_no DROP DEFAULT;
