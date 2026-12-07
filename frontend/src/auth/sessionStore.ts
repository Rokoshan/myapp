import { useSyncExternalStore } from 'react'

export type Permission = 'recipes.view' | 'recipes.edit' | 'recipes.publish' | 'material_cost.view'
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
