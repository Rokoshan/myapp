import { useQuery } from '@tanstack/react-query'
import { api } from '../../api/client'
import type { Branch } from '../../api/types'

export function useBranches() {
  return useQuery({
    queryKey: ['branches'],
    queryFn: () => api.get<Branch[]>('/api/v1/recipe-lookups/branches'),
    staleTime: 30 * 60_000,
  })
}
