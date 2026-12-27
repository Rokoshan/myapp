# ระบบสูตรอาหารและต้นทุน (Recipe Costing)

เอกสารนี้อธิบายการออกแบบระบบจัดการสูตรอาหารของ Central Kitchen และ Branch เพื่อคำนวณ Food Cost และต้นทุนของ Material ที่ผลิตจากครัวกลาง

> **สถานะ:** มีตาราง ([migrate_recipes.sql](../../db/mysql/migrate_recipes.sql)), API (`app/recipe_api.py`) และหน้าเว็บ (`frontend/`) แล้ว และคำนวณต้นทุนใหม่อัตโนมัติเมื่อราคาวัตถุดิบเปลี่ยน และนำเข้าสูตรจาก Excel เป็นร่างได้
> Schema ในเอกสารนี้ทดสอบการสร้างตารางและ Constraint หลักกับ MySQL 8.4.0 แล้ว

## เป้าหมาย

- เก็บสูตรอาหารเป็นเวอร์ชัน และดูประวัติย้อนหลังได้
- รองรับสูตรของ Central Kitchen และ Branch
- ใช้วัตถุดิบและราคาจาก MongoDB (`ingredients`, `ingredient_prices`)
- คำนวณต้นทุนตามวันที่ที่สูตรและราคามีผล
- ส่งต้นทุนผลผลิตของครัวกลางไปเป็นราคา Material ได้อย่างปลอดภัย
- แยก "สูตรเปลี่ยน" ออกจาก "ราคาวัตถุดิบเปลี่ยน"

## สถาปัตยกรรม

```text
Browser (React + TypeScript + Vite)
        │  HTTPS
        ▼
Nginx ── /api ──▶ FastAPI (app/api.py)
                     ├── MySQL   : สูตร เวอร์ชัน ผลต้นทุน และ Outbox
                     └── MongoDB : ingredients และ ingredient_prices
```

- Frontend เรียกผ่าน API ของ Backend เท่านั้น ไม่เชื่อมต่อฐานข้อมูลโดยตรง
- Backend เป็นผู้ตรวจสอบสูตร แปลงหน่วย เลือกราคา และคำนวณต้นทุน
- ใช้ `Decimal` ใน Backend สำหรับการคำนวณ ไม่ใช้ผลคำนวณจาก JavaScript เป็นค่าหลัก
- React รันบน Ubuntu ผ่าน Docker ได้ โดย Build เป็นไฟล์ Static แล้วให้ Nginx เสิร์ฟ
- หน้าเว็บใช้ Have a Zeed Portal Login ด้วย Username/Password และ session cookie แบบ HttpOnly
- กำหนดสิทธิ์รายคน `recipes.view` / `recipes.edit` / `recipes.publish` (เข้าถึงทุกสูตร); จัดการ Ingredients ได้เฉพาะ Admin
- Material Cost แสดงประวัติราคาวัตถุดิบรายเดือน เลือกทั้งหมดหรือเฉพาะรายการได้ด้วยสิทธิ์ `material_cost.view`
- การสร้างบัญชีผ่านคำสั่ง, การเก็บบัญชีถาวร และวิธีตั้งค่า HTTPS ดู [Frontend README](../../../frontend/README.md)

## ประเภทสูตร

| ประเภท | `branch_key` | `output_material_code` | ตัวอย่าง |
|---|---|---|---|
| `CENTRAL_KITCHEN` | `NULL` เสมอ | ต้องมี | น้ำซอสที่ครัวกลางผลิตส่งสาขา |
| `BRANCH` ผลิต Material | `NULL` หรือรหัสสาขา | มี | ซอสที่สาขาทำไว้ใช้ต่อ |
| `BRANCH` เมนูอาหาร | `NULL` หรือรหัสสาขา | `NULL` | ตำไทย |

- `branch_key = NULL` ในสูตร `BRANCH` หมายถึงสูตรมาตรฐานสำหรับทุกสาขา
- `branch_key` ที่มีค่า หมายถึงสูตรเฉพาะสาขา

### กติกาผู้ผลิต Material

| สูตรที่มีอยู่ | สร้างสูตรใหม่ | ผลลัพธ์ |
|---|---|---|
| ครัวกลางผลิต `SAUCE-A` | สูตรสาขามาตรฐานผลิต `SAUCE-A` | ไม่อนุญาต (Database) |
| สูตรสาขามาตรฐานผลิต `SAUCE-B` | สูตรเฉพาะสาขา 01 ผลิต `SAUCE-B` | อนุญาต |
| สาขา 01 ผลิต `SAUCE-B` | สาขา 01 สร้างอีกสูตรผลิต `SAUCE-B` | ไม่อนุญาต (Database) |
| ครัวกลางผลิต `SAUCE-A` | สูตรเฉพาะสาขา 01 ผลิต `SAUCE-A` | ไม่อนุญาต (ต้องตรวจใน Backend) |
| เมนูไม่มี Output Material | เมนูอื่นไม่มี Output Material | อนุญาต |

ลำดับการเลือกผู้ผลิต Material เมื่อคำนวณสูตรของสาขา:

1. สูตรเฉพาะสาขานั้น
2. สูตรมาตรฐานของสาขา หรือสูตรครัวกลาง
3. ราคาวัตถุดิบจาก `ingredient_prices`

## ตาราง

```text
shopinfo
   │
recipes ───────────────────────┐
   │                           │
recipe_versions                │
   ├── recipe_version_materials│
   └── recipe_costings ────────┘
           │
      recipe_outbox ──▶ MongoDB ingredient_prices
```

| ตาราง | หน้าที่ |
|---|---|
| `recipes` | ตัวตนของสูตร ไม่เปลี่ยนเมื่อมีเวอร์ชันใหม่ |
| `recipe_versions` | สูตรแต่ละเวอร์ชัน และส่วนผสมใน `formula_json` |
| `recipe_version_materials` | ดัชนีสำหรับค้นหาว่าสูตรใดใช้ Material ใด สร้างจาก `formula_json` |
| `recipe_costings` | ผลคำนวณต้นทุนแบบเพิ่มต่อท้าย ไม่แก้ทับ |
| `recipe_outbox` | งานส่งต้นทุนผลผลิตครัวกลางไป MongoDB พร้อมลองใหม่ได้ |

## สถานะของเวอร์ชันสูตร

```text
DRAFT ──Publish──▶ PUBLISHED
  │                    │
  └──Discard──▶ DISCARDED ◀──Discard (เฉพาะเวอร์ชันที่ยังไม่ถึงวันที่มีผล)
```

| สถานะ | แก้ไขได้ | `effective_from` |
|---|---|---|
| `DRAFT` | ได้ | `NULL` |
| `PUBLISHED` | ไม่ได้ | ต้องมี |
| `DISCARDED` | ไม่ได้ | `NULL` |

- หนึ่งสูตรมี `DRAFT` ได้ครั้งละหนึ่งเวอร์ชัน
- หนึ่งสูตรมีเวอร์ชันที่มีผลได้หนึ่งเวอร์ชันต่อวัน
- หากเวอร์ชันที่ Publish แล้วต้องเปลี่ยน ให้สร้างเวอร์ชันใหม่
- ราคาวัตถุดิบเปลี่ยนโดยสูตรไม่เปลี่ยน ให้เพิ่ม `recipe_costings` ใหม่ ไม่สร้างสูตรเวอร์ชันใหม่

