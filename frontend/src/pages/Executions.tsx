/* eslint-disable @typescript-eslint/no-explicit-any */
import { useEffect, useMemo, useState } from 'react'
import { api, streamExecution } from '../api'
import { act, Badge, Card, Field, fmt, JsonView, KV, Loading, Notice, Page, Stat, Table, Tabs, toast, useLoad } from '../ui'

const LIVE = ['queued', 'running']

export default function Executions({ openId }: { openId?: string }) {
  const [status, setStatus] = useState('')
  const list = useLoad(() => api.get('/executions', { status: status || undefined, limit: 100 }), [status], 5000)
  const [sel, setSel] = useState<string | null>(openId ?? null)
  useEffect(() => { if (openId) setSel(openId) }, [openId])
  return <Page title="Executions" sub="History, live monitoring, traces and diagnosis."
    actions={<select style={{ width: 'auto' }} value={status} onChange={(e) => setStatus(e.target.value)}><option value="">All statuses</option>{['queued', 'running', 'succeeded', 'failed', 'awaiting_approval', 'paused', 'cancelled', 'rejected'].map((s) => <option key={s}>{s}</option>)}</select>}>
    <div className="grid" style={{ gridTemplateColumns: 'minmax(0,1fr) minmax(0,1.4fr)', alignItems: 'start' }}>
      <Card title="Runs"><Loading error={list.error} loading={false} /><Table rows={list.data} onRow={(r) => { setSel(r.id); location.hash = `#/executions/${r.id}` }} cols={[
        { h: 'Status', r: (r) => <Badge v={r.status} /> }, { h: 'Input', r: (r) => <span title={r.input_text}>{r.input_text.slice(0, 48)}{r.input_text.length > 48 ? '…' : ''}</span> },
        { h: 'Tokens', r: (r) => fmt.num(r.total_tokens) }, { h: 'Score', r: (r) => fmt.score(r.evaluation?.overall_score) }, { h: 'When', r: (r) => fmt.dt(r.created_at) }]} /></Card>
      {sel ? <Detail key={sel} id={sel} /> : <Card><div className="muted">Select an execution.</div></Card>}
    </div>
  </Page>
}

