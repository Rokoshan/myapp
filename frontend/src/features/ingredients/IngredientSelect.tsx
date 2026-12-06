import { Select, Typography } from 'antd'
import { useState } from 'react'
import type { Ingredient } from '../../api/types'
import { useDebouncedValue } from '../../lib/useDebouncedValue'
import { useIngredientSearch } from './api'

interface Props {
  value?: string
  // Shown before search results load, e.g. a code saved in an existing formula.
  known?: Ingredient | { code: string; name: string }
  onChange?: (code: string, ingredient: Ingredient | undefined) => void
  disabled?: boolean
  status?: 'error'
  placeholder?: string
}

export function IngredientSelect({ value, known, onChange, disabled, status, placeholder }: Props) {
  const [search, setSearch] = useState('')
  const q = useDebouncedValue(search, 300)
  const { data = [], isFetching } = useIngredientSearch(q)

  const options = data.map((item) => ({
    value: item.code,
    label: `${item.code} - ${item.name}`,
    ingredient: item,
  }))
  if (value && !options.some((o) => o.value === value)) {
    options.unshift({
      value,
      label: known ? `${known.code} - ${known.name}` : value,
      ingredient: known && 'units' in known ? known : (undefined as unknown as Ingredient),
    })
  }

  return (
    <Select
      showSearch={{ filterOption: false, onSearch: setSearch }}
      value={value || undefined}
      options={options}
      loading={isFetching}
      disabled={disabled}
      status={status}
      placeholder={placeholder ?? 'ค้นหารหัสหรือชื่อวัตถุดิบ'}
      style={{ width: '100%' }}
      notFoundContent={
        q ? (isFetching ? 'กำลังค้นหา...' : 'ไม่พบวัตถุดิบ') : <Typography.Text type="secondary">พิมพ์เพื่อค้นหา</Typography.Text>
      }
      onChange={(code: string, option) => {
        const selected = Array.isArray(option) ? option[0] : option
        onChange?.(code, (selected as { ingredient?: Ingredient } | undefined)?.ingredient)
      }}
    />
  )
}
