-- Admin edits of POS documents (portal /document-edits). The API and the POS document import also
-- create these tables on first use (app/repositories/document_overrides.py).
CREATE TABLE IF NOT EXISTS document_overrides (
    document_no VARCHAR(25) NOT NULL PRIMARY KEY,
    reason VARCHAR(500) NULL,
    original_json JSON NOT NULL,
    created_by VARCHAR(64) NULL,
    updated_by VARCHAR(64) NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS document_override_history (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    document_no VARCHAR(25) NOT NULL,
    action VARCHAR(10) NOT NULL,
    reason VARCHAR(500) NULL,
    before_json JSON NOT NULL,
    after_json JSON NOT NULL,
    edited_by VARCHAR(64) NULL,
    edited_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    KEY ix_document_override_history_no (document_no, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
