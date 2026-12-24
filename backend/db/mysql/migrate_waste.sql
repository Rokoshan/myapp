CREATE TABLE IF NOT EXISTS waste_sequences (
    branch_code VARCHAR(32) NOT NULL,
    period CHAR(6) NOT NULL,
    last_number INT UNSIGNED NOT NULL,
    PRIMARY KEY (branch_code, period)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS waste_documents (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    document_no VARCHAR(60) NOT NULL UNIQUE,
    branch_code VARCHAR(32) NOT NULL,
    document_date DATE NOT NULL,
    status ENUM('DRAFT', 'CONFIRMED', 'CANCELLED') NOT NULL DEFAULT 'DRAFT',
    revision INT UNSIGNED NOT NULL DEFAULT 1,
    total DECIMAL(24,2) NOT NULL,
    created_by VARCHAR(64) NOT NULL,
    updated_by VARCHAR(64) NOT NULL,
    confirmed_by VARCHAR(64) NULL,
    confirmed_at DATETIME(6) NULL,
    cancelled_by VARCHAR(64) NULL,
    cancelled_at DATETIME(6) NULL,
    KEY waste_period (branch_code, document_date, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS waste_lines (
    document_id BIGINT UNSIGNED NOT NULL,
    line_no SMALLINT UNSIGNED NOT NULL,
    material_code VARCHAR(100) NOT NULL,
    material_name VARCHAR(255) NOT NULL,
    material_unit VARCHAR(50) NOT NULL,
    quantity DECIMAL(12,3) NOT NULL,
    unit_price DECIMAL(16,4) NOT NULL,
    price_date DATE NOT NULL,
    amount DECIMAL(24,2) NOT NULL,
    PRIMARY KEY (document_id, line_no),
    FOREIGN KEY (document_id) REFERENCES waste_documents(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
