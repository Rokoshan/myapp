import { useSyncExternalStore } from 'react'
import type { RecipeType } from '../api/types'

export type Permission =
  | 'recipes.view'
  | 'recipes.edit'
  | 'recipes.publish'
  | 'material_cost.view'
  | 'food_cost.view'
  | 'scope.central_kitchen'
  | 'scope.branch'
  | 'withdrawals.central_kitchen'
  | 'withdrawals.branch'
  | 'waste.central_kitchen'
  | 'waste.branch'
  | 'stock_movement.view'
  | 'pnl.view'
export const wastePermissions: Permission[] = ['waste.central_kitchen', 'waste.branch']
export interface PortalUser {
  username: string
  admin: boolean
  permissions: Permission[]
  csrf_token: string
}

let user: PortalUser | null | undefined
const listeners = new Set<() => void>()

export const getUser = () => user
export function setUser(value: PortalUser | null) {
  user = value
  listeners.forEach((listener) => listener())
}
export function useUser() {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener)
      return () => { listeners.delete(listener) }
    },
    getUser,
  )
}
export function usePermission(permission: Permission) {
  return useUser()?.permissions.includes(permission) ?? false
}
/** Recipe types (data scopes) the user may access, Central Kitchen first. */
export function useRecipeScopes(): RecipeType[] {
  const permissions = useUser()?.permissions ?? []
  const scopes: RecipeType[] = []
  if (permissions.includes('scope.central_kitchen')) scopes.push('CENTRAL_KITCHEN')
  if (permissions.includes('scope.branch')) scopes.push('BRANCH')
  return scopes
}
export const withdrawalPermissions: Permission[] = ['withdrawals.central_kitchen', 'withdrawals.branch']
/** Withdrawal report scopes the user may view, Central Kitchen first. */
export function useWithdrawalScopes(): RecipeType[] {
  const permissions = useUser()?.permissions ?? []
  const scopes: RecipeType[] = []
  if (permissions.includes('withdrawals.central_kitchen')) scopes.push('CENTRAL_KITCHEN')
  if (permissions.includes('withdrawals.branch')) scopes.push('BRANCH')
  return scopes
}
