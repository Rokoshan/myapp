import { getUser } from '../auth/sessionStore'

export class ApiError extends Error {
  readonly status: number
  readonly detail: unknown

  constructor(status: number, message: string, detail: unknown) {
    super(message)
    this.status = status
    this.detail = detail
  }
}

type Query = Record<string, string | number | boolean | null | undefined>

function buildUrl(path: string, query?: Query): string {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(query ?? {})) {
    if (value !== undefined && value !== null && value !== '') params.set(key, String(value))
  }
  const qs = params.toString()
  return qs ? `${path}?${qs}` : path
}

// FastAPI returns {detail: string}, {detail: [{loc, msg}]} for validation errors,
// or {detail: string[]} for recipe business-rule errors.
function messageFrom(detail: unknown, fallback: string): string {
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    return detail
      .map((item: string | { loc?: unknown[]; msg?: string }) =>
        typeof item === 'string' ? item : [item.loc?.slice(1).join('.'), item.msg].filter(Boolean).join(': '),
      )
      .join('\n')
  }
  return fallback
}

async function send(method: string, path: string, options: { query?: Query; body?: unknown; accept?: string }) {
  const headers: Record<string, string> = { Accept: options.accept ?? 'application/json' }
  headers['X-Portal-Request'] = '1'
  const user = getUser()
  if (user && method !== 'GET') headers['X-CSRF-Token'] = user.csrf_token
  let body: BodyInit | undefined
  // FormData sets its own multipart Content-Type with the boundary.
  if (options.body instanceof FormData) body = options.body
  else if (options.body !== undefined) {
    headers['Content-Type'] = 'application/json'
    body = JSON.stringify(options.body)
  }

  const response = await fetch(buildUrl(path, options.query), { method, headers, body, credentials: 'same-origin' })
  if (!response.ok) {
    const text = await response.text()
    let data: unknown = text || null
    try {
      data = JSON.parse(text)
    } catch {
      // plain-text error body
    }
    const detail = (data as { detail?: unknown } | null)?.detail ?? data
    throw new ApiError(response.status, messageFrom(detail, `HTTP ${response.status}`), detail)
  }
  return response
}

async function request<T>(method: string, path: string, options: { query?: Query; body?: unknown } = {}): Promise<T> {
  const response = await send(method, path, options)
  if (response.status === 204) return undefined as T
  const text = await response.text()
  if (!text) return null as T
  try {
    return JSON.parse(text) as T
  } catch {
    return text as T
  }
}

async function download(path: string, filename: string): Promise<void> {
  const response = await send('GET', path, { accept: '*/*' })
  const url = URL.createObjectURL(await response.blob())
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.click()
  URL.revokeObjectURL(url)
}

export const api = {
  get: <T>(path: string, query?: Query) => request<T>('GET', path, { query }),
  post: <T>(path: string, body?: unknown) => request<T>('POST', path, { body: body ?? {} }),
  put: <T>(path: string, body: unknown) => request<T>('PUT', path, { body }),
  patch: <T>(path: string, body: unknown) => request<T>('PATCH', path, { body }),
  delete: <T>(path: string) => request<T>('DELETE', path),
  upload: <T>(path: string, file: File, field = 'file') => {
    const form = new FormData()
    form.append(field, file)
    return request<T>('POST', path, { body: form })
  },
  download,
}
