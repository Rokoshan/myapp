# Have a Zeed Portal

React + TypeScript + Vite + Ant Design สำหรับจัดการสูตรอาหารและดูต้นทุน รายละเอียดการออกแบบอยู่ที่ [backend/docs/recipe-costing/README.md](../backend/docs/recipe-costing/README.md)

## รันตอนพัฒนา

```powershell
npm.cmd install
npm.cmd run dev      # http://localhost:5173  (proxy /api -> http://127.0.0.1:8000)
npm.cmd run lint
npm.cmd run build
```

Production ใช้ `Dockerfile` + `nginx.conf` ในโฟลเดอร์นี้ โดย Nginx ส่ง `/api` ต่อไปที่ service `api`

ผู้ใช้เข้าสู่ระบบด้วย Username / Password ที่ `/login` แล้วเลือกฟังก์ชันจากหน้า Portal (`/`)
Session เก็บใน cookie แบบ HttpOnly / SameSite=Strict อายุ 8 ชั่วโมง ไม่เก็บ Password หรือ API Key ใน browser storage
คำขอที่ไม่ใช่ GET ใช้ CSRF token ที่ได้รับจาก `/api/v1/auth/me`
เมื่อ session หมดอายุจะกลับหน้า login; `403` แสดงข้อผิดพลาดโดยไม่ logout

## สร้างบัญชีและสิทธิ์ (ฝั่ง Server)

รันจากโฟลเดอร์ `backend` (คำสั่งถาม Password โดยไม่แสดงบนจอ ไม่ใส่ Password ใน command line):

```powershell
python -m app.portal_auth set-user admin --admin
python -m app.portal_auth set-user recipe-reader --permissions recipes.view
python -m app.portal_auth set-user recipe-editor --permissions recipes.edit,material_cost.view
python -m app.portal_auth set-user recipe-publisher --permissions recipes.publish,material_cost.view
python -m app.portal_auth list-users
python -m app.portal_auth disable-user recipe-reader
```

- `set-user` สร้างหรือแทนที่บัญชีเดิม (รวมสิทธิ์และรหัสผ่าน) และยกเลิก session เดิมทั้งหมด
- `recipes.view`: ดูสูตร เวอร์ชัน และต้นทุน/ตัวอย่างต้นทุน ไม่บันทึก
- `recipes.edit`: รวมสิทธิ์ดู + สร้างสูตร แก้/คัดลอกร่าง และนำเข้า Excel
- `recipes.publish`: รวมสิทธิ์แก้ไข + Publish, ยกเลิกเวอร์ชัน และบันทึกต้นทุนใหม่
- `material_cost.view`: ดูประวัติราคาวัตถุดิบรายเดือน
- `food_cost.view`: ดูหน้า Food Cost (ต้นทุนสูตรครัวกลาง / Food Cost % เมนูสาขา)
- `scope.central_kitchen`, `scope.branch`: ขอบเขตข้อมูลสูตร/Food Cost ของครัวกลางและสาขา
- `withdrawals.central_kitchen`, `withdrawals.branch`: ดูรายงานยอดเบิก (`/withdrawals`) ของ Central Kitchen / สาขา แยกจาก `food_cost.view` และ scope
  บัญชีที่ไม่ได้กำหนดขอบเขตใดเลย (รวมบัญชีเดิม) จะได้ทั้งสองขอบเขต
  เช่น `--permissions recipes.edit,food_cost.view,scope.branch` = เห็น/แก้เฉพาะสูตรสาขา
- Admin ได้ทุกสิทธิ์ รวมจัดการ Ingredients และหน้า Users (เพิ่มผู้ใช้/กำหนดสิทธิ์ผ่านเว็บ); ไม่มีบัญชีหรือรหัสผ่านเริ่มต้น
- สิทธิ์ Recipes ยังไม่จำกัดรายสูตร/รายสาขา (จำกัดได้ระดับครัวกลาง/สาขาด้วย scope)
- การ Publish/ยกเลิก/คำนวณต้นทุนผลผลิตใหม่ยังซิงก์ราคา Material ตามกติกาเดิม ถือเป็นส่วนหนึ่งของสิทธิ์ Publish ไม่ใช่สิทธิ์แก้ Ingredients โดยตรง