## รูปแบบ `formula_json`

ตัวเลขทศนิยมเก็บเป็น String เพื่อรักษาความแม่นยำ และเก็บ Snapshot ชื่อกับหน่วยไว้เพื่อให้ประวัติไม่เปลี่ยนตามข้อมูล MongoDB ที่ถูกแก้ภายหลัง

```json
{
  "ingredients": [
    {
      "lineNo": 1,
      "materialCode": "RAW-PAPAYA",
      "materialName": "มะละกอเส้น",
      "quantity": "150",
      "unitCode": "G",
      "baseUnit": "G",
      "factorToBase": "1",
      "yieldFactor": "0.8",
      "note": null
    }
  ],
  "instructions": [],
  "note": null
}
```

- `quantity` คือปริมาณวัตถุดิบที่ใช้ได้จริงในสูตร (หลังตัดแต่ง)
- `yieldFactor` (ไม่บังคับ, มากกว่า 0 ถึง 1, ว่าง/ไม่มี = 1) คือสัดส่วนที่ใช้ได้จริงของวัตถุดิบที่ซื้อ เช่น มะละกอปอกแล้วเหลือ 80% = `0.8`
- `recipe_versions.output_quantity` คือปริมาณผลผลิตใช้ได้จริงหลังผลิต
- ราคาไม่อยู่ใน `formula_json` แต่บันทึกใน `recipe_costings.details_json`

## Schema (MySQL 8.4)

ต้องสร้างหลังตาราง `shopinfo` และ Charset/Collation ของ `shopinfo.branchkey` ต้องตรงกับ `recipes.branch_key` และ `recipe_costings.cost_branch_key`

```sql
-- Recipe identity. A recipe can have many versions over time.
-- CENTRAL_KITCHEN always produces an output material.
-- BRANCH may produce an output material or be a menu recipe (output_material_code = NULL).
-- branch_key = NULL means a standard recipe for every branch.
CREATE TABLE recipes (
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
CREATE TABLE recipe_versions (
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
CREATE TABLE recipe_version_materials (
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
CREATE TABLE recipe_costings (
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
CREATE TABLE recipe_outbox (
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
```

## กติกาที่ Backend ต้องควบคุม

Database Constraint ตรวจได้เฉพาะกฎพื้นฐาน กติกาต่อไปนี้ต้องอยู่ใน Backend:

1. **ตรวจข้อมูล MongoDB** — `output_material_code` และ Material ทุกบรรทัดต้องมีใน `ingredients` และหน่วยต้องแปลงเป็นหน่วยฐานได้
2. **หน่วยผลผลิต** — สูตรที่มี Output Material ต้องใช้หน่วยของ Material นั้น ส่วนเมนูอาหารใช้หน่วยจำนวนเสิร์ฟที่กำหนด เช่น `PORTION`
3. **Publish** — ต้องมีวัตถุดิบอย่างน้อยหนึ่งรายการ ตรวจ `lock_version` และตรวจว่าไม่มีสูตรอ้างอิงวน
4. **แก้ไขได้เฉพาะ Draft** — เวอร์ชันที่ Publish แล้วห้ามแก้ `formula_json`
5. **เลขเวอร์ชัน** — Lock แถว `recipes` ด้วย `SELECT ... FOR UPDATE` แล้วใช้เลขถัดไปใน Transaction เดียวกัน
6. **ดัชนีวัตถุดิบ** — บันทึก `formula_json` และสร้าง `recipe_version_materials` ใหม่ใน Transaction เดียวกัน
7. **Discard** — เวอร์ชันที่ Publish แล้ว Discard ได้เฉพาะก่อนวันที่มีผล และต้องยังไม่ถูกใช้ส่งต้นทุนต่อ
8. **ผู้ผลิตซ้ำ** — Material ของครัวกลางห้ามมีสูตรเฉพาะสาขาผลิต Material เดียวกัน
9. **บริบทสาขาของต้นทุน** — สูตรครัวกลางใช้ `cost_branch_key = NULL`; สูตรเฉพาะสาขาต้องใช้สาขาของตัวเอง
10. **ราคาไม่ครบ** — ห้ามบันทึกต้นทุนสมบูรณ์โดยใช้ราคาศูนย์แทนราคาที่หาไม่พบ
11. **ราคาย้อนหลัง** — เมื่อราคามีผลวันที่ D ต้องคำนวณผลต้นทุนที่ได้รับผลกระทบตั้งแต่ D จนถึงก่อนราคาถัดไปของ Material นั้น

## การคำนวณ

```text
ต้นทุนบรรทัด            = ปริมาณ × factorToBase ÷ yieldFactor × ราคาต่อหน่วยฐาน
ราคาต่อหน่วยฐาน         = price.amount ÷ baseQuantity
ต้นทุนต่อหน่วยผลผลิต    = (material_cost + additional_cost) ÷ output_quantity
Food Cost %            = ต้นทุนต่อจาน ÷ ราคาขายไม่รวม VAT × 100
```

ราคาที่ใช้คือราคาล่าสุดใน `ingredient_prices` ที่มี `effectiveAt` ไม่เกิน `cost_date` เช่นเดียวกับ [update_document_prices.py](../../app/services/update_document_prices.py)

`details_json` ควรเก็บอย่างน้อย:

- ปริมาณ หน่วย และอัตราแปลงหน่วยที่ใช้จริง
- MongoDB Price ID วันที่มีผล และค่าราคา Snapshot
- ราคาต่อหน่วยฐานและต้นทุนแต่ละบรรทัด
- สูตรเวอร์ชันและ Costing ID ต้นทาง หากใช้ผลผลิตจากสูตรอื่น
- รายละเอียดค่าใช้จ่ายเพิ่มเติม

## Query หลัก

### เลือกเวอร์ชันสูตรตามวันที่

```sql
SELECT id, version_no, effective_from
FROM recipe_versions
WHERE recipe_id = :recipe_id
  AND status = 'PUBLISHED'
  AND effective_from <= :business_date
ORDER BY effective_from DESC
LIMIT 1;
```

### เลือกต้นทุนล่าสุดของเวอร์ชันและสาขา

```sql
SELECT *
FROM recipe_costings
WHERE recipe_version_id = :recipe_version_id
  AND cost_branch_scope = COALESCE(:branch_key, '')
  AND cost_date <= :business_date
ORDER BY cost_date DESC, calculated_at DESC, id DESC
LIMIT 1;
```

หากไม่มีผลเฉพาะสาขา Backend จึงถอยไปใช้ผลมาตรฐาน (`cost_branch_scope = ''`)

### ค้นหาสูตรที่ได้รับผลกระทบเมื่อราคาวัตถุดิบเปลี่ยน

```sql
SELECT DISTINCT rv.id, rv.recipe_id, rv.version_no, rv.effective_from
FROM recipe_version_materials rvm
JOIN recipe_versions rv ON rv.id = rvm.recipe_version_id
WHERE rvm.material_code = :material_code
  AND rv.status = 'PUBLISHED';
```

