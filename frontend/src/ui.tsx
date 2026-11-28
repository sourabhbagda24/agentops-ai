/* eslint-disable @typescript-eslint/no-explicit-any */
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { ApiError, type Json } from './api'

// ---------- toasts
type T = { id: number; text: string; kind: 'ok' | 'bad' | 'info' }
let push: (t: Omit<T, 'id'>) => void = () => {}
export const toast = {
  ok: (text: string) => push({ text, kind: 'ok' }),
  err: (e: unknown) => push({ text: e instanceof Error ? e.message : String(e), kind: 'bad' }),
  info: (text: string) => push({ text, kind: 'info' }),
}
export function Toasts() {
  const [items, setItems] = useState<T[]>([])
  useEffect(() => { push = (t) => { const id = Date.now() + Math.random(); setItems((x) => [...x, { ...t, id }]); setTimeout(() => setItems((x) => x.filter((y) => y.id !== id)), 5000) } }, [])
  return <div className="toast" role="status">{items.map((i) => <div key={i.id} className={i.kind}>{i.text}</div>)}</div>
}

// ---------- data loading
export function useLoad<T = Json>(fn: () => Promise<T>, deps: unknown[] = [], pollMs = 0) {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const fnRef = useRef(fn); fnRef.current = fn
  const reload = useCallback(async (silent = false) => {
    if (!silent) setLoading(true)
    try { setData(await fnRef.current()); setError(null) } catch (e) { setError(e instanceof ApiError ? e.message : String(e)) } finally { setLoading(false) }
  }, [])
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { void reload() }, deps)
  useEffect(() => { if (!pollMs) return; const t = setInterval(() => void reload(true), pollMs); return () => clearInterval(t) }, [pollMs, reload])
  return { data, error, loading, reload, setData }
}

export async function act<T>(fn: () => Promise<T>, okMsg?: string): Promise<T | undefined> {
  try { const r = await fn(); if (okMsg) toast.ok(okMsg); return r } catch (e) { toast.err(e); return undefined }
}

// ---------- layout atoms
export function Page({ title, sub, actions, children }: { title: string; sub?: string; actions?: ReactNode; children: ReactNode }) {
  return <><div className="top"><div><h1>{title}</h1>{sub && <div className="sub">{sub}</div>}</div><div className="row">{actions}</div></div>{children}</>
}
export const Card = ({ title, actions, children }: { title?: string; actions?: ReactNode; children: ReactNode }) =>
  <section className="card">{(title || actions) && <div className="row spread" style={{ marginBottom: 10 }}><h2 style={{ margin: 0 }}>{title}</h2><div className="row">{actions}</div></div>}{children}</section>
export const Stat = ({ label, value, note }: { label: string; value: ReactNode; note?: string }) =>
  <div className="card stat"><div className="l">{label}</div><div className="v">{value}</div>{note && <div className="n">{note}</div>}</div>
export const Notice = ({ kind = 'info', children }: { kind?: 'info' | 'warn' | 'bad' | 'ok'; children: ReactNode }) => <div className={`notice ${kind === 'info' ? '' : kind}`}>{children}</div>
export const Empty = ({ children }: { children: ReactNode }) => <div className="empty">{children}</div>
export const Loading = ({ error, loading }: { error: string | null; loading: boolean }) => error ? <Notice kind="bad">{error}</Notice> : loading ? <div className="muted">Loading…</div> : null

const OK = ['succeeded', 'completed', 'ok', 'active', 'approved', 'closed', 'passed', 'production', 'healthy', 'published']
const BAD = ['failed', 'error', 'rejected', 'open', 'blocked', 'critical', 'high', 'denied', 'cancelled']
const WARN = ['awaiting_approval', 'paused', 'pending', 'queued', 'running', 'canary', 'medium', 'half_open', 'warning', 'draft']
export function Badge({ v }: { v: ReactNode }) {
  const s = String(v ?? '')
  const k = OK.includes(s) ? 'ok' : BAD.includes(s) ? 'bad' : WARN.includes(s) ? 'warn' : ''
  return <span className={`badge ${k}`}>{s || '—'}</span>
}

export function Tabs({ tabs, value, onChange }: { tabs: string[]; value: string; onChange: (t: string) => void }) {
  return <div className="tabs" role="tablist">{tabs.map((t) => <button key={t} role="tab" aria-selected={t === value} className={t === value ? 'on' : ''} onClick={() => onChange(t)}>{t}</button>)}</div>
}

export type Col<R = Json> = { h: string; r: (row: R) => ReactNode }
export function Table({ rows, cols, onRow, empty = 'Nothing here yet.' }: { rows: Json[] | null | undefined; cols: Col[]; onRow?: (r: Json) => void; empty?: string }) {
  if (!rows?.length) return <Empty>{empty}</Empty>
  return <div className="tablewrap"><table><thead><tr>{cols.map((c) => <th key={c.h}>{c.h}</th>)}</tr></thead>
    <tbody>{rows.map((r, i) => <tr key={r.id ?? i} className={onRow ? 'click' : ''} onClick={() => onRow?.(r)}>{cols.map((c) => <td key={c.h}>{c.r(r)}</td>)}</tr>)}</tbody></table></div>
}

export function Field({ label, children, hint }: { label: string; children: ReactNode; hint?: string }) {
  return <label className="f"><span>{label}</span>{children}{hint && <span style={{ fontWeight: 400 }}>{hint}</span>}</label>
}
export function JsonView({ value }: { value: unknown }) { return <pre>{JSON.stringify(value, null, 2)}</pre> }
export function KV({ data }: { data: Record<string, ReactNode> }) {
  return <dl className="kv">{Object.entries(data).map(([k, v]) => <><dt key={k + 'k'}>{k}</dt><dd key={k + 'v'}>{v ?? '—'}</dd></>)}</dl>
}

// ---------- formatting
export const fmt = {
  usd: (n: number | null | undefined) => n == null ? '—' : n === 0 ? '$0' : n < 0.01 ? `$${n.toFixed(5)}` : `$${n.toFixed(n < 1 ? 4 : 2)}`,
  pct: (n: number | null | undefined) => n == null ? '—' : `${(n * 100).toFixed(1)}%`,
  num: (n: number | null | undefined) => n == null ? '—' : n.toLocaleString(),
  ms: (n: number | null | undefined) => n == null ? '—' : n >= 1000 ? `${(n / 1000).toFixed(2)}s` : `${Math.round(n)}ms`,
  score: (n: number | null | undefined) => n == null ? 'n/a' : n.toFixed(3),
  dt: (s: string | null | undefined) => s ? new Date(s.endsWith('Z') || /[+-]\d\d:?\d\d$/.test(s) ? s : s + 'Z').toLocaleString() : '—',
}
export const parseJson = (s: string, fallback: unknown = {}) => { try { return s.trim() ? JSON.parse(s) : fallback } catch { throw new Error('Invalid JSON') } }