บัญชี, hash รหัสผ่าน (scrypt), session และการจำกัด login เก็บใน SQLite
กำหนด `PORTAL_AUTH_DB` ให้เป็น absolute path ที่เขียนได้; ค่าเริ่มต้น `backend/data/portal.sqlite3`
สำรองไฟล์นี้อย่างปลอดภัย และให้สิทธิ์อ่าน/เขียนเฉพาะบัญชีที่รัน API
Docker Compose ใช้ named volume `portal_data` เพื่อให้บัญชีอยู่หลัง recreate container:

```powershell
docker compose exec api python -m app.portal_auth set-user admin --admin
```

Production ต้อง HTTPS และใช้ `PORTAL_COOKIE_SECURE=true` (ค่าเริ่มต้น)
เฉพาะพัฒนา HTTP บนเครื่องตัวเอง ตั้ง `PORTAL_COOKIE_SECURE=false` ใน environment ของ Backend

## เปิดใช้งานผ่าน HTTPS (Ubuntu server)

เส้นทาง: `https://haveazeed-portal.dynns.com` → `caddy` (443, ออกใบรับรอง Let's Encrypt และต่ออายุอัตโนมัติ) → `web` (Nginx) → `api`
เปลี่ยนชื่อโดเมนได้ด้วย `PORTAL_DOMAIN` ใน `.env`; ชื่อ DDNS ต้องชี้ไปที่ Public IP ของ server ก่อน

```bash
sudo ufw allow 80/tcp && sudo ufw allow 443/tcp   # และเปิดใน Firewall ของผู้ให้เช่า ถ้ามี
docker compose up -d --build web caddy api
docker compose logs -f caddy                      # รอจนเห็น "certificate obtained successfully"
docker compose exec api python -m app.portal_auth set-user admin --admin
```

เปิดสู่อินเทอร์เน็ตเฉพาะ port 80/443 ของ Caddy; MySQL, MongoDB, phpMyAdmin และ API ผูกกับ `127.0.0.1` เท่านั้น
การ login ผิด 10 ครั้งต่อบัญชีหรือ IP ใน 15 นาทีจะถูกจำกัดชั่วคราว
หลัง reverse proxy IP ที่ใช้จำกัดเป็น IP ที่ ASGI server เห็น: ตั้ง trusted proxy ของ Uvicorn ให้ตรงกับ deployment เท่านั้น ไม่เชื่อถือ forwarded header จากอินเทอร์เน็ตโดยตรง
Frontend และ Backend ต้องเป็น same origin; ไม่มี CORS สำหรับ login ข้าม origin
หาก backend dev ใช้ port อื่น ตั้ง `API_PROXY_TARGET` ก่อน `npm.cmd run dev`

Compose ยังอ้างอิง backend image เดิม: ต้อง build/publish image ที่มีการเปลี่ยนแปลงนี้และเปลี่ยน image ของ service `api` ก่อน deploy ไม่ใช่ restart image เก่า
Sales API / Power Query ยังใช้ `SALES_API_KEY` ตามเดิม และ server integrations ของ Ingredients / Recipes ยังใช้ API Key เดิมได้ ห้ามใส่ Key ใน `VITE_*`

## โครงสร้าง `src`

```text
src/
├── main.tsx                 Provider: antd (th_TH), React Query, จัดการ session 401
├── App.tsx                  Routes
├── api/                     fetch wrapper (cookie + CSRF) และ Type ของ API
├── auth/                    Login, session ใน memory, route permission guards
├── components/              Portal, Layout, ErrorAlert
├── lib/                     format ตัวเลข/วันที่, errors, debounce
└── features/
    ├── branches/            รายการสาขา
    ├── ingredients/         ค้นหาวัตถุดิบจาก MongoDB
    ├── recipes/             รายการสูตร, รายละเอียด, แก้ร่าง, Publish/ยกเลิก, ต้นทุน
    └── materialCost/        ประวัติราคาตามเดือน พร้อม checkbox เลือกวัตถุดิบ
```

| Path | หน้า |
|---|---|
| `/login` | Have a Zeed Portal Login |
| `/` | หน้าเลือกฟังก์ชันตามสิทธิ์; Food Cost เป็นฟังก์ชันในอนาคต |
| `/ingredients` | หน้าจัดการวัตถุดิบเดิมภายใน Portal (Admin เท่านั้น) |
| `/material-cost` | ประวัติราคาต่อหน่วยในเดือน/ปีที่เลือก ทุกวัตถุดิบหรือเฉพาะ checkbox ที่เลือก |
| `/recipes` | รายการสูตร ค้นหา กรอง สร้างสูตรใหม่ |
| `/recipes/:recipeId` | ข้อมูลสูตร ประวัติเวอร์ชัน และต้นทุนตามวันที่/สาขา |
| `/recipes/:recipeId/versions/new` | สร้างร่างแรกของสูตร |
| `/recipe-versions/:versionId` | แก้ร่าง หรือดูเวอร์ชันที่ Publish แล้ว พร้อมคำนวณต้นทุนแบบไม่บันทึก; เวอร์ชันที่ Publish แล้วแก้ "หน่วยใช้" หมายเหตุ และวิธีทำได้ (ไม่กระทบต้นทุน) |
| `/recipe-display-names` | จับคู่รหัสวัตถุดิบหลายตัวให้ใช้ชื่อเดียวกันใน PDF สูตร (ดูต้องมี `recipes.view`, แก้ต้องมี `recipes.edit`) |
| `/recipe-imports` | นำเข้าสูตรจาก Excel: ดาวน์โหลด Template ตรวจไฟล์ ดูต้นทุนตัวอย่าง แล้วสร้างเป็นร่าง |
| `/food-cost` | ต้นทุนสูตรครัวกลาง และ Food Cost % เมนูสาขา (รวม Set Menu) พร้อมเปรียบเทียบทุกสาขา และจำนวนส่วนประกอบที่ขายในแต่ละ Set |
| `/set-menus` | กำหนดส่วนประกอบ Set Menu โปรโมชั่น และดู Set ที่พบในบิล (รายการชื่อลงท้าย `**`) ต้องมี `food_cost.view` + `scope.branch`; แก้ไขต้องมี `recipes.edit` |
| `/waste` | บันทึกยอด Waste ดูเอกสารตามช่วงวันที่และสาขา บันทึกร่างและยืนยัน |

### Waste

- ก่อนเปิดใช้งาน ให้ใช้ [migration ของ Waste](../backend/db/mysql/migrate_waste.sql) กับ MySQL ของ environment นั้น
  เอกสาร Waste แยกจากเอกสาร POS และไม่เปลี่ยนยอดสต็อกหรือรายงานยอดเบิกเดิม
- Admin กำหนด `waste.central_kitchen` และ `waste.branch` จากหน้า Users แยกกัน
  ผู้ใช้ฝั่ง Branch ต้องได้รับมอบหมายสาขาด้วย (เช่น สาขา `7`); Admin เข้าถึงได้ทุกสาขา
- ช่วงเอกสารเริ่มต้นที่เดือนปัจจุบัน วันที่ของเอกสารใหม่เป็นวันนี้ตามเวลาไทย
  เลขออกเมื่อบันทึกครั้งแรก เช่น `CK-202612-0001` หรือ `7-202612-0001` จากรหัสสาขาและเดือนของเอกสาร
  หลังบันทึกแก้วันที่ไม่ได้; หลังยืนยันแก้เอกสารไม่ได้
- สาขาใช้รายการ Order From ส่วนครัวกลางเลือกได้จาก Order From และ Ingredients ทั้งหมด
  ใช้หน่วย Order From ถ้ามี หรือหน่วยฐานจาก Ingredients และใช้ราคาล่าสุดที่มีผลไม่เกินวันที่เอกสาร
  หากหาไม่พบราคาหรือหน่วยที่ใช้คำนวณ ระบบไม่อนุญาตให้บันทึก
  ระบบคำนวณและเก็บราคา/มูลค่าต่อบรรทัดตอนบันทึกร่าง การยืนยันล็อกค่าที่บันทึกไว้โดยไม่เปลี่ยนราคา

## API ที่ Backend ต้องมี

หน้า **ชื่อใน PDF** มีปุ่ม **นำเข้า Excel** และ **ดาวน์โหลด Template**:
ใช้ไฟล์ `.xlsx` ไม่เกิน 5 MB, Sheet `display_names`, คอลัมน์ `material_code` และ `display_name`
(หนึ่งแถวต่อรหัส ไม่เกิน 5,000 แถว; ตั้งรหัสเป็น Text เพื่อรักษาเลขศูนย์นำหน้า)
ตรวจไฟล์เพื่อดูชื่อเดิมและชื่อใหม่ก่อนยืนยัน รหัสซ้ำ ช่องว่าง สูตร Excel และรหัสที่ไม่มีในระบบเป็นข้อผิดพลาด
ต้องแก้ทั้งหมดก่อนบันทึก ระบบอัปเดตเฉพาะรหัสในไฟล์ภายใน transaction เดียว ไม่ลบหรือเปลี่ยนรหัสอื่น
และไม่มีผลต่อต้นทุน ใช้ `GET /api/v1/recipe-display-names/template.xlsx`,
`POST /api/v1/recipe-display-names/import/preview` และ `POST /api/v1/recipe-display-names/import/commit`
(multipart `file`; คืน `{items, total, valid, invalid, committed}`; ยืนยันนำเข้าต้องมี `recipes.edit`).

หน้าเว็บใช้ session cookie กับสิทธิ์ Recipes และ CSRF token; API Key เดิมสงวนสำหรับ integrations ตัวเลขทศนิยมรับส่งเป็น String Error ใช้รูปแบบ FastAPI (`{"detail": ...}` โดย `422` อาจเป็น Array ของข้อความ) และใช้ `409` เมื่อ `lock_version` ไม่ตรงหรือข้อมูลชนกัน Type ของ Recipes อยู่ใน [src/api/types.ts](src/api/types.ts)

Material Cost ใช้ `GET /api/v1/material-cost/ingredients` สำหรับตัวเลือก และ
`POST /api/v1/material-cost/report` ด้วย `{year, month, codes, page, page_size}`
(`codes: null` = ทั้งหมด, `[]` = ไม่มีรายการ) คืน `{items, total, year, month}`

Set Menu ใช้ `GET /api/v1/set-menus`, `GET /api/v1/set-menus/detected?year&month`,
`PUT /api/v1/set-menus/{set_code}` ด้วย `{set_name, note, is_active, items:[{product_code, choice_group, quantity}]}`
(`choice_group` เดียวกัน = เลือก 1 อย่าง, ต้นทุนมาตรฐานใช้ค่าเฉลี่ย) และ `DELETE /api/v1/set-menus/{set_code}`
ตัวเลือกที่ลูกค้าจ่ายเพิ่มตามราคารายการ `**` ในบิล จะไม่รวมในค่าเฉลี่ยและแสดงเป็น `upcharge_options`;
Food Cost % ของ Set ใช้ราคาขายเฉลี่ย (`effective_price` = ราคา Set + เงินที่จ่ายเพิ่มเฉลี่ยต่อ Set)
ใช้เดือนตาม Asia/Bangkok และปี ค.ศ. แสดงทุกประวัติที่เริ่มมีผลในเดือนนั้น ไม่รวมราคาจากเดือนก่อนและไม่ใช่ยอดซื้อ/เบิกรวม
วัตถุดิบที่ไม่มีประวัติในเดือนจะแสดงข้อความและราคา `null` ไม่ใช่ 0; ราคา / หน่วยราคา = amount / quantity และราคา / หน่วยฐาน = amount / baseQuantity
ไม่รวมราคาของต่างหน่วยเป็นยอดรวมที่ไม่มีความหมาย

| Method | Endpoint | Response |
|---|---|---|
| `GET` | `/api/v1/recipe-lookups/branches` | `Branch[]` |
| `GET` | `/api/v1/recipe-lookups/ingredients?q=&limit=` หรือ `?codes=A,B` | `Ingredient[]` |
| `GET` | `/api/v1/recipes?q=&recipe_type=&branch_key=&page=&page_size=` | `Page<RecipeSummary>` (`branch_key=` ว่าง = เฉพาะสูตรมาตรฐาน) |
| `POST` | `/api/v1/recipes` | `Recipe` |
| `GET` | `/api/v1/recipes/{id}` | `RecipeDetail` (รวม `versions`) |
| `POST` | `/api/v1/recipes/{id}/versions` | `RecipeVersion` (ร่างใหม่) |
| `GET` | `/api/v1/recipes/{id}/cost?date=&branch=` | `CostResult` (`404` ถ้าไม่มีเวอร์ชันที่มีผล) |
| `GET` | `/api/v1/recipe-versions/{id}` | `RecipeVersion` |
| `PUT` | `/api/v1/recipe-versions/{id}` | `RecipeVersion` (Body = `DraftInput` + `lock_version`) |
| `POST` | `/api/v1/recipe-versions/{id}/copy` | `RecipeVersion` (ร่างใหม่) |
| `PATCH` | `/api/v1/recipe-versions/{id}/teaching` | `RecipeVersion` แก้ `usage_text`/`note` รายบรรทัด, `instructions`, `note` ของเวอร์ชัน PUBLISHED (Body = `lines:[{line_no, usage_text, note}]`, `instructions`, `note`, `lock_version`; ประวัติอยู่ใน `formula_json.teachingEdits`) |
| `GET` | `/api/v1/recipe-display-names` | `[{material_code, display_name, material_name, updated_by, updated_at}]` |
| `POST` | `/api/v1/recipe-display-names` | `{saved}` (Body = `display_name`, `material_codes[]`; รหัสเดิมถูกย้ายมาชื่อนี้) |
| `DELETE` | `/api/v1/recipe-display-names/{material_code}` | `{deleted}` |
| `GET` | `/api/v1/food-cost/branch-compare?year=&month=` | `{total, branches:[{branch_key, short_name, branch_name, average_food_cost_percent, sold_cost, sold_amount, groups}]}` |
| `POST` | `/api/v1/recipe-versions/{id}/cost-preview` | `CostResult` (Body = `DraftInput` + `cost_date`, `branch_key`) |
| `POST` | `/api/v1/recipe-versions/{id}/publish` | `RecipeVersion` + `costing`, `price_sync` (Body = `effective_from`, `lock_version`) |
| `POST` | `/api/v1/recipe-versions/{id}/discard` | `RecipeVersion` + `price_sync` (Body = `reason`, `lock_version`) |
| `POST` | `/api/v1/recipe-versions/{id}/costings` | `{costing, price_sync}` บันทึกต้นทุนใหม่ (Body = `cost_date`, `branch_key` ไม่บังคับ) |
| `GET` | `/api/v1/recipe-imports/template.xlsx` | ไฟล์ Template Excel |
| `POST` | `/api/v1/recipe-imports/preview` | `RecipeImportResult` (multipart `file`, ไม่บันทึก) |
| `POST` | `/api/v1/recipe-imports/commit` | `RecipeImportResult` (multipart `file` เดิม, สร้างร่างเฉพาะสูตรที่ถูกต้อง) |