## ตัวอย่าง: เมนูตำไทยใช้ทุกสาขา

```text
28 ธ.ค. 2026   Publish V1 มีผล 1 ม.ค. 2027
10 ก.พ. 2027   ราคามะนาวเปลี่ยน → เพิ่มผลต้นทุนของ V1 ใหม่
20 ก.พ. 2027   Publish V2 มีผล 1 มี.ค. 2027
```

### 1. สร้างตัวสูตรครั้งเดียว

| id | recipe_code | recipe_type | branch_key | output_material_code |
|---:|---|---|---|---|
| 101 | `BR-SOMTAM-THAI` | `BRANCH` | `NULL` | `NULL` |

### 2. V1 มีผล 1 มกราคม 2027

| วัตถุดิบ | ใช้ | ราคา | ต้นทุน |
|---|---:|---:|---:|
| มะละกอเส้น | 150 G | 25 บาท/KG | 3.75 |
| มะเขือเทศ | 40 G | 40 บาท/KG | 1.60 |
| มะนาว | 20 G | 60 บาท/KG | 1.20 |
| น้ำปลา | 15 ML | 35 บาท/700 ML | 0.75 |
| น้ำตาลปี๊บ | 20 G | 50 บาท/KG | 1.00 |
| ถั่วลิสง | 10 G | 120 บาท/KG | 1.20 |
| **รวม** | | | **9.50** |

### 3. ราคามะนาวเปลี่ยนเป็น 80 บาท/KG วันที่ 10 กุมภาพันธ์

สูตรยังเป็น V1 แต่เพิ่มผลคำนวณใหม่:

| recipe_version | cost_date | total_cost |
|---|---|---:|
| V1 | 2027-01-01 | 9.50 |
| V1 | 2027-02-10 | 9.90 |

### 4. V2 มีผล 1 มีนาคม 2027

คัดลอกจาก V1 แล้วเพิ่มมะละกอเป็น 180 G ลดถั่วลิสงเป็น 8 G และเพิ่มกุ้งแห้ง 5 G (600 บาท/KG) ต้นทุนรวม **13.41 บาท/จาน**

| วันที่ใช้งาน | สูตรที่ใช้ | ต้นทุน |
|---|---|---:|
| 15 ม.ค. 2027 | V1 | 9.50 |
| 28 ก.พ. 2027 | V1 | 9.90 |
| 1 มี.ค. 2027 | V2 | 13.41 |

Food Cost % เมื่อขาย 60 บาทรวม VAT 7%: `9.50 ÷ (60 ÷ 1.07) × 100 = 16.94%`

## API

ทุก Endpoint ต้องส่ง Header `X-API-Key` ตรงกับ `RECIPE_ADMIN_API_KEY` และส่ง `X-Recipe-User` เพื่อบันทึกชื่อผู้ทำรายการได้ (ค่าเริ่มต้น `recipe-web`) โค้ดอยู่ที่ `app/recipe_api.py`, `app/services/recipe_service.py`, `app/services/recipe_costing.py` และ `app/repositories/recipe_repository.py`

| Method | Endpoint | ใช้ทำอะไร |
|---|---|---|
| `GET` | `/api/v1/recipe-lookups/branches` | รายชื่อสาขาจาก `shopinfo` |
| `GET` | `/api/v1/recipe-lookups/ingredients?q=&codes=&limit=` | ค้นหาวัตถุดิบใน MongoDB |
| `GET` | `/api/v1/recipes?q=&recipe_type=&branch_key=&active=&page=&page_size=` | รายการสูตร |
| `POST` | `/api/v1/recipes` | สร้างตัวสูตร |
| `GET` | `/api/v1/recipes/{recipe_id}` | สูตรพร้อมทุกเวอร์ชัน |
| `POST` | `/api/v1/recipes/{recipe_id}/versions` | สร้าง Draft |
| `GET` | `/api/v1/recipes/{recipe_id}/cost?date=&branch=` | ดูต้นทุนตามวันที่และสาขา (คำนวณสด ไม่บันทึก) |
| `GET` | `/api/v1/recipe-versions/{version_id}` | ดูเวอร์ชัน |
| `PUT` | `/api/v1/recipe-versions/{version_id}` | แก้ Draft พร้อม `lock_version` |
| `POST` | `/api/v1/recipe-versions/{version_id}/copy` | คัดลอกเป็น Draft ใหม่ |
| `POST` | `/api/v1/recipe-versions/{version_id}/cost-preview` | คำนวณต้นทุนโดยไม่บันทึก |
| `POST` | `/api/v1/recipe-versions/{version_id}/publish` | Publish พร้อม `effective_from` บันทึกต้นทุน และส่งราคา Material |
| `POST` | `/api/v1/recipe-versions/{version_id}/discard` | ยกเลิก Draft หรือเวอร์ชันที่ยังไม่มีผล (ถ้าเคยส่งราคา Material จะลบราคานั้นและปรับราคาเอกสารใหม่) |
| `GET` | `/api/v1/recipe-drafts?recipe_type=` | ร่างที่รอการอนุมัติ (เฉพาะประเภทสูตรตามสิทธิ์ของผู้ใช้) พร้อม `lock_version` และวันที่มีผลล่าสุด |
| `POST` | `/api/v1/recipe-drafts/publish` | ปุ่ม **อนุมัติร่าง** ในหน้ารายการสูตร: `{"effective_from", "items": [{"version_id", "lock_version"}]}` (สูงสุด 200) ทุกร่างมีผลวันเดียวกัน Publish ทีละร่างตามกติกาเดียวกับ Publish ปกติ (ครัวกลางก่อน) ร่างที่ไม่สำเร็จแจ้งผลรายร่างโดยไม่กระทบร่างอื่น ต้องมีสิทธิ์ Publish และถ้ามีร่างนอกสิทธิ์ครัวกลาง/สาขาจะตอบ 403 โดยไม่ Publish เลย |
| `POST` | `/api/v1/recipe-versions/{version_id}/costings` | บันทึกต้นทุนใหม่ด้วยมือ เช่น หลังราคาวัตถุดิบเปลี่ยน |
| `GET` | `/api/v1/recipe-versions/{version_id}/image` | รูปเมนูของเวอร์ชัน (404 ถ้าไม่มี) |
| `POST` | `/api/v1/recipe-versions/{version_id}/image` | อัปโหลด/เปลี่ยนรูปเมนู (multipart field `file`) |
| `DELETE` | `/api/v1/recipe-versions/{version_id}/image` | ลบรูปเมนู |
| `GET` | `/api/v1/recipe-versions/{version_id}/pdf` | PDF สูตร 1 หน้า A4 ของเวอร์ชันที่บันทึกแล้ว (ไม่แสดงต้นทุน) |
| `GET` | `/api/v1/recipe-imports/template.xlsx` | ดาวน์โหลด Template Excel |
| `POST` | `/api/v1/recipe-imports/preview` | ตรวจไฟล์ Excel และคำนวณต้นทุนตัวอย่าง (ไม่บันทึก) |
| `POST` | `/api/v1/recipe-imports/commit` | ส่งไฟล์เดิมอีกครั้งเพื่อสร้างสูตร (ถ้าใหม่) และร่างของสูตรที่ถูกต้อง |