function Detail({ id }: { id: string }) {
  const ex = useLoad(() => api.get(`/executions/${id}`), [id])
  const [tab, setTab] = useState('Output')
  const [live, setLive] = useState<any[]>([])
  const [mail, setMail] = useState<string | null>(null)  // null = closed; otherwise the 'to' text
  const e = ex.data
  useEffect(() => {
    if (!e || !LIVE.includes(e.status)) return
    const stop = streamExecution(id, (ev, data) => { if (ev === 'step') setLive((l) => [...l.filter((x) => x.sequence !== data.sequence), data]) }, () => void ex.reload(true))
    return stop
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id, e?.status])
  if (!e) return <Card><Loading error={ex.error} loading={ex.loading} /></Card>
  const events = e.events?.length ? e.events : live
  const run = (fn: () => Promise<any>, msg: string) => async () => { const r = await act(fn, msg); if (r) { void ex.reload(); if (r.id && r.id !== id && msg.startsWith('Replay')) location.hash = `#/executions/${r.id}` } }
  return <Card title={`Execution ${id.slice(0, 8)}`} actions={<Badge v={e.status} />}>
    <div className="row" style={{ marginBottom: 12 }}>
      {LIVE.includes(e.status) && <button onClick={run(() => api.post(`/executions/${id}/cancel`), 'Cancelled')}>Cancel</button>}
      {e.status === 'running' && <button onClick={run(() => api.post(`/executions/${id}/pause`), 'Pause requested')}>Pause</button>}
      {e.status === 'paused' && <button onClick={run(() => api.post(`/executions/${id}/resume`), 'Resumed')}>Resume</button>}
      {e.status === 'failed' && <button onClick={run(() => api.post(`/executions/${id}/remediate`, { action: 'retry' }), 'Retry started')}>Retry</button>}
      {e.status === 'failed' && <button onClick={run(() => api.post(`/executions/${id}/remediate`, { action: 'retry_fallback' }), 'Retry with fallback started')}>Retry with fallback</button>}
      <button onClick={run(() => api.post(`/executions/${id}/replay`), 'Replay started (recorded responses, no side effects)')}>Replay</button>
      <button onClick={() => void ex.reload()}>Refresh</button>
      <button onClick={() => setMail(mail === null ? '' : null)}>Email this run</button>
    </div>
    {mail !== null && <div className="row" style={{ marginBottom: 12 }}>
      <input style={{ flex: 1 }} placeholder="send to (empty = my login email; separate several with commas)" value={mail} onChange={(ev) => setMail(ev.target.value)} />
      <button className="primary" onClick={async () => { const to = mail.split(',').map((x) => x.trim()).filter(Boolean); if (await act(() => api.post(`/executions/${id}/email`, { to: to.length ? to : null, include_steps: true }), 'Email sent')) setMail(null) }}>Send</button>
    </div>}
    {e.status === 'awaiting_approval' && <Notice kind="warn">Waiting for a human decision. <a href="#/approvals">Open approvals</a></Notice>}
    {e.error_message && <Notice kind="bad">{e.failure_class ? `${e.failure_class}: ` : ''}{e.error_message}</Notice>}
    <div className="grid g4" style={{ margin: '12px 0' }}>
      <Stat label="Tokens" value={fmt.num(e.total_tokens)} /><Stat label="Actual cost" value={fmt.usd(e.actual_cost)} note={e.actual_cost === 0 ? 'mock or unpriced models' : undefined} />
      <Stat label="Score" value={fmt.score(e.evaluation?.overall_score)} note={e.evaluation?.evaluator_type} /><Stat label="Revisions" value={e.revision_count} note={`attempt ${e.attempt}`} />
    </div>
    <Tabs tabs={['Output', 'Events', 'Trace', 'Evaluation', 'LLM calls', 'Diagnosis', 'Feedback']} value={tab} onChange={setTab} />
    {tab === 'Output' && <div className="stack"><Field label="Input"><pre>{e.input_text}</pre></Field><Field label="Output"><pre>{e.output_text || '(no output yet)'}</pre></Field></div>}
    {tab === 'Events' && <Table rows={events} cols={[{ h: '#', r: (r: any) => r.sequence }, { h: 'Event', r: (r: any) => r.event_type }, { h: 'Step', r: (r: any) => r.step_key ?? r.agent_role }, { h: 'Message', r: (r: any) => r.message }, { h: 'Tokens', r: (r: any) => r.tokens }]} />}
    {tab === 'Trace' && <Trace id={id} />}
    {tab === 'Evaluation' && (e.evaluation ? <div className="stack"><Notice>{e.evaluation.evaluator_type === 'lexical+judge' ? 'Overall = 50% lexical-proxy metrics (token overlap) + 50% LLM judge score (judge_score).' : 'Scores are lexical-proxy metrics (token overlap), not a semantic judgement.'} A metric shows “n/a” when its inputs (retrieved evidence, a reference answer) were not available — it is never silently set to 1.</Notice>
      <Table rows={Object.entries(e.evaluation.details_json?.metrics ?? {}).map(([k, v]) => ({ id: k, k, v }))} cols={[{ h: 'Metric', r: (r: any) => r.k }, { h: 'Score', r: (r: any) => fmt.score(r.v as number | null) }]} />
      {e.evaluation.details_json?.unsupported_claims?.length > 0 && <JsonView value={e.evaluation.details_json.unsupported_claims} />}</div> : <div className="muted">Not evaluated yet.</div>)}
    {tab === 'LLM calls' && <Calls id={id} />}
    {tab === 'Diagnosis' && <Diagnosis id={id} />}
    {tab === 'Feedback' && <Feedback id={id} />}
  </Card>
}

