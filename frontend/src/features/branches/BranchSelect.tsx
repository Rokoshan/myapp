import { Select } from 'antd'
import { useBranches } from './api'

interface Props {
  value?: string | null
  onChange?: (value: string | null) => void
  allowAll?: boolean
  allLabel?: string
  disabled?: boolean
  style?: React.CSSProperties
}

// Empty string in the select represents NULL (standard / all branches).
export function BranchSelect({ value, onChange, allowAll = true, allLabel = 'ทุกสาขา (มาตรฐาน)', disabled, style }: Props) {
  const { data = [], isLoading } = useBranches()
  const options = [
    ...(allowAll ? [{ value: '', label: allLabel }] : []),
    ...data.map((b) => ({ value: b.branch_key, label: `${b.branch_key} - ${b.branch_name}` })),
  ]
  return (
    <Select
      value={value ?? ''}
      options={options}
      loading={isLoading}
      disabled={disabled}
      style={{ minWidth: 200, ...style }}
      showSearch={{ optionFilterProp: 'label' }}
      onChange={(v: string) => onChange?.(v === '' ? null : v)}
    />
  )
}