ตัวอย่างสร้าง Draft:

```json
{
  "recipe_name": "ตำไทย",
  "output_quantity": "1",
  "output_unit_code": "PORTION",
  "ingredients": [
    { "material_code": "RAW-PAPAYA", "quantity": "150", "unit_code": "G" },
    { "material_code": "RAW-LIME", "quantity": "20", "unit_code": "G" }
  ],
  "change_note": "สูตรเริ่มต้น"
}
```

ไม่ควรฝัง Admin API Key ไว้ใน React bundle หากมีผู้ใช้หลายคน ควรใช้ระบบ Login และกำหนดสิทธิ์ เช่น ผู้ดู ผู้แก้ไข และผู้อนุมัติ

## รูปเมนู

- ใส่ได้เฉพาะสูตร `BRANCH` ที่ไม่มี `output_material_code` (สูตรเมนู) เวอร์ชันละ 1 รูป
- แก้ไข/ลบได้เฉพาะเวอร์ชัน `DRAFT` (ต้องมีสิทธิ์ `recipes.edit`) เวอร์ชันที่ Publish แล้วรูปจะคงที่ตามเวอร์ชันนั้น
- คัดลอกเวอร์ชันเป็น Draft ใหม่จะคัดลอกรูปไปด้วย
- รองรับ JPG, PNG, WebP ไม่เกิน 5 MB ตรวจชนิดไฟล์จาก signature ของไฟล์ ไม่เชื่อนามสกุลหรือ content type ที่ส่งมา
- เก็บใน MongoDB GridFS bucket `recipe_images` ผูกด้วย `metadata.versionId` (= `recipe_versions.id`) ไม่ต้องเพิ่มตาราง MySQL
- `GET /recipe-versions/{id}` คืน `image` (`id`, `content_type`, `size`, `uploaded_at`, `uploaded_by`) หรือ `null` หน้าเว็บแสดงรูปจาก `.../image?v={image.id}` เพื่อให้รูปใหม่ได้ URL ใหม่ (cache 1 วัน)

## PDF สูตร

ปุ่ม PDF ในการ์ด "คำนวณต้นทุน" ของหน้าเวอร์ชัน ดาวน์โหลดสูตรของเวอร์ชันที่บันทึกแล้ว (ร่างต้องบันทึกก่อน) เป็น A4 แนวตั้ง 1 หน้า
สร้างที่ Backend ด้วย Playwright/Chromium (`app/services/recipe_pdf.py`, ฟอนต์ไทยจาก `fonts-thai-tlwg` ใน Docker image)

1. หัวกระดาษ: ชื่อสูตร ปริมาณผลผลิต หน่วยผลิต และรูปเมนูถ้ามี (ไม่แสดงต้นทุน)
2. ตารางวัตถุดิบ: รหัส, วัตถุดิบ, ปริมาณ, หน่วย, หน่วยใช้, หมายเหตุ
3. วิธีทำ และ 4. หมายเหตุ เป็นกรอบเสมอ (ว่างถ้าไม่มีข้อมูล) ขยายเต็มพื้นที่ที่เหลือของหน้า

สำหรับสูตรสาขา (`BRANCH`) แสดงโลโก้ด้านซ้ายบนเหนือชื่อสูตร และย้ายข้อมูลเหนือชื่อไปเป็นบรรทัดท้ายหน้า:
`{recipe_code} V{version_no} พิมพ์เมื่อ {วัน/เดือน/ปี ชั่วโมง:นาที} โดย {ชื่อผู้ใช้ที่กดพิมพ์}`
เช่น `BR-SOMTAM-THAI V2 พิมพ์เมื่อ 25/12/2026 18:30 โดย chef`
ไม่แสดงสถานะสูตร สาขา วันที่มีผล และรหัสผลผลิตในหัวกระดาษของสูตรสาขา; สูตรครัวกลางยังใช้รูปแบบเดิม

โลโก้ PDF สูตรสาขา: วางไฟล์ JPEG ชื่อ `haveazeed.jpg` หรือ `haveazeed.jpeg` ในโฟลเดอร์
[`backend/recipe-pdf`](../../recipe-pdf) บนเครื่องที่รัน Docker; Compose mount โฟลเดอร์นี้แบบอ่านอย่างเดียวไปที่
`/app/recipe-pdf` ใน container และกำหนด `RECIPE_PDF_LOGO_DIR` ให้ Backend อ่านจากที่นั่น
ถ้ามีทั้งสองไฟล์ ระบบเลือก `.jpg` ก่อน จึงแนะนำให้เก็บไว้เพียงไฟล์เดียว ชื่อไฟล์ต้องตรงตามตัวพิมพ์เล็ก
และเนื้อหาต้องเป็นรูป JPEG จริง

หลัง deploy Backend image ที่มีโค้ดรองรับและสร้าง API container ใหม่ด้วย `docker compose up -d api`
การแทนที่ไฟล์หรือสลับนามสกุลในโฟลเดอร์นี้จะมีผลกับ PDF ที่สร้างครั้งถัดไป โดยไม่ต้อง rebuild image หรือ restart container
ถ้าไม่พบไฟล์ทั้งสอง ระบบจะแจ้งข้อผิดพลาดและบันทึกรายละเอียดใน log
เมื่อรัน Backend โดยไม่ใช้ Compose จะอ่านจาก `app/templates` ตามปกติ หรือกำหนดตัวแปร `RECIPE_PDF_LOGO_DIR`
เป็นพาธโฟลเดอร์ที่ต้องการได้ รูปถูกฝังใน PDF โดยตรง ไม่กระทบรูปเมนูด้านขวา

ได้ 1 หน้าเสมอ: ถ้าเนื้อหายาวเกิน 1 หน้า จะย่อทั้งหน้าลง (ไม่มีขั้นต่ำ) ให้พอดีหน้าโดยไม่ตัดข้อมูลทิ้ง สูตรที่ยาวมากตัวอักษรจะเล็กมาก (ต่ำกว่า 40% จะเขียน warning ลง log)

## การนำเข้าจาก Excel

หน้าเว็บ `/recipe-imports` หรือ API `/api/v1/recipe-imports/*` (โค้ด `app/services/recipe_excel.py` และ `RecipeService.import_recipes`) ใช้ไฟล์ `.xlsx` ไม่เกิน 5 MB ที่มี 2 Sheet ดาวน์โหลด Template ได้จาก `GET /api/v1/recipe-imports/template.xlsx`

**`recipes`** หนึ่งแถวต่อหนึ่งสูตร (`recipe_code` ห้ามซ้ำในไฟล์)

| recipe_code | recipe_name | recipe_type | branch_key | output_material_code | output_quantity | output_unit_code | effective_from | instructions | note | change_note |
|---|---|---|---|---|---:|---|---|---|---|---|
| BR-SOMTAM-THAI | ตำไทย | BRANCH | | | 1 | PORTION | 2027-03-01 | ขั้นตอนละหนึ่งบรรทัด | | |

