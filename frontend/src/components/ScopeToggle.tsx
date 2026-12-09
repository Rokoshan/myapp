import { Radio } from 'antd'
import type { RecipeType } from '../api/types'
import { recipeTypeLabel } from '../lib/format'

/** Central Kitchen | Branch toggle; the selected button stays highlighted. Only allowed scopes are shown. */
export function ScopeToggle({
  scopes,
  value,
  onChange,
}: {
  scopes: RecipeType[]
  value: RecipeType | undefined
  onChange: (value: RecipeType) => void
}) {
  return (
    <Radio.Group
      optionType="button"
      buttonStyle="solid"
      size="large"
      value={value}
      onChange={(e) => onChange(e.target.value as RecipeType)}
      options={scopes.map((scope) => ({ value: scope, label: recipeTypeLabel[scope] }))}
    />
  )
}
