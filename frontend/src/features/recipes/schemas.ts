import { z } from 'zod'
import type { DraftInput, RecipeVersion } from '../../api/types'

const decimal = z
  .string()
  .trim()
  .regex(/^\d{1,12}(\.\d{1,6})?$/, 'ตัวเลข ทศนิยมไม่เกิน 6 ตำแหน่ง')
  .refine((v) => Number(v) > 0, 'ต้องมากกว่า 0')

const yieldFactor = z
  .string()
  .trim()
  .refine((v) => !v || (/^\d(\.\d{1,6})?$/.test(v) && Number(v) > 0 && Number(v) <= 1), 'ใส่ 0–1 เช่น 0.8')

export const draftSchema = z.object({
  recipe_name: z.string().trim().min(1, 'กรุณาใส่ชื่อสูตร').max(255),
  output_quantity: decimal,
  output_unit_code: z.string().trim().min(1, 'กรุณาเลือกหน่วย').max(50),
  ingredients: z
    .array(
      z.object({
        material_code: z.string().min(1, 'เลือกวัตถุดิบ'),
        quantity: decimal,
        unit_code: z.string().min(1, 'เลือกหน่วย'),
        yield_factor: yieldFactor,
        note: z.string().max(500),
        usage_text: z.string().max(100),
      }),
    )
    .min(1, 'ต้องมีวัตถุดิบอย่างน้อย 1 รายการ'),
  instructions: z.string().max(10_000),
  note: z.string().max(1000),
  change_note: z.string().max(1000),
})

export type DraftForm = z.infer<typeof draftSchema>

export const emptyIngredient: DraftForm['ingredients'][number] = {
  material_code: '',
  quantity: '',
  unit_code: '',
  yield_factor: '',
  note: '',
  usage_text: '',
}

export function toForm(version: RecipeVersion | undefined, defaults: { output_unit_code: string }): DraftForm {
  if (!version) {
    return {
      recipe_name: '',
      output_quantity: '1',
      output_unit_code: defaults.output_unit_code,
      ingredients: [{ ...emptyIngredient }],
      instructions: '',
      note: '',
      change_note: '',
    }
  }
  const formula = version.formula_json
  return {
    recipe_name: version.recipe_name,
    output_quantity: version.output_quantity,
    output_unit_code: version.output_unit_code,
    ingredients: [...formula.ingredients]
      .sort((a, b) => a.lineNo - b.lineNo)
      .map((line) => ({
        material_code: line.materialCode,
        quantity: line.quantity,
        unit_code: line.unitCode,
        yield_factor: line.yieldFactor ?? '',
        note: line.note ?? '',
        usage_text: line.usageText ?? '',
      })),
    instructions: (formula.instructions ?? []).join('\n'),
    note: formula.note ?? '',
    change_note: version.change_note ?? '',
  }
}

export const blankToNull = (v: string) => (v.trim() ? v.trim() : null)

export function toPayload(form: DraftForm): DraftInput {
  return {
    recipe_name: form.recipe_name.trim(),
    output_quantity: form.output_quantity.trim(),
    output_unit_code: form.output_unit_code.trim(),
    ingredients: form.ingredients.map((line) => ({
      material_code: line.material_code,
      quantity: line.quantity.trim(),
      unit_code: line.unit_code,
      yield_factor: blankToNull(line.yield_factor),
      note: blankToNull(line.note),
      usage_text: blankToNull(line.usage_text),
    })),
    instructions: form.instructions
      .split('\n')
      .map((s) => s.trim())
      .filter(Boolean),
    note: blankToNull(form.note),
    change_note: blankToNull(form.change_note),
  }
}
