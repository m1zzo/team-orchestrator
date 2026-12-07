// Thin fetch wrapper. Mutations get 403 over Tailscale: the UI hides them via /api/whoami, this is the backstop.
export class ApiError extends Error {
  status: number
  constructor(status: number, msg: string) {
    super(msg)
    this.status = status
  }
}

async function handle<T>(r: Response): Promise<T> {
  const ct = r.headers.get('content-type') || ''
  const body = ct.includes('json') ? await r.json() : await r.text()
  if (!r.ok) {
    const msg = typeof body === 'string' ? body : (body?.detail ?? JSON.stringify(body))
    throw new ApiError(r.status, r.status === 403 ? 'Только чтение: изменения доступны с самого компьютера (localhost)' : String(msg))
  }
  return body as T
}

export function qs(params: Record<string, string | number | boolean | null | undefined>): string {
  const u = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) if (v !== null && v !== undefined && v !== '') u.set(k, String(v))
  const s = u.toString()
  return s ? '?' + s : ''
}

export async function get<T = unknown>(url: string): Promise<T> {
  return handle<T>(await fetch(url, { headers: { Accept: 'application/json' } }))
}

export async function post<T = unknown>(url: string, body: unknown = {}): Promise<T> {
  return handle<T>(await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }))
}

export async function postRaw<T = unknown>(url: string, data: Blob): Promise<T> {
  return handle<T>(await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: data }))
}

export function errText(e: unknown): string {
  if (e instanceof Error) return e.message
  return String(e)
}
