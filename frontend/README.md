# Recipe Costing Frontend

React + TypeScript + Vite + Ant Design สำหรับจัดการสูตรอาหารและดูต้นทุน รายละเอียดการออกแบบอยู่ที่ [backend/docs/recipe-costing/README.md](../backend/docs/recipe-costing/README.md)

## รันตอนพัฒนา

```powershell
npm.cmd install
npm.cmd run dev      # http://localhost:5173  (proxy /api -> http://127.0.0.1:8000)
npm.cmd run lint
npm.cmd run build
```

Production ใช้ `Dockerfile` + `nginx.conf` ในโฟลเดอร์นี้ โดย Nginx ส่ง `/api` ต่อไปที่ service `api`

API Key ผู้ใช้กรอกในหน้าเว็บและเก็บใน `sessionStorage` ของแท็บนั้น ห้ามใส่ Key ในตัวแปร `VITE_*`

## โครงสร้าง `src`

```text
src/
├── main.tsx                 Provider: antd (th_TH), React Query, จัดการ 401/403
├── App.tsx                  Routes
├── api/                     fetch wrapper (X-API-Key) และ Type ของ API
├── auth/                    เก็บ API Key
├── components/              Layout, ApiKeyModal, ErrorAlert
├── lib/                     format ตัวเลข/วันที่, errors, debounce
└── features/
    ├── branches/            รายการสาขา
    ├── ingredients/         ค้นหาวัตถุดิบจาก MongoDB
    └── recipes/             รายการสูตร, รายละเอียด, แก้ร่าง, Publish/ยกเลิก, ต้นทุน
```

| Path | หน้า |
|---|---|
| `/recipes` | รายการสูตร ค้นหา กรอง สร้างสูตรใหม่ |
| `/recipes/:recipeId` | ข้อมูลสูตร ประวัติเวอร์ชัน และต้นทุนตามวันที่/สาขา |
| `/recipes/:recipeId/versions/new` | สร้างร่างแรกของสูตร |
| `/recipe-versions/:versionId` | แก้ร่าง หรือดูเวอร์ชันที่ Publish แล้ว พร้อมคำนวณต้นทุนแบบไม่บันทึก |
| `/recipe-imports` | นำเข้าสูตรจาก Excel: ดาวน์โหลด Template ตรวจไฟล์ ดูต้นทุนตัวอย่าง แล้วสร้างเป็นร่าง |

## API ที่ Backend ต้องมี

ทุก Endpoint ใช้ Header `X-API-Key` (ค่า `RECIPE_ADMIN_API_KEY` ของ Backend) ตัวเลขทศนิยมรับส่งเป็น String Error ใช้รูปแบบ FastAPI (`{"detail": ...}` โดย `422` อาจเป็น Array ของข้อความ) และใช้ `409` เมื่อ `lock_version` ไม่ตรงหรือข้อมูลชนกัน Type ทั้งหมดอยู่ใน [src/api/types.ts](src/api/types.ts)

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
| `POST` | `/api/v1/recipe-versions/{id}/cost-preview` | `CostResult` (Body = `DraftInput` + `cost_date`, `branch_key`) |
| `POST` | `/api/v1/recipe-versions/{id}/publish` | `RecipeVersion` + `costing`, `price_sync` (Body = `effective_from`, `lock_version`) |
| `POST` | `/api/v1/recipe-versions/{id}/discard` | `RecipeVersion` + `price_sync` (Body = `reason`, `lock_version`) |
| `POST` | `/api/v1/recipe-versions/{id}/costings` | `{costing, price_sync}` บันทึกต้นทุนใหม่ (Body = `cost_date`, `branch_key` ไม่บังคับ) |
| `GET` | `/api/v1/recipe-imports/template.xlsx` | ไฟล์ Template Excel |
| `POST` | `/api/v1/recipe-imports/preview` | `RecipeImportResult` (multipart `file`, ไม่บันทึก) |
| `POST` | `/api/v1/recipe-imports/commit` | `RecipeImportResult` (multipart `file` เดิม, สร้างร่างเฉพาะสูตรที่ถูกต้อง) |
