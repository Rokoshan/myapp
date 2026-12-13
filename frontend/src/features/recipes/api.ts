import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import type {
  CostResult,
  DraftInput,
  Page,
  Recipe,
  RecipeDetail,
  RecipeImportResult,
  RecipeSummary,
  RecipeType,
  RecipeVersion,
} from '../../api/types'

// DRAFT = has an open draft; COMPLETE = no draft and already published.
export type RecipeStatusFilter = 'DRAFT' | 'COMPLETE'

export interface RecipeListFilter {
  q?: string
  recipe_type?: RecipeType
  branch_key?: string | null
  active?: boolean
  status?: RecipeStatusFilter
  page: number
  page_size: number
}

export interface CreateRecipeInput {
  recipe_code: string
  recipe_type: RecipeType
  branch_key: string | null
  output_material_code: string | null
}

export const recipeKeys = {
  all: ['recipes'] as const,
  list: (filter: RecipeListFilter) => ['recipes', 'list', filter] as const,
  detail: (id: number) => ['recipes', 'detail', id] as const,
  version: (id: number) => ['recipe-versions', id] as const,
  cost: (id: number, date: string, branch: string | null) => ['recipes', 'cost', id, date, branch] as const,
}

export function useRecipes(filter: RecipeListFilter) {
  return useQuery({
    queryKey: recipeKeys.list(filter),
    queryFn: () =>
      api.get<Page<RecipeSummary>>('/api/v1/recipes', {
        ...filter,
        // "branch_key=" (empty) means standard recipes only; omit the param for all.
        branch_key: filter.branch_key === undefined ? undefined : (filter.branch_key ?? ''),
      }),
  })
}

export function useRecipe(id: number, enabled = true) {
  return useQuery({
    queryKey: recipeKeys.detail(id),
    queryFn: () => api.get<RecipeDetail>(`/api/v1/recipes/${id}`),
    enabled: enabled && id > 0,
  })
}

export function useRecipeVersion(id: number) {
  return useQuery({
    queryKey: recipeKeys.version(id),
    queryFn: () => api.get<RecipeVersion>(`/api/v1/recipe-versions/${id}`),
  })
}

export function useRecipeCost(id: number, date: string, branch: string | null, enabled: boolean) {
  return useQuery({
    queryKey: recipeKeys.cost(id, date, branch),
    queryFn: () => api.get<CostResult>(`/api/v1/recipes/${id}/cost`, { date, branch: branch ?? undefined }),
    enabled,
    retry: false,
  })
}

function useInvalidateRecipes() {
  const client = useQueryClient()
  return () =>
    Promise.all([
      client.invalidateQueries({ queryKey: recipeKeys.all }),
      client.invalidateQueries({ queryKey: ['recipe-versions'] }),
    ])
}

export function useCreateRecipe() {
  const invalidate = useInvalidateRecipes()
  return useMutation({
    mutationFn: (input: CreateRecipeInput) => api.post<Recipe>('/api/v1/recipes', input),
    onSuccess: invalidate,
  })
}

export function useCreateDraft(recipeId: number) {
  const invalidate = useInvalidateRecipes()
  return useMutation({
    mutationFn: (input: DraftInput) => api.post<RecipeVersion>(`/api/v1/recipes/${recipeId}/versions`, input),
    onSuccess: invalidate,
  })
}

export function useUpdateDraft(versionId: number) {
  const invalidate = useInvalidateRecipes()
  return useMutation({
    mutationFn: (input: DraftInput & { lock_version: number }) =>
      api.put<RecipeVersion>(`/api/v1/recipe-versions/${versionId}`, input),
    onSuccess: invalidate,
  })
}

export function useCopyVersion() {
  const invalidate = useInvalidateRecipes()
  return useMutation({
    mutationFn: (versionId: number) => api.post<RecipeVersion>(`/api/v1/recipe-versions/${versionId}/copy`),
    onSuccess: invalidate,
  })
}

export interface TeachingInput {
  lines: { line_no: number; usage_text: string | null; note: string | null }[]
  instructions: string[]
  note: string | null
  lock_version: number
}

// Usage texts, line notes, instructions and note of a published version; costs are not affected.
export function useUpdateTeaching(versionId: number) {
  const invalidate = useInvalidateRecipes()
  return useMutation({
    mutationFn: (input: TeachingInput) =>
      api.patch<RecipeVersion>(`/api/v1/recipe-versions/${versionId}/teaching`, input),
    onSuccess: invalidate,
  })
}

export interface DisplayName {
  material_code: string
  display_name: string
  material_name: string | null
  updated_by: string | null
  updated_at: string
}

export function useDisplayNames() {
  return useQuery({
    queryKey: ['recipe-display-names'],
    queryFn: () => api.get<DisplayName[]>('/api/v1/recipe-display-names'),
  })
}

export interface DisplayNameImportResult {
  items: { row: number; material_code: string | null; display_name: string | null;
    material_name: string | null; previous_name: string | null; errors: string[] }[]
  total: number
  valid: number
  invalid: number
  committed: boolean
}

