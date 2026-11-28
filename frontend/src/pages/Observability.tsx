/* eslint-disable @typescript-eslint/no-explicit-any */
import { useState } from 'react'
import { api } from '../api'
import { Badge, Card, fmt, JsonView, Notice, Page, Stat, Table, Tabs, useLoad } from '../ui'

export default function Observability() {
  const [tab, setTab] = useState('Summary')
  return <Page title="Observability" sub="Latency percentiles, errors, LLM calls and structured logs. Traces are on each execution; OpenTelemetry export and /metrics are available.">
    <Tabs tabs={['Summary', 'LLM calls', 'Errors', 'Logs']} value={tab} onChange={setTab} />
    {tab === 'Summary' && <Summary />}{tab === 'LLM calls' && <Calls />}{tab === 'Errors' && <Errors />}{tab === 'Logs' && <Logs />}
  </Page>
}

function Pct({ title, p }: { title: string; p?: any }) {
  if (!p || !p.count) return <Stat label={title} value="n/a" note="no data" />
  return <Stat label={title} value={fmt.ms(p.p50)} note={`p90 ${fmt.ms(p.p90)} · p95 ${fmt.ms(p.p95)} · p99 ${fmt.ms(p.p99)} · n=${p.count}`} />
}

function Summary() {
  const s = useLoad(() => api.get('/observability/summary'), [], 10000)
  const sys = useLoad(() => api.get('/system/info'))
  const d = s.data
  return <div className="stack">{d && <>
    <div className="grid g4"><Stat label="Success rate" value={fmt.pct(d.executions.success_rate)} note={`${d.executions.total} runs · ${d.executions.failed} failed`} /><Pct title="Workflow p50" p={d.workflow_latency_ms} /><Pct title="LLM call p50" p={d.llm_latency_ms} /><Pct title="Agent step p50" p={d.agent_latency_ms} /></div>
    <details><summary className="small">raw summary</summary><JsonView value={d} /></details></>}
    <Card title="System">{sys.data && <div className="stack"><div className="row"><Badge v={sys.data.environment} /><span className="small">mode {sys.data.execution_mode} · db {sys.data.database} · redis {sys.data.redis_configured ? 'configured' : 'off'} · OTel {sys.data.otel_enabled ? 'on' : 'off'} · RLS {sys.data.enable_rls ? 'on' : 'off'}</span></div>
      <div className="row small">{Object.entries(sys.data.providers).map(([k, v]) => <span key={k}><Badge v={v ? 'active' : 'draft'} /> {k}</span>)}</div>
      <div className="small muted">Prometheus scrape endpoint: <code>/metrics</code> (Bearer METRICS_TOKEN if set). Circuit breakers: {JSON.stringify(sys.data.circuit_breakers)}</div></div>}</Card></div>
}

function Calls() {
  const c = useLoad(() => api.get('/observability/llm-calls', { limit: 100 }), [], 8000)
  return <Card title="Recent LLM calls"><Table rows={c.data} cols={[{ h: 'When', r: (r: any) => fmt.dt(r.created_at) }, { h: 'Role', r: (r: any) => r.agent_role }, { h: 'Model', r: (r: any) => `${r.provider}/${r.model}` }, { h: 'Status', r: (r: any) => <Badge v={r.cached ? 'cached' : r.status} /> }, { h: 'Tokens in/out', r: (r: any) => `${r.input_tokens}/${r.output_tokens}` }, { h: 'Latency', r: (r: any) => fmt.ms(r.latency_ms) }, { h: 'Cost', r: (r: any) => r.priced ? fmt.usd(r.actual_cost) : 'unpriced' }, { h: 'Error', r: (r: any) => r.error_kind ?? '' }, { h: 'Run', r: (r: any) => <a href={`#/executions/${r.execution_id}`}>open</a> }]} /></Card>
}

function Errors() {
  const e = useLoad(() => api.get('/observability/errors'))
  const dl = useLoad(() => api.get('/dead-letters'))
  return <div className="stack"><Card title="Failure classes"><JsonView value={e.data?.by_failure_class ?? {}} /></Card><Card title="LLM errors by kind"><JsonView value={e.data?.llm_errors_by_kind ?? {}} /></Card>
    <Card title="Failed executions"><Table rows={e.data?.failed_executions} empty="No failed executions." cols={[{ h: 'Run', r: (r: any) => <a href={`#/executions/${r.id}`}>{r.id.slice(0, 8)}</a> }, { h: 'Class', r: (r: any) => r.failure_class }, { h: 'Error', r: (r: any) => r.error_message }]} /></Card>
    <Card title="Dead-letter queue"><Notice>Executions that exhausted bounded retries land here for manual review.</Notice><div style={{ height: 8 }} /><Table rows={dl.data} empty="Empty." cols={[{ h: 'Execution', r: (r: any) => <a href={`#/executions/${r.execution_id}`}>{r.execution_id?.slice(0, 8)}</a> }, { h: 'Reason', r: (r: any) => r.reason }, { h: 'When', r: (r: any) => fmt.dt(r.created_at) }]} /></Card></div>
}

function Logs() {
  const [level, setLevel] = useState('')
  const l = useLoad(() => api.get('/observability/logs', { level: level || undefined, limit: 200 }), [level], 8000)
  return <Card title="Execution logs" actions={<select style={{ width: 'auto' }} value={level} onChange={(e) => setLevel(e.target.value)}><option value="">All levels</option>{['INFO', 'WARNING', 'ERROR'].map((x) => <option key={x}>{x}</option>)}</select>}>
    <Table rows={l.data} empty="No logs." cols={[{ h: 'When', r: (r: any) => fmt.dt(r.created_at) }, { h: 'Level', r: (r: any) => <Badge v={r.level} /> }, { h: 'Step', r: (r: any) => r.step_key }, { h: 'Message', r: (r: any) => r.message }]} /></Card>
}
