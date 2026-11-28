/* eslint-disable @typescript-eslint/no-explicit-any */
import { useEffect, useMemo, useState } from 'react'
import { api } from '../api'
import { act, Badge, Card, Field, fmt, Loading, Notice, Page, Stat, Table, useLoad } from '../ui'

const SNIPPET = `pip install ./sdk          # from the project root

from agentops_sdk import AgentOps
ops = AgentOps(base_url="http://localhost:8000", api_key="aop_...", project="my-app")

@ops.trace("answer")
def answer(question): ...`

export default function Traces({ openId }: { openId?: string }) {
  const [project, setProject] = useState('')
  const [status, setStatus] = useState('')
  const [q, setQ] = useState('')
  const [days, setDays] = useState(7)
  const [sel, setSel] = useState<string | null>(openId ?? null)
  useEffect(() => { if (openId) setSel(openId) }, [openId])
  const projects = useLoad(() => api.get('/traces/projects', { days }), [days], 15000)
  const list = useLoad(() => api.get('/traces', { project: project || undefined, status: status || undefined, q: q || undefined, days, limit: 100 }), [project, status, q, days], 5000)
  const totals = useMemo(() => (projects.data ?? []).reduce((a: any, p: any) => ({ traces: a.traces + p.traces, cost: a.cost + p.cost_usd, tokens: a.tokens + p.tokens, errors: a.errors + p.error_spans }), { traces: 0, cost: 0, tokens: 0, errors: 0 }), [projects.data])

  return <Page title="Traces" sub="Runs sent from any app through the SDK or the ingest API (separate from Executions, which are workflows run inside AgentOps)."
    actions={<div className="row">
      <select style={{ width: 'auto' }} value={project} onChange={(e) => setProject(e.target.value)}><option value="">All projects</option>{projects.data?.map((p: any) => <option key={p.project}>{p.project}</option>)}</select>
      <select style={{ width: 'auto' }} value={status} onChange={(e) => setStatus(e.target.value)}><option value="">Any status</option><option value="ok">ok</option><option value="error">error</option></select>
      <select style={{ width: 'auto' }} value={days} onChange={(e) => setDays(Number(e.target.value))}>{[1, 7, 30, 90].map((d) => <option key={d} value={d}>{d}d</option>)}</select>
      <input style={{ width: 180 }} placeholder="search text…" value={q} onChange={(e) => setQ(e.target.value)} />
    </div>}>
    <div className="grid g4" style={{ marginBottom: 12 }}>
      <Stat label="Traces" value={fmt.num(totals.traces)} note={`last ${days}d`} /><Stat label="Tokens" value={fmt.num(totals.tokens)} />
      <Stat label="Cost (priced spans)" value={fmt.usd(totals.cost)} note="unpriced models are not counted" /><Stat label="Error spans" value={fmt.num(totals.errors)} />
    </div>
    <div className="grid" style={{ gridTemplateColumns: 'minmax(0,1fr) minmax(0,1.5fr)', alignItems: 'start' }}>
      <Card title="Traces">
        <Loading error={list.error} loading={false} />
        {list.data && list.data.length === 0 && !q && !project && !status
          ? <div className="stack"><Notice>No traces yet. Create an API key in Settings, then send your first trace:</Notice><pre>{SNIPPET}</pre></div>
          : <Table rows={list.data?.map((t: any) => ({ ...t, id: t.trace_id }))} empty="No traces match these filters." onRow={(r) => { setSel(r.trace_id); location.hash = `#/traces/${r.trace_id}` }} cols={[
            { h: 'Status', r: (r) => <Badge v={r.status} /> }, { h: 'Name', r: (r) => <span title={r.input_preview}>{r.name}</span> }, { h: 'Project', r: (r) => r.project },
            { h: 'Spans', r: (r) => r.spans }, { h: 'Latency', r: (r) => fmt.ms(r.duration_ms) }, { h: 'Cost', r: (r) => r.cost_usd == null ? 'unpriced' : fmt.usd(r.cost_usd) },
            { h: 'Feedback', r: (r) => r.feedback == null ? '' : r.feedback > 0 ? '👍' : r.feedback < 0 ? '👎' : '±' }, { h: 'When', r: (r) => fmt.dt(r.started_at) }]} />}
      </Card>
      {sel ? <Detail key={sel} id={sel} /> : <Card><div className="muted">Select a trace to see its spans.</div></Card>}
    </div>
  </Page>
}

type SpanRow = any & { depth: number }