function Trace({ id }: { id: string }) {
  const t = useLoad(() => api.get(`/executions/${id}/trace`), [id])
  const spans: any[] = t.data?.spans ?? []
  const total = useMemo(() => Math.max(t.data?.total_ms ?? 0, 1), [t.data])
  const depth = (s: any): number => { let d = 0; let p = s; const by = Object.fromEntries(spans.map((x) => [x.id, x])); while (p?.parent_id && by[p.parent_id]) { d++; p = by[p.parent_id] } return d }
  if (!spans.length) return <Loading error={t.error} loading={t.loading} />
  return <div className="stack"><div className="small muted">Total {fmt.ms(t.data.total_ms)} · trace {t.data.trace_id}</div>
    {spans.map((s) => <div key={s.id} style={{ display: 'grid', gridTemplateColumns: '260px 1fr 70px', gap: 8, alignItems: 'center' }} title={JSON.stringify(s.attributes)}>
      <div style={{ paddingLeft: depth(s) * 14, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}><span className="badge">{s.kind}</span> {s.name}</div>
      <div className="wf"><i className={s.status === 'error' ? 'err' : s.kind} style={{ left: `${(s.offset_ms / total) * 100}%`, width: `${Math.max((s.duration_ms / total) * 100, 0.5)}%` }} /></div>
      <div className="small mono">{fmt.ms(s.duration_ms)}</div></div>)}</div>
}

function Calls({ id }: { id: string }) {
  const c = useLoad(() => api.get('/observability/llm-calls', { execution_id: id }), [id])
  const t = useLoad(() => api.get('/observability/tool-calls', { execution_id: id }), [id])
  return <div className="stack"><Table rows={c.data} cols={[{ h: 'Step', r: (r: any) => r.step_key }, { h: 'Model', r: (r: any) => `${r.provider}/${r.model}` }, { h: 'Status', r: (r: any) => <Badge v={r.cached ? 'cached' : r.status} /> }, { h: 'In/Out', r: (r: any) => `${r.input_tokens}/${r.output_tokens}` }, { h: 'Latency', r: (r: any) => fmt.ms(r.latency_ms) }, { h: 'Cost', r: (r: any) => r.priced ? fmt.usd(r.actual_cost) : 'unpriced' }, { h: 'Attempt', r: (r: any) => r.attempt }]} />
    <h3>Tool calls</h3><Table rows={t.data} empty="No tool calls." cols={[{ h: 'Step', r: (r: any) => r.step_key }, { h: 'Tool', r: (r: any) => r.tool_name }, { h: 'Status', r: (r: any) => <Badge v={r.status} /> }, { h: 'Error', r: (r: any) => r.error ?? '' }]} /></div>
}

function Diagnosis({ id }: { id: string }) {
  const d = useLoad(() => api.get(`/executions/${id}/diagnosis`), [id])
  if (!d.data) return <Loading error={d.error} loading={d.loading} />
  return <div className="stack"><KV data={{ Classification: d.data.classification, 'Root cause': d.data.root_cause }} />{d.data.evidence?.length > 0 && <JsonView value={d.data.evidence} />}
    {d.data.recommendations?.length > 0 && <ul>{d.data.recommendations.map((r: any, i: number) => <li key={i}>{typeof r === 'string' ? r : r.text ?? JSON.stringify(r)}</li>)}</ul>}</div>
}

function Feedback({ id }: { id: string }) {
  const [f, setF] = useState({ rating: 4, comment: '', corrected_output: '' })
  return <form className="stack" onSubmit={async (e) => { e.preventDefault(); if (await act(() => api.post(`/executions/${id}/feedback`, { ...f, corrected_output: f.corrected_output || null }), 'Feedback saved')) setF({ rating: 4, comment: '', corrected_output: '' }) }}>
    <Field label="Rating (1–5)"><input type="number" min={1} max={5} value={f.rating} onChange={(e) => setF({ ...f, rating: Number(e.target.value) })} /></Field>
    <Field label="Comment"><textarea value={f.comment} onChange={(e) => setF({ ...f, comment: e.target.value })} /></Field>
    <Field label="Corrected output (optional — the original is preserved)"><textarea value={f.corrected_output} onChange={(e) => setF({ ...f, corrected_output: e.target.value })} /></Field>
    <div className="row"><button className="primary">Save feedback</button><button type="button" onClick={() => toast.info('Feedback is stored for evaluation datasets and review; it does not auto-retrain anything.')}>What happens to this?</button></div></form>
}