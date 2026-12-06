-- Recipe costing tables (see docs/recipe-costing/README.md).
-- Safe to re-run: existing tables are left unchanged. Requires shopinfo.
-- docker compose exec -T db sh -c 'mysql -u"$MYSQL_USER" -p"$MYSQL_PASSWORD" "$MYSQL_DATABASE"' < db/mysql/migrate_recipes.sql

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
