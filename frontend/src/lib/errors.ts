import { ApiError } from '../api/client'

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 409) return `ข้อมูลถูกแก้ไขหรือขัดแย้งกับข้อมูลเดิม: ${error.message}`
    if ((error.status === 401 || error.status === 403) && !error.message) return 'ไม่มีสิทธิ์เข้าถึง กรุณาเข้าสู่ระบบใหม่'
    return error.message
  }
  if (error instanceof Error) return error.message
  return 'เกิดข้อผิดพลาด'
}
