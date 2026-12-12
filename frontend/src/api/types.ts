// Decimal values are strings end-to-end to keep backend Decimal precision.
export type Decimal = string

export type RecipeType = 'CENTRAL_KITCHEN' | 'BRANCH'
export type VersionStatus = 'DRAFT' | 'PUBLISHED' | 'DISCARDED'

export interface Page<T> {
  items: T[]
  total: number
}

export interface Branch {
  branch_key: string
  branch_name: string
}

export interface IngredientUnit {
  code: string
  name: string
  factorToBase: Decimal
}

export interface Ingredient {
  code: string
  name: string
  baseUnit: string
  units: IngredientUnit[]
  active: boolean
}

export interface Recipe {
  id: number
  recipe_code: string
  recipe_type: RecipeType
  branch_key: string | null
  output_material_code: string | null
  is_active: boolean
  created_by: string
  created_at: string
  updated_at: string
}

export interface RecipeSummary extends Recipe {
  recipe_name: string | null
  current_version_id: number | null
  current_version_no: number | null
  current_effective_from: string | null
  draft_version_id: number | null
}

export interface RecipeVersionSummary {
  id: number
  version_no: number
  recipe_name: string
  status: VersionStatus
  effective_from: string | null
  output_quantity: Decimal
  output_unit_code: string
  copied_from_version_id: number | null
  change_note: string | null
  lock_version: number
  created_by: string
  created_at: string
  published_by: string | null
  published_at: string | null
  discarded_by: string | null
  discarded_at: string | null
  discard_reason: string | null
}

export interface RecipeDetail extends Recipe {
  versions: RecipeVersionSummary[]
}

export interface FormulaIngredient {
  lineNo: number
  materialCode: string
  materialName: string
  quantity: Decimal
  unitCode: string
  baseUnit: string
  factorToBase: Decimal
  yieldFactor?: Decimal | null
  note: string | null
  usageText?: string | null
}

export interface Formula {
  ingredients: FormulaIngredient[]
  instructions: string[]
  note: string | null
  teachingEdits?: { by: string; at: string }[]
}

export interface RecipeImage {
  id: string
  content_type: string
  size: number
  uploaded_at: string
  uploaded_by: string | null
}

export interface RecipeVersion extends RecipeVersionSummary {
  recipe_id: number
  formula_json: Formula
  image: RecipeImage | null
}

export interface DraftIngredientInput {
  material_code: string
  quantity: Decimal
  unit_code: string
  yield_factor?: Decimal | null
  note?: string | null
  usage_text?: string | null
}

export interface DraftInput {
  recipe_name: string
  output_quantity: Decimal
  output_unit_code: string
  ingredients: DraftIngredientInput[]
  instructions: string[]
  note: string | null
  change_note: string | null
}

export interface CostLine {
  line_no: number
  material_code: string
  material_name: string
  quantity: Decimal
  unit_code: string
  yield_factor: Decimal
  base_quantity: Decimal
  base_unit: string
  unit_price: Decimal | null
  line_cost: Decimal | null
  price_effective_at: string | null
  price_source: string | null
  missing_reason: string | null
}

export interface CostResult {
  recipe_version_id: number
  version_no: number
  cost_date: string
  cost_branch_key: string | null
  material_cost: Decimal
  additional_cost: Decimal
  total_cost: Decimal
  output_quantity: Decimal
  output_unit_code: string
  unit_cost: Decimal | null
  is_complete: boolean
  calculated_at: string | null
  lines: CostLine[]
}

export interface RecipeImportCost {
  version_no: number
  cost_date: string
  cost_branch_key: string | null
  total_cost: Decimal
  unit_cost: Decimal | null
  output_unit_code: string
  is_complete: boolean
  missing: string[]
}

export interface RecipeImportItem {
  row: number
  recipe_code: string | null
  recipe_name: string | null
  recipe_type: RecipeType | null
  branch_key: string | null
  output_material_code: string | null
  ingredient_count: number
  effective_from: string | null
  action: 'CREATE_RECIPE' | 'NEW_VERSION' | null
  errors: string[]
  cost: RecipeImportCost | null
  recipe_id: number | null
  version_id: number | null
}

export interface RecipeImportResult {
  committed: boolean
  total: number
  valid: number
  invalid: number
  items: RecipeImportItem[]
}
