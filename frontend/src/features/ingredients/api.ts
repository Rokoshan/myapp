import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { api } from '../../api/client'
import type { Ingredient } from '../../api/types'

export function useIngredientSearch(q: string) {
  return useQuery({
    queryKey: ['ingredients', 'search', q],
    queryFn: () => api.get<Ingredient[]>('/api/v1/recipe-lookups/ingredients', { q, limit: 20 }),
    enabled: q.trim().length > 0,
    placeholderData: keepPreviousData,
    staleTime: 60_000,
  })
}

export function useIngredientsByCodes(codes: string[]) {
  const unique = [...new Set(codes.filter(Boolean))].sort()
  return useQuery({
    queryKey: ['ingredients', 'codes', unique],
    queryFn: () =>
      api.get<Ingredient[]>('/api/v1/recipe-lookups/ingredients', { codes: unique.join(','), limit: unique.length }),
    enabled: unique.length > 0,
    placeholderData: keepPreviousData,
    staleTime: 5 * 60_000,
  })
}