- 8 คอลัมน์แรกต้องมีในหัวตาราง ส่วน `instructions`, `note`, `change_note` ไม่บังคับ
- `effective_from` ไม่บังคับ ใช้เป็นวันที่คำนวณต้นทุนตัวอย่าง (ว่าง = วันนี้) และบันทึกเป็น "วันที่มีผลที่เสนอ" ใน `change_note` เมื่อไม่ได้ระบุ `change_note` เอง การ Publish ยังต้องเลือกวันที่มีผลจากหน้าสูตร
- คอลัมน์รหัสและหน่วยต้องเป็นข้อความ (Template ตั้ง Format เป็น Text) เพื่อเก็บเลขศูนย์นำหน้า

**`ingredients`**

| recipe_code | line_no | material_code | quantity | unit_code | yield | note |
|---|---:|---|---:|---|---:|---|
| BR-SOMTAM-THAI | 1 | RAW-PAPAYA | 180 | G | 0.8 | น้ำหนักหลังปอก |
| BR-SOMTAM-THAI | 2 | RAW-TOMATO | 40 | G | | |

- เรียงตาม `line_no` (ว่าง = ตามลำดับแถว) `line_no` ห้ามซ้ำในสูตรเดียวกัน `yield` และ `note` ไม่บังคับ
- `yield` คือสัดส่วนที่ใช้ได้จริง มากกว่า 0 ถึง 1 (ว่าง = 1) ต้นทุนคิดจาก `quantity ÷ yield` เช่น 180 G ที่ yield 0.8 คิดเป็นมะละกอที่ซื้อ 225 G
- ทุกแถวต้องมี `recipe_code` ที่อยู่ใน Sheet `recipes` มิฉะนั้นปฏิเสธทั้งไฟล์

ขั้นตอน:

1. Upload ไฟล์ไปที่ `preview`: Backend ตรวจรูปแบบไฟล์ กติกาเดียวกับการสร้างสูตร/ร่างผ่าน API (ประเภท สาขา ผู้ผลิต Material วัตถุดิบและหน่วยใน MongoDB จำนวน) และคำนวณต้นทุนตัวอย่าง
2. ผลแต่ละสูตรคือ `CREATE_RECIPE` (รหัสใหม่), `NEW_VERSION` (รหัสเดิม สร้างร่างเวอร์ชันถัดไป) หรือ `errors`
3. ยืนยันโดยส่งไฟล์เดิมไปที่ `commit`: Backend ตรวจซ้ำ แล้วสร้างสูตร (ถ้าใหม่) และ Draft ของแต่ละสูตรที่ถูกต้องใน Transaction ของสูตรนั้น
4. ผู้มีสิทธิ์ตรวจร่างและ Publish ตามปกติ (จึงส่งราคา Material และคำนวณสูตรที่เกี่ยวข้อง)

กติกา:

- สูตรที่มีข้อผิดพลาดถูกข้ามทั้งสูตร สูตรอื่นยังบันทึกได้ และไม่ Publish จาก Excel โดยตรง
- รหัสสูตรเดิมต้องมี `recipe_type`, `branch_key`, `output_material_code` ตรงกับเดิม (แก้ตัวสูตรจาก Excel ไม่ได้) และต้องไม่มีร่างค้างอยู่
- สูตรใหม่ในไฟล์เดียวกันที่ผลิต Material เดียวกันในขอบเขตที่ชนกัน จะผ่านเฉพาะสูตรแรก

## การส่งต้นทุนสูตรไป Material (MongoDB)

`ingredient_prices` ปัจจุบันไม่แยกราคาตามสาขา และ `reprice_material` ใช้ราคาเดียวกับเอกสารทุกสาขา จึงกำหนดขอบเขตดังนี้:

| ประเภทผลลัพธ์ | ส่งไป `ingredient_prices` | `source.type` |
|---|---|---|
| ผลผลิตครัวกลาง | ส่งผ่าน `recipe_outbox` | `central_kitchen_recipe` |
| Material จากสูตรสาขามาตรฐาน (`branch_key` ว่าง) | ส่งผ่าน `recipe_outbox` (ต้นทุนแบบไม่ระบุสาขา) | `branch_recipe` |
| Material จากสูตรเฉพาะสาขา | ไม่ส่ง ใช้จาก `recipe_costings` เพราะจะไปกระทบเอกสารของสาขาอื่น | - |
| ต้นทุนที่คำนวณระบุสาขา (`cost_branch_key`) | ไม่ส่ง | - |
| เมนูอาหาร | ไม่ส่ง | - |

ขั้นตอน:

1. บันทึก `recipe_costings` และ `recipe_outbox` ใน MySQL Transaction เดียวกัน
2. Worker อ่านงาน `PENDING` ด้วย `SELECT ... FOR UPDATE SKIP LOCKED`
3. ก่อนเขียน MongoDB ตรวจว่าผลต้นทุนในงานยังเป็นผลล่าสุดของ Material และวันที่นั้น
4. เขียนราคาด้วย `source.type` ตามตารางด้านบน และเก็บ `recipeCode`, `versionNo`, `recipeCostingId` ใน `source`
5. สำเร็จให้เป็น `COMPLETED`; ล้มเหลวให้เพิ่ม `attempts` และตั้ง `next_attempt_at` หรือเป็น `FAILED` เมื่อครบจำนวนครั้ง

ดัชนี `unique_source_daily_price` ใน MongoDB ทำให้ราคาจาก Source เดียวกันมีได้หนึ่งรายการต่อ Material ต่อวัน การประมวลผลงานซ้ำจึงแทนที่ราคาเดิม ไม่สร้างซ้ำ

ต้องตรวจกรณี Material ที่ผลิตจากสูตรมีราคา Manual หรือราคาจากใบรับสินค้าในวันเดียวกัน เพราะระบบปัจจุบันเลือกเอกสารที่บันทึกล่าสุด

ยังต้องตัดสินใจทางธุรกิจว่าสาขาใช้ **ต้นทุนผลิต** หรือ **ราคาส่ง** ที่รวมบรรจุภัณฑ์ ขนส่ง หรือส่วนเพิ่ม ตอนนี้ระบบส่ง **ต้นทุนผลิต** (`total_cost ÷ output_quantity`)

โดยค่าเริ่มต้น API จะประมวลผลงานใน Outbox ทันทีหลัง Publish แล้วเรียก `reprice_material` แบบเดียวกับ `update_material` ถ้าตั้ง `RECIPE_SYNC_CK_PRICES=false` งานจะค้างเป็น `PENDING` และต้องรัน:

```bash
docker compose exec api python -m app.services.recipe_service --process-outbox --limit 50
```

## คำนวณใหม่อัตโนมัติเมื่อราคาวัตถุดิบเปลี่ยน

เมื่อราคาวัตถุดิบเปลี่ยน ระบบจะหาสูตรที่ Publish แล้วและใช้วัตถุดิบนั้น (`recipe_version_materials`) แล้วคำนวณใหม่ตั้งแต่วันที่ราคาเปลี่ยน:

