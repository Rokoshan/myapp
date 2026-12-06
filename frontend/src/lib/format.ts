import dayjs from 'dayjs'
import type { RecipeType, VersionStatus } from '../api/types'

const moneyFormat = new Intl.NumberFormat('th-TH', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
const quantityFormat = new Intl.NumberFormat('th-TH', { maximumFractionDigits: 6 })

// Display only; all calculations stay on the backend.
export function formatMoney(value: string | null | undefined): string {
  return value == null ? '-' : moneyFormat.format(Number(value))
}

export function formatQuantity(value: string | null | undefined): string {
  return value == null ? '-' : quantityFormat.format(Number(value))
}

export function formatDate(value: string | null | undefined): string {
  return value ? dayjs(value).format('DD/MM/YYYY') : '-'
}

export function formatDateTime(value: string | null | undefined): string {
  return value ? dayjs(value).format('DD/MM/YYYY HH:mm') : '-'
}

export const recipeTypeLabel: Record<RecipeType, string> = {
  CENTRAL_KITCHEN: 'ครัวกลาง',
  BRANCH: 'สาขา',
}

export const statusLabel: Record<VersionStatus, { text: string; color: string }> = {
  DRAFT: { text: 'ร่าง', color: 'gold' },
  PUBLISHED: { text: 'ใช้งาน', color: 'green' },
  DISCARDED: { text: 'ยกเลิก', color: 'default' },
}