export function useDisplayNameImport(commit: boolean) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (file: File) => api.upload<DisplayNameImportResult>(
      `/api/v1/recipe-display-names/import/${commit ? 'commit' : 'preview'}`, file),
    onSuccess: () => commit ? client.invalidateQueries({ queryKey: ['recipe-display-names'] }) : undefined,
  })
}

export function useDisplayNameTemplate() {
  return useMutation({
    mutationFn: () => api.download('/api/v1/recipe-display-names/template.xlsx', 'display_names_template.xlsx'),
  })
}

export function useSaveDisplayNames() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (input: { display_name: string; material_codes: string[] }) =>
      api.post<{ saved: number }>('/api/v1/recipe-display-names', input),
    onSuccess: () => client.invalidateQueries({ queryKey: ['recipe-display-names'] }),
  })
}

export function useDeleteDisplayName() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (code: string) => api.delete(`/api/v1/recipe-display-names/${encodeURIComponent(code)}`),
    onSuccess: () => client.invalidateQueries({ queryKey: ['recipe-display-names'] }),
  })
}

export function usePublishVersion() {
  const invalidate = useInvalidateRecipes()
  return useMutation({
    mutationFn: (input: { versionId: number; effective_from: string; lock_version: number }) =>
      api.post<RecipeVersion>(`/api/v1/recipe-versions/${input.versionId}/publish`, {
        effective_from: input.effective_from,
        lock_version: input.lock_version,
      }),
    onSuccess: invalidate,
  })
}

export function useDiscardVersion() {
  const invalidate = useInvalidateRecipes()
  return useMutation({
    mutationFn: (input: { versionId: number; reason: string; lock_version: number }) =>
      api.post<RecipeVersion>(`/api/v1/recipe-versions/${input.versionId}/discard`, {
        reason: input.reason,
        lock_version: input.lock_version,
      }),
    onSuccess: invalidate,
  })
}

export interface PendingDraft {
  id: number
  recipe_id: number
  version_no: number
  recipe_name: string
  lock_version: number
  change_note: string | null
  created_by: string
  created_at: string
  recipe_code: string
  recipe_type: RecipeType
  branch_key: string | null
  output_material_code: string | null
  is_active: boolean
  last_effective_from: string | null
}

export interface BulkPublishResult {
  effective_from: string
  published: number
  failed: number
  items: {
    version_id: number
    recipe_id: number | null
    recipe_code: string | null
    recipe_name: string | null
    version_no: number | null
    ok: boolean
    error: string | null
    cost_complete?: boolean | null
  }[]
}

export function useRecipeDrafts(recipeType: RecipeType, enabled: boolean) {
  return useQuery({
    queryKey: [...recipeKeys.all, 'drafts', recipeType],
    queryFn: () => api.get<{ items: PendingDraft[] }>('/api/v1/recipe-drafts', { recipe_type: recipeType }),
    enabled,
  })
}

export function useBulkPublish() {
  const invalidate = useInvalidateRecipes()
  return useMutation({
    mutationFn: (input: { effective_from: string; items: { version_id: number; lock_version: number }[] }) =>
      api.post<BulkPublishResult>('/api/v1/recipe-drafts/publish', input),
    onSuccess: invalidate,
  })
}

export function useCostPreview(versionId: number) {
  return useMutation({
    mutationFn: (input: DraftInput & { cost_date: string; branch_key: string | null }) =>
      api.post<CostResult>(`/api/v1/recipe-versions/${versionId}/cost-preview`, input),
  })
}

export function versionImageUrl(versionId: number, imageId: string) {
  return `/api/v1/recipe-versions/${versionId}/image?v=${imageId}`
}

export function useUploadVersionImage(versionId: number) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (file: File) => api.upload<RecipeVersion>(`/api/v1/recipe-versions/${versionId}/image`, file),
    onSuccess: (version) => client.setQueryData(recipeKeys.version(versionId), version),
  })
}

export function useDeleteVersionImage(versionId: number) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: () => api.delete<RecipeVersion>(`/api/v1/recipe-versions/${versionId}/image`),
    onSuccess: (version) => client.setQueryData(recipeKeys.version(versionId), version),
  })
}

export function useDownloadVersionPdf() {
  return useMutation({
    mutationFn: ({ versionId, date, branch, filename }: { versionId: number; date: string; branch: string | null; filename: string }) => {
      const query = new URLSearchParams({ date, ...(branch ? { branch } : {}) })
      return api.download(`/api/v1/recipe-versions/${versionId}/pdf?${query}`, filename)
    },
  })
}

export function useDownloadImportTemplate() {
  return useMutation({
    mutationFn: () => api.download('/api/v1/recipe-imports/template.xlsx', 'recipe_import_template.xlsx'),
  })
}

export function useImportPreview() {
  return useMutation({
    mutationFn: (file: File) => api.upload<RecipeImportResult>('/api/v1/recipe-imports/preview', file),
  })
}

export function useImportCommit() {
  const invalidate = useInvalidateRecipes()
  return useMutation({
    mutationFn: (file: File) => api.upload<RecipeImportResult>('/api/v1/recipe-imports/commit', file),
    onSuccess: invalidate,
  })
}
