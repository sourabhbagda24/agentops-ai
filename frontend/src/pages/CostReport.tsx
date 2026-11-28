/* eslint-disable @typescript-eslint/no-explicit-any */
import { useState } from 'react'
import { api } from '../api'
import { Card, Loading, Notice, Page, Stat, Table, useLoad } from '../ui'

const usd = (v: number) => (v >= 1 ? `$${v.toFixed(2)}` : `$${v.toFixed(5)}`)
const tok = (v: number) => (v >= 1000 ? `${(v / 1000).toFixed(1)}k` : String(v))

/** Share of total cost as a small bar, so the biggest spender stands out at a glance. */
const Share = ({ part, total }: { part: number; total: number }) => {
  const p = total > 0 ? Math.round((part / total) * 100) : 0
  return <div className="row" style={{ gap: 6 }}><div style={{ width: 70, height: 8, background: 'rgba(128,128,128,.25)', borderRadius: 4 }}><div style={{ width: `${p}%`, height: 8, background: 'var(--accent, #6366f1)', borderRadius: 4 }} /></div><span className="small muted">{p}%</span></div>
}

export default function CostReport() {
  const [days, setDays] = useState(7)
  const rep = useLoad(() => api.get('/cost/report', { days }), [days])
  const r = rep.data
  const t = r?.total
  const tips: string[] = []
  if (t) {
    if (t.calls === 0) tips.push('No model calls in this period yet. Run a workflow or ask a document question first.')
    if (t.calls > 0 && t.cache_hit_rate < 0.1) tips.push(`Only ${Math.round(t.cache_hit_rate * 100)}% of calls came from the cache. Repeated or similar prompts are not being reused much.`)
    if (t.error_rate > 0.05) tips.push(`${Math.round(t.error_rate * 100)}% of calls failed. Failed calls still cost retries and time, check Observability for the error kinds.`)
    const top = r.by_model?.[0]
    if (top && t.cost > 0 && top.cost / t.cost > 0.7 && r.by_model.length > 1) tips.push(`${top.model} produces ${Math.round((top.cost / t.cost) * 100)}% of the cost. Check whether cheaper models can do the simpler steps (Models & Routing).`)
    const bg = (r.by_purpose || []).filter((p: any) => p.purpose !== 'step' && p.purpose !== 'rag-chat')
    const bgCost = bg.reduce((s: number, p: any) => s + p.cost, 0)
    if (t.cost > 0 && bgCost / t.cost > 0.3) tips.push(`${Math.round((bgCost / t.cost) * 100)}% of the cost is evaluation, judge or benchmark traffic, not real work.`)
    const avgIn = t.calls ? t.input_tokens / t.calls : 0
    if (avgIn > 3000) tips.push(`Average prompt is ${tok(Math.round(avgIn))} tokens. Long prompts are the main cost driver: trim previous-step text or retrieve fewer chunks.`)
  }
  const cols = (key: string, label: string) => [
    { h: label, r: (x: any) => <span className="small">{x[key]}</span> },
    { h: 'Calls', r: (x: any) => x.calls }, { h: 'Cached', r: (x: any) => x.cached }, { h: 'Errors', r: (x: any) => x.errors },
    { h: 'Tokens', r: (x: any) => tok(x.tokens) }, { h: 'Cost', r: (x: any) => usd(x.cost) },
    { h: 'Share', r: (x: any) => <Share part={x.cost} total={t?.cost ?? 0} /> },
  ]
  return <Page title="Cost report" sub="Where the money and tokens went, and what the cache saved.">
    <Card title="Period" actions={<select style={{ width: 'auto' }} value={days} onChange={(e) => setDays(Number(e.target.value))}>{[1, 7, 30, 90].map((d) => <option key={d} value={d}>last {d} day{d > 1 ? 's' : ''}</option>)}</select>}>
      <Loading error={rep.error} loading={rep.loading} />
      {t && <div className="grid" style={{ gridTemplateColumns: 'repeat(4, minmax(0,1fr))' }}>
        <Stat label="Total cost" value={usd(t.cost)} note={`${t.calls} calls · ${tok(t.tokens)} tokens`} />
        <Stat label="Cache hit rate" value={`${Math.round(t.cache_hit_rate * 100)}%`} note={`${t.cached} calls answered from cache`} />
        <Stat label="Saved by cache (est.)" value={usd(t.cache_saving_estimate)} note="tokens served from cache x average price paid" />
        <Stat label="Avg cost per paid call" value={usd(t.avg_cost_per_call)} note={`${Math.round(t.error_rate * 100)}% of calls failed`} />
      </div>}
      {r?.truncated && <Notice kind="warn">More than 20,000 calls in this period; only the newest 20,000 are counted.</Notice>}
    </Card>
    {tips.length > 0 && <Card title="What stands out">{tips.map((x) => <div key={x} className="small" style={{ marginBottom: 6 }}>• {x}</div>)}</Card>}
    {r && <>
      <Card title="By purpose"><div className="small muted" style={{ marginBottom: 6 }}>step = workflow work, rag-chat = Ask documents, doc-profile = document card, rag-eval = question writing, judge/benchmark/experiment = quality checks.</div><Table rows={r.by_purpose} empty="No calls." cols={cols('purpose', 'Purpose')} /></Card>
      <Card title="By model"><Table rows={r.by_model} empty="No calls." cols={cols('model', 'Model')} /></Card>
      <Card title="By agent role"><Table rows={r.by_role} empty="No calls." cols={cols('agent_role', 'Role')} /></Card>
      <Card title="Most expensive executions"><Table rows={r.top_executions} empty="No execution-linked calls." onRow={(x: any) => { location.hash = `#/executions/${x.execution_id}` }} cols={cols('execution_id', 'Execution')} /></Card>
    </>}
  </Page>
}