| จุดที่ราคาเปลี่ยน | วันที่เริ่มคำนวณ | ผลลัพธ์ใน Response |
|---|---|---|
| `POST /api/v1/ingredient-prices` (เพิ่มราคา) | วันที่มีผลของราคา | `recipes` |
| `POST /api/v1/ingredients/import-prices` (Excel) | วันที่เก่าที่สุดของแต่ละรหัส | `recipes` |
| `PUT /api/v1/ingredients/{code}/units/{unit_code}` (แก้หน่วย/ตัวคูณ แล้วปรับราคา) | ทุกวันที่ของสูตร | `recipes` |
| Job ใบรับสินค้า `update_ingredient_prices` (รวมใน `pos_document_transactions_job`) | วันที่ราคาที่เพิ่ม/เปลี่ยน/ลบ | `ReceiptSyncResult.recipes` |
| Publish / Discard / คำนวณใหม่ของสูตรที่มี `output_material_code` | วันที่มีผลของเวอร์ชัน | `dependents` |

กติกา:

1. วันที่ที่คำนวณ = วันที่เริ่ม (หรือวันที่มีผลแรกของสูตร ถ้าเริ่มก่อนนั้น) + ทุกวันที่ที่เคยบันทึก `recipe_costings` หลังจากนั้น ทุกสาขาที่เคยคำนวณ
2. ใช้เวอร์ชันที่มีผล ณ วันนั้น ถ้าต้นทุนเท่ากับต้นทุนเดิมที่มีผลอยู่ จะไม่บันทึกซ้ำ
3. ต้นทุนที่ไม่ครบ (ไม่มีราคา/หน่วย) จะไม่บันทึกและแสดงใน `incomplete`
4. บันทึกแบบ `PRICE_CHANGE`; ถ้าสูตรมี `output_material_code` และต้นทุนเปลี่ยน ระบบจะคำนวณสูตรที่ใช้ Material นั้นต่อเป็น `UPSTREAM_RECIPE` (หลายชั้นได้ สูงสุด 12 รอบ)
5. ผลผลิตครัวกลางและ Material ของสูตรสาขามาตรฐานส่งราคาใหม่ไป `ingredient_prices` ผ่าน Outbox และ `reprice_material` ตามหัวข้อด้านบน; Material ของสูตรเฉพาะสาขาเก็บเฉพาะใน `recipe_costings`
6. การคำนวณสูตรไม่ทำให้การบันทึกราคาล้มเหลว ถ้าเกิดข้อผิดพลาด Response จะมี `error` พร้อมคำสั่งให้รันซ้ำ:

```bash
docker compose exec api python -m app.services.recipe_service --recost BVAL01003,FFVF02016 --from 2027-02-10
```

ไม่ใส่ `--from` = คำนวณทุกวันที่ของสูตร

## การติดตั้งและตั้งค่า

1. สร้างตารางบนฐานข้อมูลที่มีอยู่แล้ว (ใช้ `CREATE TABLE IF NOT EXISTS` รันซ้ำได้):

   ```bash
   docker compose exec -T db sh -c 'mysql -u"$MYSQL_USER" -p"$MYSQL_PASSWORD" "$MYSQL_DATABASE"' < db/mysql/migrate_recipes.sql
   ```

2. เพิ่มใน `backend/.env`:

   | ตัวแปร | ความหมาย |
   |---|---|
   | `RECIPE_ADMIN_API_KEY` | Key สำหรับ Recipe API (ต้องตั้ง ไม่เช่นนั้นตอบ `503`) |
   | `RECIPE_SYNC_CK_PRICES` | `true` (ค่าเริ่มต้น) ส่งราคา Material ของสูตร (ครัวกลางและสาขามาตรฐาน) ไป MongoDB ทันที; `false` เก็บไว้ใน Outbox |

3. Build Image ใหม่และ `docker compose up -d --force-recreate api`

## การติดตั้ง Schema

- [schema.sql](../../db/mysql/schema.sql) ทำงานเฉพาะตอนสร้าง MySQL Volume ใหม่
- ฐานข้อมูลที่มีอยู่แล้วควรใช้ไฟล์ Migration แยก เช่น `db/mysql/migrate_recipes.sql` ตามรูปแบบไฟล์ `migrate_*.sql` เดิม
- ตรวจ Collation ของ `shopinfo` ก่อน:

```sql
SHOW CREATE TABLE shopinfo;
```

- ตั้งเวลา Connection ของ Backend เป็น UTC หรือส่งเวลา UTC ให้ฐานข้อมูลเอง
- `DATE` เช่น `effective_from` และ `cost_date` เป็นวันที่ทางธุรกิจตามเวลาประเทศไทย

## รายการยกเว้น Food Cost สาขา

- ปุ่ม **จัดการรายการยกเว้น Food Cost** (แสดงเฉพาะ Admin) เพิ่มได้หลายแถวแล้วกด **บันทึกทั้งหมด** ครั้งเดียว (บันทึกทั้งหมดหรือไม่บันทึกเลย รหัสซ้ำในชุดเดียวกันไม่ได้) เมื่อพิมพ์รหัสสินค้า POS ระบบเติมชื่อสินค้าให้ทันทีจากชื่อในบิล POS หรือรายการสินค้าเดือนล่าสุด (แก้ไขชื่อได้) ใช้กับรายการที่ไม่ใช่สินค้าขายจริง เช่น แก้วเปล่าหรือน้ำแข็ง และคืนรายการกลับได้ โดยไม่ยกเว้นสินค้าราคา 0 อัตโนมัติ
- การตั้งค่ามีผลตามรหัสสินค้ากับทุกสาขาและทุกเดือน รวมทั้งการเปรียบเทียบสาขา รายการที่ยกเว้นจะไม่แสดงในรายงานสาขาและไม่รวมในจำนวนเมนู ยอดขาย ต้นทุน และค่าเฉลี่ยของรายงานนี้
- ไม่ลบหรือแก้ไขยอดขาย POS สูตร หรือข้อมูลสต็อก และไม่กระทบรายงานครัวกลาง หากรหัสที่ยกเว้นเป็นส่วนประกอบของ Set ยังคงนำต้นทุนและยอดขายส่วนประกอบไปคำนวณ Set ตามเดิม
- ดู เพิ่ม หรือคืนรายการผ่าน API ได้เฉพาะ Admin โดยเก็บผู้แก้ไขล่าสุดและเวลาไว้ใน `food_cost_exclusions` (รายงานสาขายังใช้รายการยกเว้นกับผู้ใช้ทุกคน)
- API: `GET /api/v1/food-cost/exclusions`, `GET /api/v1/food-cost/exclusions/lookup?code=` (ชื่อสินค้าของรหัส), `POST /api/v1/food-cost/exclusions` พร้อม `{"items": [{"product_code", "product_name", "note"}]}` (สูงสุด 200 แถว ชื่อและเหตุผลไม่บังคับ), `DELETE /api/v1/food-cost/exclusions/{product_code}` โดย API สร้างตารางสำหรับฐานข้อมูลเดิมได้ เช่นเดียวกับ Set Menu
- การตั้งค่าสินค้าฟรีที่ต้องตัดสต็อก เช่น ผักสด เป็นงานต่อยอดในอนาคต แยกจากการยกเว้นรายงานนี้

