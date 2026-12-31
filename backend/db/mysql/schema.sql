# Table for storing sales bill information
# use sales report with input "chkExpandReceipt" to expand receipt details
# and gather all relevant sales bill details(sales, productsales)

CREATE TABLE sales_bill (
    bill_id VARCHAR(50) PRIMARY KEY,
    branch_key VARCHAR(3) NOT NULL,
    bill_date DATE NOT NULL,
    openbill TIME NOT NULL,
    closebill TIME NOT NULL,
    customers INT UNSIGNED NOT NULL,
    table_no VARCHAR(10),
    billtype VARCHAR(50) NOT NULL,

    total_sales DECIMAL(15,2) NULL,
    discount DECIMAL(15,2) NULL,
    service_charge DECIMAL(15,2) NULL,
    net_sales DECIMAL(15,2) NULL,
    sales_no_vat DECIMAL(15,2) NULL,
    tax DECIMAL(15,2) NULL,
    KEY ix_sales_bill_date_branch (bill_date, branch_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

# Table for storing payment types such as cash, credit card, etc.
# Names are unique so imports can resolve or create types without guessing IDs.
CREATE TABLE payment_type (
    payment_type_id INT UNSIGNED NOT NULL AUTO_INCREMENT,
    name VARCHAR(100) NOT NULL,
    isactive BOOLEAN NOT NULL DEFAULT TRUE,

    PRIMARY KEY (payment_type_id),
    UNIQUE KEY uq_payment_type_name (name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

# Subtype IDs start at 1 within each payment type, not globally.
# Credit payments without a card brand use subtype name 'NA'.
CREATE TABLE payment_subtype (
    payment_subtype_id INT UNSIGNED NOT NULL,
    payment_type_id INT UNSIGNED NOT NULL,
    name VARCHAR(100) NOT NULL,
    isactive BOOLEAN NOT NULL DEFAULT TRUE,

    PRIMARY KEY (payment_type_id, payment_subtype_id),
    UNIQUE KEY uq_payment_subtype_name (payment_type_id, name),
    CONSTRAINT fk_subtype_payment_type
        FOREIGN KEY (payment_type_id)
        REFERENCES payment_type (payment_type_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

# This Table for storing sales bill payment information
CREATE TABLE sales_bill_payment (
    bill_id VARCHAR(50) NOT NULL,
    payment_no SMALLINT UNSIGNED NOT NULL,
    payment_type_id INT UNSIGNED NOT NULL,
    payment_subtype_id INT UNSIGNED NULL,
    amount_baht DECIMAL(15,2) NOT NULL,
    reference_no VARCHAR(100) NULL,

    PRIMARY KEY (bill_id, payment_no),

    CONSTRAINT fk_payment_bill
        FOREIGN KEY (bill_id)
        REFERENCES sales_bill (bill_id),

    CONSTRAINT fk_payment_type
        FOREIGN KEY (payment_type_id)
        REFERENCES payment_type (payment_type_id),

    CONSTRAINT fk_payment_subtype
        FOREIGN KEY (payment_type_id, payment_subtype_id)
        REFERENCES payment_subtype (payment_type_id, payment_subtype_id)
    
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;


CREATE TABLE sales_bill_discount (
    bill_id VARCHAR(50) NOT NULL,
    discount_no smallint unsigned NOT NULL,
    discount_name varchar(100) NOT NULL,
    amount_baht decimal(15, 2) NOT NULL,
    PRIMARY KEY (bill_id, discount_no),
    CONSTRAINT sales_bill_discount_ibfk_1 FOREIGN KEY (bill_id) REFERENCES sales_bill (bill_id)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COLLATE = utf8mb4_0900_ai_ci;

CREATE TABLE sales_bill_product (
    bill_id VARCHAR(50) NOT NULL,
    product_no SMALLINT UNSIGNED NOT NULL,
    product_code VARCHAR(100) NOT NULL,
    product_name VARCHAR(255) NOT NULL,
    unit_price DECIMAL(15,2) NOT NULL,
    quantity DECIMAL(15,3) NOT NULL,
    total_price DECIMAL(15,2) NOT NULL,
    sale_time TIME NOT NULL,
    PRIMARY KEY (bill_id, product_no),
    KEY ix_sales_bill_product_code (product_code),
    CONSTRAINT fk_product_bill
        FOREIGN KEY (bill_id)
        REFERENCES sales_bill (bill_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Completeness of each imported branch-day (see backend/app/services/sales_completeness.py).
CREATE TABLE IF NOT EXISTS sales_import_status (
    branch_key VARCHAR(3) NOT NULL,
    sale_date DATE NOT NULL,
    bill_count INT UNSIGNED NOT NULL,
    expected_count DECIMAL(10,1) NULL,
    status ENUM('complete', 'suspect', 'final') NOT NULL,
    attempts SMALLINT UNSIGNED NOT NULL DEFAULT 0,
    first_checked_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_checked_at DATETIME NOT NULL,
    PRIMARY KEY (branch_key, sale_date),
    KEY ix_sales_import_status_status (status, sale_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE shopinfo (
    branchkey VARCHAR(2) NOT NULL,
    branch VARCHAR(255) NOT NULL,
    branch_thai VARCHAR(50),
    PRIMARY KEY (branchkey)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE document_transactions (
    document_no VARCHAR(25) NOT NULL,
    line_no INT UNSIGNED NOT NULL,
    document_date DATE NOT NULL,
    invoice_ref VARCHAR(25),
    document_ref VARCHAR(25),
    document_type VARCHAR(50) NOT NULL,
    material_code VARCHAR(15) NOT NULL,
    material_name VARCHAR(255) NOT NULL,
    material_unit VARCHAR(25) NOT NULL,
    qty DECIMAL(15,3) NOT NULL,
    material_cost DECIMAL(15,2) NOT NULL,
    discount DECIMAL(15,2),
    vat DECIMAL(15,2),
    remark VARCHAR(255),
    from_branch VARCHAR(25),
    branch VARCHAR(25) NOT NULL,
    PRIMARY KEY (document_no, line_no),
    KEY ix_document_transactions_date (document_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Admin edits of POS documents (app/repositories/document_overrides.py); imports skip locked documents.
CREATE TABLE document_overrides (
    document_no VARCHAR(25) NOT NULL PRIMARY KEY,
    reason VARCHAR(500) NULL,
    original_json JSON NOT NULL,
    created_by VARCHAR(64) NULL,
    updated_by VARCHAR(64) NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE document_override_history (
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

CREATE TABLE product_monthly_snapshots (
    product_info_key varchar(100) NOT NULL,
    year smallint unsigned NOT NULL,
    month tinyint unsigned NOT NULL,
    details json NOT NULL,
    PRIMARY KEY (
        product_info_key,
        year,
        month
    ),
    CONSTRAINT product_monthly_snapshots_chk_1 CHECK ((month between 1 and 12)),
    CONSTRAINT product_monthly_snapshots_chk_2 CHECK (
        (
            json_type(details) = _utf8mb4 'ARRAY'
        )
    )
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COLLATE = utf8mb4_0900_ai_ci;

CREATE TABLE weekly_orders (
    document_no VARCHAR(25) NOT NULL,
    line_no INT UNSIGNED NOT NULL,
    branch VARCHAR(25) NOT NULL,
    order_date DATE NOT NULL,
    delivery_date DATE NOT NULL,
    material_code VARCHAR(15) NOT NULL,
    material_name VARCHAR(255) NOT NULL,
    material_unit VARCHAR(25) NOT NULL,
    qty DECIMAL(15,3) NOT NULL,
    PRIMARY KEY (document_no, line_no),
    KEY ix_weekly_orders_order_date (order_date),
    KEY ix_weekly_orders_delivery_date (delivery_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- State of the scheduled weekly orders job per Monday-Saturday delivery week.
-- The job also creates this table if it is missing (existing databases).
CREATE TABLE IF NOT EXISTS weekly_order_runs (
    delivery_week_start DATE NOT NULL PRIMARY KEY,
    status ENUM('pending','imported','completed','failed') NOT NULL DEFAULT 'pending',
    attempts INT UNSIGNED NOT NULL DEFAULT 0,
    last_error VARCHAR(1000) NULL,
    imported_at DATETIME NULL,
    report_sent_at DATETIME NULL,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Branches without an order in the latest weekly attempt; an admin may mark one skipped
-- (intentionally not ordering) so the next attempt imports without it. Asia/Bangkok times.
CREATE TABLE IF NOT EXISTS weekly_order_missing_branches (
    delivery_week_start DATE NOT NULL,
    branch VARCHAR(25) NOT NULL,
    detected_at DATETIME NOT NULL,
    skipped_by VARCHAR(64) NULL,
    skipped_at DATETIME NULL,
    PRIMARY KEY (delivery_week_start, branch)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Promotion set menus for the Food Cost page. In POS bills a set row is followed by its components,
-- whose product_name ends with "**" (usually priced 0). Lines sharing a choice_group are
-- "pick one of" options; choice_group NULL = always included. The API also creates these tables.
CREATE TABLE IF NOT EXISTS set_menus (
    set_code VARCHAR(100) NOT NULL PRIMARY KEY,
    set_name VARCHAR(255) NULL,
    note VARCHAR(500) NULL,
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    updated_by VARCHAR(64) NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Global branch Food Cost report exclusions; POS sales and stock remain unchanged.
-- The Food Cost API also creates this table for existing installations.
CREATE TABLE IF NOT EXISTS food_cost_exclusions (
    product_code VARCHAR(100) NOT NULL PRIMARY KEY,
    product_name VARCHAR(255) NULL,
    note VARCHAR(500) NULL,
    updated_by VARCHAR(64) NULL,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS set_menu_items (
    set_code VARCHAR(100) NOT NULL,
    line_no SMALLINT UNSIGNED NOT NULL,
    product_code VARCHAR(100) NOT NULL,
    choice_group VARCHAR(50) NULL,
    quantity DECIMAL(15,3) NOT NULL DEFAULT 1,
    PRIMARY KEY (set_code, line_no),
    CONSTRAINT fk_set_menu_items_set FOREIGN KEY (set_code) REFERENCES set_menus (set_code) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Detected sets (rows followed by ** components) that an admin marked as not a set menu.
CREATE TABLE IF NOT EXISTS set_menu_not_sets (
    product_code VARCHAR(100) NOT NULL PRIMARY KEY,
    product_name VARCHAR(255) NULL,
    updated_by VARCHAR(64) NULL,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Order templates: where each material is ordered from (orderfrom = ck, store, market, weekly, supplier).
-- ck/store/market/weekly are synced daily from POS (app.jobs.pos_order_template_job, rewritten only when the
-- template hash changes); supplier rows are maintained by portal admins (source = 'MANUAL').
CREATE TABLE IF NOT EXISTS order_template_items (
    orderfrom VARCHAR(20) NOT NULL,
    material_code VARCHAR(100) NOT NULL,
    material_name VARCHAR(255) NULL,
    material_unit VARCHAR(50) NULL,
    source VARCHAR(10) NOT NULL,
    pos_document_id INT NULL,
    line_no SMALLINT UNSIGNED NULL,
    note VARCHAR(500) NULL,
    first_seen_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_by VARCHAR(64) NULL,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (orderfrom, material_code),
    KEY idx_order_template_items_material (material_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS order_template_sync (
    orderfrom VARCHAR(20) NOT NULL PRIMARY KEY,
    content_hash CHAR(64) NOT NULL,
    item_count INT NOT NULL,
    checked_at DATETIME NOT NULL,
    changed_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS order_template_changes (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    orderfrom VARCHAR(20) NOT NULL,
    material_code VARCHAR(100) NOT NULL,
    change_type VARCHAR(10) NOT NULL,
    old_name VARCHAR(255) NULL,
    new_name VARCHAR(255) NULL,
    old_unit VARCHAR(50) NULL,
    new_unit VARCHAR(50) NULL,
    changed_by VARCHAR(64) NULL,
    changed_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    KEY idx_order_template_changes_at (changed_at),
    KEY idx_order_template_changes_material (material_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Admin's choice for a material that appears in several templates.
CREATE TABLE IF NOT EXISTS material_order_sources (
    material_code VARCHAR(100) NOT NULL PRIMARY KEY,
    orderfrom VARCHAR(20) NOT NULL,
    updated_by VARCHAR(64) NULL,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Manual source for a document material that has no order template.
CREATE TABLE IF NOT EXISTS material_order_manual_sources (
    material_code VARCHAR(100) NOT NULL PRIMARY KEY,
    material_name VARCHAR(255) NULL,
    material_unit VARCHAR(50) NULL,
    orderfrom VARCHAR(20) NOT NULL,
    updated_by VARCHAR(64) NULL,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- One row per material for Excel Power Query (same SQL as OrderTemplateRepository.materials).
CREATE OR REPLACE VIEW material_order_from AS
SELECT g.material_code,
       COALESCE(c.material_name, g.material_name) AS material_name,
       COALESCE(c.material_unit, g.material_unit) AS material_unit,
       CASE WHEN c.orderfrom IS NOT NULL THEN c.orderfrom WHEN g.orderfrom_count = 1 THEN g.orderfrom_options END AS orderfrom,
       CASE WHEN c.orderfrom IS NOT NULL THEN 'SELECTED' WHEN g.orderfrom_count = 1 THEN 'SINGLE' ELSE 'UNRESOLVED' END AS orderfrom_status,
       g.orderfrom_count, g.orderfrom_options,
       s.orderfrom AS selected_orderfrom, s.updated_by AS selected_by, s.updated_at AS selected_at
FROM (SELECT material_code,
             SUBSTRING_INDEX(GROUP_CONCAT(material_name ORDER BY FIELD(orderfrom, 'ck', 'store', 'market', 'weekly', 'supplier') SEPARATOR '\n'), '\n', 1) AS material_name,
             SUBSTRING_INDEX(GROUP_CONCAT(material_unit ORDER BY FIELD(orderfrom, 'ck', 'store', 'market', 'weekly', 'supplier') SEPARATOR '\n'), '\n', 1) AS material_unit,
             COUNT(*) AS orderfrom_count,
             GROUP_CONCAT(orderfrom ORDER BY FIELD(orderfrom, 'ck', 'store', 'market', 'weekly', 'supplier') SEPARATOR ',') AS orderfrom_options
      FROM order_template_items GROUP BY material_code) g
LEFT JOIN material_order_sources s ON s.material_code = g.material_code
LEFT JOIN order_template_items c ON c.material_code = s.material_code AND c.orderfrom = s.orderfrom
UNION ALL
SELECT m.material_code, m.material_name, m.material_unit, m.orderfrom, 'MANUAL',
       1, m.orderfrom, m.orderfrom, m.updated_by, m.updated_at
FROM material_order_manual_sources m
WHERE NOT EXISTS (SELECT 1 FROM order_template_items t WHERE t.material_code = m.material_code);

-- orderfrom per material per month (Bangkok). Upserted daily for the current month by the job and on admin edits;
-- rows are never deleted, so a closed month keeps the last value it had in that month.
CREATE TABLE IF NOT EXISTS material_order_from_monthly (
    year SMALLINT UNSIGNED NOT NULL,
    month TINYINT UNSIGNED NOT NULL,
    material_code VARCHAR(100) NOT NULL,
    material_name VARCHAR(255) NULL,
    material_unit VARCHAR(50) NULL,
    orderfrom VARCHAR(20) NULL,
    orderfrom_status VARCHAR(10) NOT NULL,
    orderfrom_options VARCHAR(100) NULL,
    first_seen_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (year, month, material_code),
    KEY idx_material_order_from_monthly_material (material_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Document lines with the orderfrom of their material in the document's month (NULL when not snapshotted).
CREATE OR REPLACE VIEW document_transactions_order_from AS
SELECT d.*, s.orderfrom, s.orderfrom_status, s.orderfrom_options
FROM document_transactions d
LEFT JOIN material_order_from_monthly s
  ON s.year = YEAR(d.document_date) AND s.month = MONTH(d.document_date) AND s.material_code = d.material_code;

CREATE TABLE IF NOT EXISTS ending_template (
    material_code VARCHAR(15) NOT NULL,
    material_name VARCHAR(255) NOT NULL,
    productgroup VARCHAR(100),
    productdept VARCHAR(100),
    department_template VARCHAR(25) NOT NULL,
    template_date DATE NOT NULL,
    PRIMARY KEY (template_date, department_template, material_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Recipe identity. A recipe can have many versions over time.
-- CENTRAL_KITCHEN always produces an output material.
-- BRANCH may produce an output material or be a menu recipe (output_material_code = NULL).
-- branch_key = NULL means a standard recipe for every branch.
CREATE TABLE IF NOT EXISTS recipes (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    recipe_code VARCHAR(50) NOT NULL,
    recipe_type ENUM('CENTRAL_KITCHEN', 'BRANCH') NOT NULL,
    branch_key VARCHAR(2) NULL,
    output_material_code VARCHAR(50) NULL,
    branch_scope VARCHAR(2)
        GENERATED ALWAYS AS (COALESCE(branch_key, '')) STORED,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_by VARCHAR(100) NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
        ON UPDATE CURRENT_TIMESTAMP(6),

    PRIMARY KEY (id),
    UNIQUE KEY uq_recipes_code (recipe_code),
    UNIQUE KEY uq_recipes_output_scope (output_material_code, branch_scope),
    KEY ix_recipes_branch (branch_key),
    KEY ix_recipes_type_scope_active (recipe_type, branch_scope, is_active),

    CONSTRAINT fk_recipes_branch
        FOREIGN KEY (branch_key)
        REFERENCES shopinfo (branchkey),

    CONSTRAINT chk_recipes_code
        CHECK (CHAR_LENGTH(TRIM(recipe_code)) > 0),

    CONSTRAINT chk_recipes_output_code
        CHECK (
            output_material_code IS NULL
            OR CHAR_LENGTH(TRIM(output_material_code)) > 0
        ),

    CONSTRAINT chk_recipes_type_output
        CHECK (
            (
                recipe_type = 'CENTRAL_KITCHEN'
                AND branch_key IS NULL
                AND output_material_code IS NOT NULL
            )
            OR recipe_type = 'BRANCH'
        )
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;


-- Immutable published versions. Drafts may be edited; published content is never edited.
-- A recipe has at most one draft at a time.
CREATE TABLE IF NOT EXISTS recipe_versions (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    recipe_id BIGINT UNSIGNED NOT NULL,
    version_no INT UNSIGNED NOT NULL,
    recipe_name VARCHAR(255) NOT NULL,
    status ENUM('DRAFT', 'PUBLISHED', 'DISCARDED') NOT NULL DEFAULT 'DRAFT',
    effective_from DATE NULL,
    output_quantity DECIMAL(18,6) NOT NULL,
    output_unit_code VARCHAR(50) NOT NULL,
    formula_schema_version SMALLINT UNSIGNED NOT NULL DEFAULT 1,
    formula_json JSON NOT NULL,
    copied_from_version_id BIGINT UNSIGNED NULL,
    change_note VARCHAR(1000) NULL,
    lock_version INT UNSIGNED NOT NULL DEFAULT 1,
    draft_recipe_id BIGINT UNSIGNED
        GENERATED ALWAYS AS (
            CASE WHEN status = 'DRAFT' THEN recipe_id ELSE NULL END
        ) STORED,

    created_by VARCHAR(100) NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
        ON UPDATE CURRENT_TIMESTAMP(6),
    published_by VARCHAR(100) NULL,
    published_at DATETIME(6) NULL,
    discarded_by VARCHAR(100) NULL,
    discarded_at DATETIME(6) NULL,
    discard_reason VARCHAR(1000) NULL,

    PRIMARY KEY (id),
    UNIQUE KEY uq_recipe_versions_no (recipe_id, version_no),
    UNIQUE KEY uq_recipe_versions_effective (recipe_id, effective_from),
    UNIQUE KEY uq_recipe_versions_one_draft (draft_recipe_id),
    KEY ix_recipe_versions_lookup (recipe_id, status, effective_from),
    KEY ix_recipe_versions_copied_from (copied_from_version_id),

    CONSTRAINT fk_recipe_versions_recipe
        FOREIGN KEY (recipe_id)
        REFERENCES recipes (id),

    CONSTRAINT fk_recipe_versions_copied_from
        FOREIGN KEY (copied_from_version_id)
        REFERENCES recipe_versions (id),

    CONSTRAINT chk_recipe_versions_no
        CHECK (version_no > 0),

    CONSTRAINT chk_recipe_versions_lock
        CHECK (lock_version > 0),

    CONSTRAINT chk_recipe_versions_name
        CHECK (CHAR_LENGTH(TRIM(recipe_name)) > 0),

    CONSTRAINT chk_recipe_versions_output
        CHECK (
            output_quantity > 0
            AND CHAR_LENGTH(TRIM(output_unit_code)) > 0
        ),

    CONSTRAINT chk_recipe_versions_formula
        CHECK (
            JSON_TYPE(formula_json) = 'OBJECT'
            AND COALESCE(
                JSON_TYPE(JSON_EXTRACT(formula_json, '$.ingredients')),
                ''
            ) = 'ARRAY'
        ),

    CONSTRAINT chk_recipe_versions_status
        CHECK (
            (
                status = 'DRAFT'
                AND effective_from IS NULL
                AND published_by IS NULL
                AND published_at IS NULL
                AND discarded_by IS NULL
                AND discarded_at IS NULL
            )
            OR (
                status = 'PUBLISHED'
                AND effective_from IS NOT NULL
                AND published_by IS NOT NULL
                AND published_at IS NOT NULL
                AND discarded_by IS NULL
                AND discarded_at IS NULL
            )
            OR (
                status = 'DISCARDED'
                AND effective_from IS NULL
                AND discarded_by IS NOT NULL
                AND discarded_at IS NOT NULL
            )
        )
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;


-- Search index built from recipe_versions.formula_json.ingredients.
-- Rebuild it in the same transaction whenever a draft formula is saved.
CREATE TABLE IF NOT EXISTS recipe_version_materials (
    recipe_version_id BIGINT UNSIGNED NOT NULL,
    line_no INT UNSIGNED NOT NULL,
    material_code VARCHAR(50) NOT NULL,

    PRIMARY KEY (recipe_version_id, line_no),
    KEY ix_recipe_version_materials_code (material_code, recipe_version_id),

    CONSTRAINT fk_recipe_version_materials_version
        FOREIGN KEY (recipe_version_id)
        REFERENCES recipe_versions (id),

    CONSTRAINT chk_recipe_version_materials_line
        CHECK (line_no > 0),

    CONSTRAINT chk_recipe_version_materials_code
        CHECK (CHAR_LENGTH(TRIM(material_code)) > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;


-- Append-only cost snapshots.
-- cost_branch_key = NULL means no branch-specific context.
CREATE TABLE IF NOT EXISTS recipe_costings (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    recipe_version_id BIGINT UNSIGNED NOT NULL,
    cost_branch_key VARCHAR(2) NULL,
    cost_branch_scope VARCHAR(2)
        GENERATED ALWAYS AS (COALESCE(cost_branch_key, '')) STORED,
    cost_date DATE NOT NULL,
    costing_method ENUM('LATEST_EFFECTIVE') NOT NULL DEFAULT 'LATEST_EFFECTIVE',
    calculation_version VARCHAR(30) NOT NULL,
    trigger_type ENUM(
        'PUBLISH',
        'PRICE_CHANGE',
        'UPSTREAM_RECIPE',
        'MANUAL',
        'RECALCULATION'
    ) NOT NULL,
    currency CHAR(3) NOT NULL DEFAULT 'THB',
    material_cost DECIMAL(24,8) NOT NULL,
    additional_cost DECIMAL(24,8) NOT NULL DEFAULT 0,
    total_cost DECIMAL(24,8)
        GENERATED ALWAYS AS (material_cost + additional_cost) STORED,
    output_quantity DECIMAL(18,6) NOT NULL,
    output_unit_code VARCHAR(50) NOT NULL,
    unit_cost DECIMAL(24,8) NOT NULL,
    details_json JSON NOT NULL,
    calculated_by VARCHAR(100) NOT NULL,
    calculated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),

    PRIMARY KEY (id),
    KEY ix_recipe_costings_latest (
        recipe_version_id,
        cost_branch_scope,
        cost_date,
        calculated_at,
        id
    ),
    KEY ix_recipe_costings_branch (cost_branch_key),

    CONSTRAINT fk_recipe_costings_version
        FOREIGN KEY (recipe_version_id)
        REFERENCES recipe_versions (id),

    CONSTRAINT fk_recipe_costings_branch
        FOREIGN KEY (cost_branch_key)
        REFERENCES shopinfo (branchkey),

    CONSTRAINT chk_recipe_costings_amounts
        CHECK (
            material_cost >= 0
            AND additional_cost >= 0
            AND output_quantity > 0
            AND unit_cost >= 0
        ),

    CONSTRAINT chk_recipe_costings_currency
        CHECK (currency = 'THB'),

    CONSTRAINT chk_recipe_costings_calculation_version
        CHECK (CHAR_LENGTH(TRIM(calculation_version)) > 0),

    CONSTRAINT chk_recipe_costings_details
        CHECK (JSON_TYPE(details_json) = 'OBJECT')
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;


-- Reliable handoff from MySQL costing to MongoDB ingredient_prices.
-- Only central kitchen output costs are published in the first phase.
CREATE TABLE IF NOT EXISTS recipe_outbox (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    event_key VARCHAR(150) NOT NULL,
    event_type ENUM('PUBLISH_MATERIAL_PRICE') NOT NULL,
    recipe_costing_id BIGINT UNSIGNED NOT NULL,
    material_code VARCHAR(50) NOT NULL,
    effective_date DATE NOT NULL,
    payload_json JSON NOT NULL,
    status ENUM('PENDING', 'PROCESSING', 'COMPLETED', 'FAILED') NOT NULL DEFAULT 'PENDING',
    attempts INT UNSIGNED NOT NULL DEFAULT 0,
    next_attempt_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    locked_at DATETIME(6) NULL,
    last_error VARCHAR(2000) NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
        ON UPDATE CURRENT_TIMESTAMP(6),
    processed_at DATETIME(6) NULL,

    PRIMARY KEY (id),
    UNIQUE KEY uq_recipe_outbox_event_key (event_key),
    KEY ix_recipe_outbox_ready (status, next_attempt_at, id),
    KEY ix_recipe_outbox_material_date (material_code, effective_date, id),
    KEY ix_recipe_outbox_costing (recipe_costing_id),

    CONSTRAINT fk_recipe_outbox_costing
        FOREIGN KEY (recipe_costing_id)
        REFERENCES recipe_costings (id),

    CONSTRAINT chk_recipe_outbox_payload
        CHECK (JSON_TYPE(payload_json) = 'OBJECT'),

    CONSTRAINT chk_recipe_outbox_processing
        CHECK (
            (status = 'PROCESSING' AND locked_at IS NOT NULL)
            OR (status <> 'PROCESSING' AND locked_at IS NULL)
        ),

    CONSTRAINT chk_recipe_outbox_completed
        CHECK (
            (status = 'COMPLETED' AND processed_at IS NOT NULL)
            OR (status <> 'COMPLETED' AND processed_at IS NULL)
        )
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS stock_only(
    payment_type VARCHAR(50) NOT NULL,
    product_group VARCHAR(50) NOT NULL,
    product_dept VARCHAR(50) NOT NULL,
    document_date DATE NOT NULL,
    branch_key VARCHAR(2) NOT NULL,
    line_no INT UNSIGNED NOT NULL,
    product_code VARCHAR(10) NULL,
    product_name VARCHAR(255) NOT NULL,
    qty INT NOT NULL,
    price DECIMAL(10,2) NOT NULL,
    total_price DECIMAL(10,2) NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
        ON UPDATE CURRENT_TIMESTAMP(6),

    PRIMARY KEY (branch_key, line_no, document_date),
    KEY ix_stock_only_branch_date (branch_key, line_no, document_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS stock_only_import_status (
    branch_key VARCHAR(2) NOT NULL,
    document_date DATE NOT NULL,
    row_count INT UNSIGNED NOT NULL DEFAULT 0,
    completed_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (branch_key, document_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
