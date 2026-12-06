import { useSyncExternalStore } from 'react'

// The key lives only in this browser tab; it is never bundled into the build.
const STORAGE_KEY = 'recipe.apiKey'
const listeners = new Set<() => void>()

export function getApiKey(): string | null {
  return sessionStorage.getItem(STORAGE_KEY)
}

export function setApiKey(key: string | null): void {
  if (key) sessionStorage.setItem(STORAGE_KEY, key)
  else sessionStorage.removeItem(STORAGE_KEY)
  listeners.forEach((listener) => listener())
}

function subscribe(listener: () => void) {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

export function useApiKey(): string | null {
  return useSyncExternalStore(subscribe, getApiKey)
}