## Set ที่ระบุว่าไม่ใช่ Set Menu

- ในตาราง **Set ที่พบในบิล** ของหน้า Set Menu Admin กดปุ่ม **ไม่ใช่ Set** กับรายการที่ระบบตรวจพบผิดได้ (เช่น เมนูที่มีรายการ ** เป็นตัวเลือกเสริมตามหลัง) และกด **คืนเป็น Set** เพื่อยกเลิก โดยรายการที่ระบุไว้ทั้งหมดแสดงในการ์ด **รายการที่ระบุว่าไม่ใช่ Set** ด้วย
- มีผลตามรหัสสินค้ากับทุกสาขาและทุกเดือน ในรายงาน Food Cost รหัสนี้แสดงเป็นเมนูปกติ (ไม่มีป้าย Set ยังไม่กำหนดและไม่แสดงส่วนประกอบที่ขาย) ส่วนรายการ ** ในบิลยังไม่ถูกนับเป็นยอดขายเมนูปกติเช่นเดิม
- ระบุกับ Set ที่กำหนดแล้วไม่ได้ (ต้องลบ Set ก่อน) และการบันทึก Set ด้วยรหัสนั้นภายหลังจะยกเลิกการระบุนี้อัตโนมัติ
- เก็บไว้ใน `set_menu_not_sets` API: `GET /api/v1/set-menus/not-sets`, `PUT /api/v1/set-menus/not-sets/{product_code}` พร้อม `{"product_name"}` และ `DELETE /api/v1/set-menus/not-sets/{product_code}` (แก้ไขได้เฉพาะ Admin) และ `/detected` ส่ง `not_set` ของแต่ละรายการ

## แหล่งสั่งวัตถุดิบ (Order From)

- `orderfrom` มี 5 ค่า: `ck`, `store`, `market`, `weekly` (ดึงจาก Template สั่งของใน POS) และ `supplier` (Admin กำหนดเองในหน้า **Order From** `/order-templates`)
- งานรายวัน `python -m app.jobs.pos_order_template_job` (ตั้งใน crontab เช่น `30 5 * * * cd /path/to/backend && /path/to/venv/bin/python -m app.jobs.pos_order_template_job >> logs/pos_order_template_cron.log 2>&1`; ตัวเลือก `--template ck` ซ้ำได้หลายครั้ง, `--concurrency N` 1-4, `--dry-run` ดึงแล้ว log จำนวนแถวโดยไม่บันทึก, `--headed` เปิดเบราว์เซอร์เพื่อดีบัก; exit code 0 = สำเร็จ, 1 = มี Template ล้มเหลว, 2 = ตัวเลือกผิด; log อยู่ที่ `backend/logs/pos_order_template_job.log`) ดึง Template จาก POS แล้วคำนวณ SHA-256 ของรายการ (รหัส ชื่อ หน่วย เอกสาร POS ไม่นับลำดับแถว) ถ้าไม่เปลี่ยนจะอัปเดตเฉพาะ `checked_at` ถ้าเปลี่ยนจะเพิ่ม/ลบ/แก้รายการและบันทึกประวัติใน Transaction เดียว Template ที่ดึงไม่ได้หรือว่างจะไม่ถูกล้างข้อมูลเดิม และงานจะจบด้วย error หลังบันทึก Template ที่สำเร็จแล้ว
- ตาราง: `order_template_items` (1 แถวต่อ Template ต่อวัตถุดิบ: `orderfrom`, `material_code`, `material_name`, `material_unit`, `source` POS/MANUAL, `pos_document_id`, `line_no`, `note`, `first_seen_at`, `updated_by`, `updated_at`), `order_template_sync` (hash และเวลาตรวจ/เปลี่ยนล่าสุด), `order_template_changes` (ADDED/REMOVED/UPDATED) และ `material_order_sources` (แหล่งสั่งที่ Admin เลือกเมื่อวัตถุดิบอยู่หลาย Template)
- Excel Power Query ใช้ 1 แถวต่อวัตถุดิบ: View MySQL `material_order_from` หรือ `GET /api/v1/material-order-from` พร้อม `X-API-Key` (`SALES_API_KEY`) คอลัมน์ `orderfrom` คือค่าที่เลือก (`SELECTED`), Template เดียวที่มี (`SINGLE`) หรือแหล่งที่กำหนดเองเมื่อไม่มี Template (`MANUAL`) และเป็น null เมื่ออยู่หลาย Template แต่ยังไม่เลือก (`UNRESOLVED`) พร้อม `orderfrom_options` ถ้าเลือกไว้แล้ว Template นั้นตัดรายการออก จะกลับเป็น `SINGLE`/`UNRESOLVED` เวลาทั้งหมดเป็น UTC
- API (Admin): `GET /api/v1/order-templates`, `GET /api/v1/order-templates/changes?limit=`, `GET /api/v1/order-templates/lookup?code=` (ชื่อ/หน่วยจาก Template ที่มีอยู่ หรือหน่วยฐานใน Ingredient master), `POST /api/v1/order-templates/supplier` พร้อม `{"items": [{"material_code", "material_name", "material_unit", "note"}]}` (สูงสุด 200 แถว), `DELETE /api/v1/order-templates/supplier/{code}`, `PUT /api/v1/order-templates/sources/{code}` พร้อม `{"orderfrom"}` และ `DELETE /api/v1/order-templates/sources/{code}`
- รายเดือน (เดือนตามเวลาไทย): `material_order_from_monthly` เก็บ 1 แถวต่อ ปี+เดือน+วัตถุดิบ แบบ upsert (`INSERT ... ON DUPLICATE KEY UPDATE`) ไม่ลบหรือเขียนทับทั้งเดือน งานรายวันอัปเดตเดือนปัจจุบันทุกครั้งที่รัน (แม้ Template ไม่เปลี่ยน) และการแก้ Supplier/เลือกแหล่งสั่งในหน้าเว็บอัปเดตเดือนปัจจุบันทันทีใน Transaction เดียวกัน แถวที่ค่าไม่เปลี่ยนจะไม่ถูกเขียนซ้ำ (`updated_at` คงเดิม) วัตถุดิบที่ถูกตัดออกจาก Template กลางเดือนยังคงแถวของเดือนนั้นไว้ เมื่อขึ้นเดือนใหม่ เดือนก่อนจะคงค่าสุดท้ายของเดือนนั้น (ถ้าเปลี่ยนแหล่งกลางเดือน ทั้งเดือนใช้ค่าล่าสุดของเดือน) เดือนก่อนเริ่มใช้งานไม่มีข้อมูล
- Merge กับเอกสาร: View `document_transactions_order_from` (ทุกคอลัมน์ของ `document_transactions` + `orderfrom`, `orderfrom_status`, `orderfrom_options` ตามเดือนของ `document_date`) หรือใน Power Query ใช้ `GET /api/v1/material-order-from/monthly?year=&month=` (X-API-Key, `month` ไม่บังคับ) แล้ว merge ด้วย year, month, material_code
- หน้า Order From แท็บ **ยังไม่ระบุแหล่งสั่งจากเอกสาร** แสดงเฉพาะวัตถุดิบใน `document_transactions` ที่ยังไม่ได้แหล่งสั่งและมีเอกสารลงวันที่ในปีปฏิทินปัจจุบันตามเวลาไทย รวมทั้งรายการที่ไม่อยู่ใน Template เลือกได้จาก 5 แหล่งเดิม (ถ้าอยู่หลาย Template ให้เลือกจาก Template ที่พบ) รายการที่ไม่มี Template เก็บใน `material_order_manual_sources` และแก้/ลบได้ในแท็บสรุปแหล่งสั่ง มีผลเดือนปัจจุบันและเดือนถัดไป ไม่แก้เดือนก่อน เมื่อพบรายการใน Template ระบบใช้กติกา Template แทนแหล่งที่กำหนดเอง หากลบแหล่งที่กำหนดเอง เดือนปัจจุบันจะกลับเป็นยังไม่ระบุ
- ในแท็บนี้ ใบยกยอดสินค้าจะนับเฉพาะรหัสที่อยู่ใน `ending_template` ของเดือนก่อนหน้าตามวันที่เอกสาร ใช้กลุ่ม `ck` สำหรับครัวกลาง และ `branch` สำหรับสาขา ถ้าไม่พบรายการใน Template จะไม่นับบรรทัดใบยกยอด แต่รายการที่พบในเอกสารประเภทอื่นยังเข้าเงื่อนไขเดิม
- API เฉพาะ Admin: `GET /api/v1/order-templates/unresolved`, `PUT /api/v1/order-templates/manual-sources/{code}` พร้อม `{"orderfrom": "ck|store|market|weekly|supplier"}` และ `DELETE /api/v1/order-templates/manual-sources/{code}`