function order(spans: any[]): SpanRow[] {
  const ids = new Set(spans.map((s) => s.span_id))
  const kids = new Map<string | null, any[]>()
  for (const s of spans) { const p = s.parent_id && ids.has(s.parent_id) ? s.parent_id : null; kids.set(p, [...(kids.get(p) ?? []), s]) }
  const out: SpanRow[] = []
  const walk = (p: string | null, depth: number, seen: Set<string>) => {
    for (const s of kids.get(p) ?? []) { if (seen.has(s.span_id)) continue; seen.add(s.span_id); out.push({ ...s, depth }); walk(s.span_id, depth + 1, seen) }
  }
  walk(null, 0, new Set())
  return out
}

function Detail({ id }: { id: string }) {
  const t = useLoad(() => api.get(`/traces/${id}`), [id])
  const [pick, setPick] = useState<string | null>(null)
  const [comment, setComment] = useState('')
  const rows = useMemo(() => order(t.data?.spans ?? []), [t.data])
  const span = rows.find((s) => s.span_id === pick) ?? rows[0]
  const t0 = useMemo(() => Math.min(...rows.map((s) => new Date(s.started_at).getTime())), [rows])
  const total = useMemo(() => Math.max(1, ...rows.map((s) => new Date(s.started_at).getTime() - t0 + s.duration_ms)), [rows, t0])
  if (!t.data) return <Card><Loading error={t.error} loading={t.loading} /></Card>
  const d = t.data
  const vote = async (score: number) => { if (await act(() => api.post(`/traces/${id}/feedback`, { score, comment }), 'Feedback saved')) { setComment(''); void t.reload(true) } }
  return <Card title={`Trace ${id.slice(0, 12)}`} actions={<Badge v={d.status} />}>
    <div className="grid g3" style={{ marginBottom: 12 }}>
      <Stat label="Tokens" value={fmt.num(d.total_tokens)} /><Stat label="Cost" value={d.cost_usd == null ? 'unpriced' : fmt.usd(d.cost_usd)} note={d.unpriced_spans ? `${d.unpriced_spans} span(s) use a model with no price` : undefined} />
      <Stat label="Project" value={d.project} />
    </div>
    <div className="tablewrap"><table><thead><tr><th>Span</th><th>Kind</th><th>Timeline</th><th>Tokens</th></tr></thead><tbody>
      {rows.map((s) => <tr key={s.span_id} className="click" onClick={() => setPick(s.span_id)} style={s.span_id === span?.span_id ? { background: 'var(--hover, rgba(127,127,127,.12))' } : undefined}>
        <td><span style={{ paddingLeft: s.depth * 16 }}>{s.status === 'error' ? '⚠ ' : ''}{s.name}</span></td><td>{s.kind}</td>
        <td style={{ minWidth: 140 }}><div style={{ position: 'relative', height: 8, background: 'rgba(127,127,127,.15)', borderRadius: 4 }}>
          <div title={fmt.ms(s.duration_ms)} style={{ position: 'absolute', left: `${((new Date(s.started_at).getTime() - t0) / total) * 100}%`, width: `${Math.max(1.5, (s.duration_ms / total) * 100)}%`, height: 8, borderRadius: 4, background: s.status === 'error' ? '#d64545' : '#3b82f6' }} /></div>
          <div className="small muted">{fmt.ms(s.duration_ms)}</div></td>
        <td>{s.input_tokens + s.output_tokens || ''}</td></tr>)}
    </tbody></table></div>
    {span && <div className="stack" style={{ marginTop: 14 }}>
      <div className="small muted">{span.name} · {span.kind}{span.model ? ` · ${span.provider ?? ''}/${span.model}` : ''} · cost {span.model ? (span.cost_usd == null ? 'unpriced' : fmt.usd(span.cost_usd)) : 'n/a'}</div>
      {span.error && <Notice kind="bad">{span.error}</Notice>}
      <Field label="Input"><pre>{span.input || '(empty)'}</pre></Field><Field label="Output"><pre>{span.output || '(empty)'}</pre></Field>
    </div>}
    <div className="row" style={{ marginTop: 14 }}>
      <input placeholder="Feedback comment (optional)" value={comment} onChange={(e) => setComment(e.target.value)} style={{ flex: 1 }} />
      <button onClick={() => void vote(1)}>👍 Good</button><button onClick={() => void vote(-1)}>👎 Bad</button>
    </div>
    {d.feedback.length > 0 && <div className="small muted" style={{ marginTop: 8 }}>{d.feedback.map((f: any, i: number) => <div key={i}>{f.score > 0 ? '👍' : '👎'} {f.comment} · {fmt.dt(f.created_at)}</div>)}</div>}
  </Card>
}