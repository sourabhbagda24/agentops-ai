/* eslint-disable @typescript-eslint/no-explicit-any */
export type Json = any

const ROOT = '/api/v1'
const KEY = 'agentops_tokens'

type Tokens = { access_token: string; refresh_token: string }
let onAuthLost: () => void = () => {}
export const setAuthLostHandler = (fn: () => void) => { onAuthLost = fn }

export const tokens = {
  get(): Tokens | null { try { return JSON.parse(localStorage.getItem(KEY) || 'null') } catch { return null } },
  set(t: Tokens | null) { try { t ? localStorage.setItem(KEY, JSON.stringify(t)) : localStorage.removeItem(KEY) } catch { /* storage unavailable */ } },
}

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) { super(message); this.status = status }
}

function detailOf(payload: any): string {
  const d = payload?.detail
  if (typeof d === 'string') return d
  if (Array.isArray(d)) return d.map((x) => `${(x.loc || []).slice(1).join('.')}: ${x.msg}`).join('; ')
  if (d && typeof d === 'object') return d.message || JSON.stringify(d)
  return 'Request failed'
}

let refreshing: Promise<boolean> | null = null
async function refresh(): Promise<boolean> {
  const t = tokens.get()
  if (!t?.refresh_token) return false
  refreshing ??= (async () => {
    try {
      const r = await fetch(`${ROOT}/auth/refresh`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ refresh_token: t.refresh_token }) })
      if (!r.ok) return false
      tokens.set(await r.json())
      return true
    } catch { return false } finally { setTimeout(() => { refreshing = null }, 0) }
  })()
  return refreshing
}

async function request<T = Json>(method: string, path: string, body?: unknown, retry = true): Promise<T> {
  const t = tokens.get()
  const isForm = typeof FormData !== 'undefined' && body instanceof FormData
  const res = await fetch(`${ROOT}${path}`, {
    method,
    headers: { ...(isForm ? {} : { 'Content-Type': 'application/json' }), ...(t ? { Authorization: `Bearer ${t.access_token}` } : {}) },
    body: body === undefined ? undefined : isForm ? (body as FormData) : JSON.stringify(body),
  })
  if (res.status === 401 && retry && !path.startsWith('/auth/login') && !path.startsWith('/auth/register')) {
    if (await refresh()) return request<T>(method, path, body, false)
    tokens.set(null); onAuthLost()
  }
  if (!res.ok) throw new ApiError(res.status, detailOf(await res.json().catch(() => ({}))))
  if (res.status === 204) return undefined as T
  const ct = res.headers.get('content-type') || ''
  return (ct.includes('json') ? res.json() : res.text()) as Promise<T>
}

const qs = (params?: Record<string, unknown>) => {
  const p = Object.entries(params || {}).filter(([, v]) => v !== undefined && v !== null && v !== '')
  return p.length ? '?' + new URLSearchParams(p.map(([k, v]) => [k, String(v)])).toString() : ''
}

export const api = {
  get: <T = Json>(path: string, params?: Record<string, unknown>) => request<T>('GET', path + qs(params)),
  post: <T = Json>(path: string, body?: unknown) => request<T>('POST', path, body ?? {}),
  put: <T = Json>(path: string, body?: unknown) => request<T>('PUT', path, body ?? {}),
  patch: <T = Json>(path: string, body?: unknown) => request<T>('PATCH', path, body ?? {}),
  del: <T = Json>(path: string) => request<T>('DELETE', path),
  upload: <T = Json>(path: string, form: FormData) => request<T>('POST', path, form),
}

/** Server-sent events over fetch so the Authorization header can be sent. Returns a stop function. */
export function streamExecution(id: string, onEvent: (event: string, data: any) => void, onDone: () => void): () => void {
  const ctl = new AbortController()
  const t = tokens.get()
  ;(async () => {
    try {
      const res = await fetch(`${ROOT}/executions/${id}/stream`, { headers: t ? { Authorization: `Bearer ${t.access_token}` } : {}, signal: ctl.signal })
      if (!res.ok || !res.body) return
      const reader = res.body.getReader()
      const dec = new TextDecoder()
      let buf = ''
      for (;;) {
        const { done, value } = await reader.read()
        if (done) break
        buf += dec.decode(value, { stream: true })
        let i: number
        while ((i = buf.indexOf('\n\n')) >= 0) {
          const chunk = buf.slice(0, i); buf = buf.slice(i + 2)
          const ev = /^event: (.*)$/m.exec(chunk)?.[1] || 'message'
          const data = /^data: (.*)$/m.exec(chunk)?.[1]
          if (data) { try { onEvent(ev, JSON.parse(data)) } catch { /* ignore malformed frame */ } }
        }
      }
    } catch { /* aborted or network error */ } finally { onDone() }
  })()
  return () => ctl.abort()
}
