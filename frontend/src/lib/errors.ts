import { ApiError } from '../api/client'

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 409) return `ข้อมูลถูกแก้ไขหรือขัดแย้งกับข้อมูลเดิม: ${error.message}`
    if (error.status === 401 || error.status === 403) return 'API Key ไม่ถูกต้องหรือไม่มีสิทธิ์'
    return error.message
  }
  if (error instanceof Error) return error.message
  return 'เกิดข้อผิดพลาด'
}
