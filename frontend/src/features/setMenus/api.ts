import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import type dayjs from 'dayjs'
import { api } from '../../api/client'

const PATH = '/api/v1/set-menus'

export interface SetMenuLine {
  line_no?: number
  product_code: string
  product_name?: string | null
  choice_group: string | null
  quantity: string
  unit_cost?: string | null
  extra_price?: string | null
}
export interface UpchargeOption {
  product_code: string
  product_name: string | null
  choice_group: string
  quantity: string
  extra_price: string
  unit_cost: string | null
  food_cost_percent: string | null
}
export interface SetMenu {
  set_code: string
  set_name: string | null
  note: string | null
  is_active: boolean
  updated_by: string | null
  updated_at: string
  product_name: string | null
  group_name: string | null
  price_eat_in: string | null
  standard_cost: string | null
  standard_extra_price: string
  standard_price: string | null
  food_cost_percent: string | null
  upcharge_options: UpchargeOption[]
  missing_components: string[]
  items: SetMenuLine[]
}
export interface DetectedComponent {
  product_code: string
  product_name: string | null
  quantity: string
  amount: string
  per_set: string | null
  unit_cost: string | null
  extra_price: string | null
}
export interface DetectedSet {
  set_code: string
  set_name: string | null
  defined: boolean
  not_set: boolean
  set_quantity: string
  component_amount: string
  components: DetectedComponent[]
}
interface DetectedResponse { year: number; month: number; items: DetectedSet[] }
export interface SetMenuInput {
  set_name?: string | null
  note?: string | null
  is_active: boolean
  items: { product_code: string; choice_group?: string | null; quantity: number }[]
}

const keys = { all: ['set-menus'] as const }

export function useSetMenus() {
  return useQuery({
    queryKey: [...keys.all, 'list'],
    queryFn: () => api.get<{ items: SetMenu[]; price_month: { year: number; month: number } | null }>(PATH),
  })
}

export function useDetectedSetMenus(month: dayjs.Dayjs | null) {
  return useQuery({
    queryKey: [...keys.all, 'detected', month?.format('YYYY-MM')],
    queryFn: () => api.get<DetectedResponse>(`${PATH}/detected`,
      month ? { year: month.year(), month: month.month() + 1 } : undefined),
  })
}

function invalidate(client: ReturnType<typeof useQueryClient>) {
  void client.invalidateQueries({ queryKey: keys.all })
  void client.invalidateQueries({ queryKey: ['food-cost'] })
}

export function useSaveSetMenu() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ code, input }: { code: string; input: SetMenuInput }) =>
      api.put(`${PATH}/${encodeURIComponent(code)}`, input),
    onSuccess: () => invalidate(client),
  })
}

export function useDeleteSetMenu() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (code: string) => api.delete(`${PATH}/${encodeURIComponent(code)}`),
    onSuccess: () => invalidate(client),
  })
}

export interface NotSet { product_code: string; product_name: string | null; updated_by: string | null; updated_at: string }

export function useNotSets() {
  return useQuery({
    queryKey: [...keys.all, 'not-sets'],
    queryFn: () => api.get<{ items: NotSet[] }>(`${PATH}/not-sets`),
  })
}

export function useMarkNotSet() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ code, name }: { code: string; name: string | null }) =>
      api.put(`${PATH}/not-sets/${encodeURIComponent(code)}`, { product_name: name }),
    onSuccess: () => invalidate(client),
  })
}

export function useUnmarkNotSet() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (code: string) => api.delete(`${PATH}/not-sets/${encodeURIComponent(code)}`),
    onSuccess: () => invalidate(client),
  })
}