## รายงานยอดเบิกเทียบยอดขาย

- หน้าเว็บ `/withdrawals` แสดงรายงานแยก Central Kitchen และ Branch ตามสิทธิ์ยอดเบิกที่ผู้ใช้ได้รับ: ครัวกลางเลือกเดือน ส่วนสาขาเลือกช่วงวันเป็น พ.ศ. (ค่าเริ่มต้นคือทั้งเดือนปัจจุบัน และนับรวมวันเริ่มต้นและวันสิ้นสุด) ยอดแยกตาม `orderfrom` จาก `material_order_from_monthly` ของเดือนที่ออกเอกสาร และ `CostType` ปัจจุบันของวัตถุดิบใน MongoDB (`ingredients.costType`)
- นับเอกสาร: CK คือเอกสารโอนย้ายที่ `from_branch` เป็น Central Kitchen เท่านั้น (ไม่นับใบรับสินค้าตรงเข้า Central Kitchen เพราะเป็นการรับเข้า ไม่ใช่การเบิก); Branch คือใบรับสินค้าตรง/ใบรับสินค้าจากสั่งซื้อเข้า Branch และใบรับสินค้าจากโอนถ่ายจาก Central Kitchen
- มูลค่าเบิกคำนวณจาก `SUM(qty * material_cost)`; เปอร์เซ็นต์เทียบ `SUM(sales_bill.net_sales)` ของช่วงเดียวกัน โดย CK เทียบยอดขายทุกสาขา, Branch รวมเทียบยอดขายทุกสาขา และรายสาขาเทียบยอดขายของสาขานั้น; ยอดแยกตาม `orderfrom` และ CostType แสดงทั้ง % ของยอดเบิกรวม (`share_of_total`) และ % ของยอดขายสุทธิเดียวกัน (`share_of_sales`)
- API `GET /api/v1/food-cost/withdrawals?scope=CENTRAL_KITCHEN|BRANCH&year=&month=&shop=` ใช้สิทธิ์ `withdrawals.central_kitchen` (CENTRAL_KITCHEN) หรือ `withdrawals.branch` (BRANCH) ตาม scope ที่ขอ โดยไม่ต้องมี `food_cost.view` หรือ `scope.*` (ผู้ใช้เดิมที่มี `food_cost.view` ได้รับสิทธิ์ยอดเบิกตาม scope เดิมอัตโนมัติครั้งเดียวเมื่ออัปเกรด); Branch ส่ง `start_date` และ `end_date` เป็นวันที่ ค.ศ. (`YYYY-MM-DD`) แทน `year` และ `month` ได้ และใช้ `shop` (branch key) เพื่อดูสาขาเดียว หากไม่มี CostType หรือ orderfrom จะแสดงเป็นไม่ระบุ ส่วนเดือนที่ไม่มี snapshot ของ orderfrom จะไม่มีแหล่งที่มาสำหรับวัตถุดิบนั้น
- เลือกดาวน์โหลด PDF แบบตามแหล่งสั่งหรือ CostType ได้ในทั้งสอง scope โดย PDF ของ Branch แสดงยอดรวมทุกสาขาและแยกรายสาขา ไม่ขึ้นกับสาขาที่เลือกบนหน้าจอ `GET /api/v1/food-cost/withdrawals.pdf` ใช้สิทธิ์และตัวเลือกช่วงเวลาเหมือนรายงาน JSON แต่รับ `dimension=source|cost_type` และไม่ใช้ `shop`
- ในตาราง รายการวัตถุดิบรหัสและหน่วยเดียวกันรวมยอดจากวันและสาขาที่เลือก เมื่อชี้ที่จำนวนรวมแสดงรายละเอียดแยกวันและสาขา (เมื่อดูทุกสาขา) หรือปลายทางโอนสำหรับครัวกลาง จำนวน **รายการ** นับรหัสวัตถุดิบและหน่วยที่ไม่ซ้ำ ไม่ใช่จำนวนบรรทัดเอกสาร; API ยังคง `line_count` และเพิ่ม `item_count` กับ `details`
- สัดส่วนมูลค่าเบิก (`share_of_total`) ใช้ยอดเบิกรวมของช่วงเวลาและขอบเขตที่กำลังดูเป็นฐาน ส่วน `share_of_source` ของ CostType ใช้ยอดของแหล่งสั่งนั้นเป็นฐาน หากฐานเป็นศูนย์จะแสดง `–` กราฟเทียบมูลค่าเบิกกับยอดขายสุทธิใช้กราฟแท่ง ส่วนกราฟวงกลมสลับดูสัดส่วนตามแหล่งสั่งหรือ CostType รวมทุกแหล่ง (`cost_type_totals`) ได้ หากหมวดใดมียอดติดลบจะใช้กราฟแท่งแทนเพื่อแสดงค่าได้ถูกต้อง

## งานที่ยังไม่อยู่ในขอบเขตนี้

- ตารางผูกสูตรเมนูกับรหัสสินค้า POS และราคาขายแบบมีวันที่มีผล สำหรับ Food Cost % อัตโนมัติ
- ราคา Material ระดับสาขาใน MongoDB
- วิธีคิดต้นทุนอื่น เช่น FIFO หรือ Moving Average
- ใช้ `defaultYieldFactor` ของวัตถุดิบเป็นค่าเริ่มต้นอัตโนมัติ (ตอนนี้ระบุ yield ในแต่ละบรรทัดของสูตร)
- ค่าแรง/พลังงานแบบละเอียด
