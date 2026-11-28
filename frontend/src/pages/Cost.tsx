/* eslint-disable @typescript-eslint/no-explicit-any */
import { useState } from 'react'
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { api } from '../api'
import { act, Badge, Card, Field, fmt, Notice, Page, Stat, Table, useLoad } from '../ui'

export default function Cost() {
  const s = useLoad(() => api.get('/cost/summary'))
  const fc = useLoad(() => api.get('/cost/forecast'))
  const an = useLoad(() => api.get('/cost/anomalies'))
  const cache = useLoad(() => api.get('/cost/cache'))
  const budgets = useLoad(() => api.get('/budgets'))
  const [f, setF] = useState({ name: '', scope: 'org', period: 'month', limit_usd: 10, action: 'block' })
  const d = s.data
  const byModel = d ? Object.entries(d.tokens.by_model ?? {}).map(([model, v]: any) => ({ model, tokens: typeof v === 'number' ? v : v.total ?? v.tokens ?? 0 })) : []
  return <Page title="Cost & Budgets" sub="Actual cost is only computed for models with a registered price; unpriced calls are counted separately, never guessed.">
    {d && <div className="grid g4"><Stat label={`Actual cost (${d.window_days}d)`} value={fmt.usd(d.cost.actual_usd)} /><Stat label="Estimated" value={fmt.usd(d.cost.estimated_usd)} /><Stat label="Unpriced calls" value={d.cost.unpriced_calls} note="no price registered" /><Stat label="Cost / successful task" value={d.cost.per_successful_task == null ? 'n/a' : fmt.usd(d.cost.per_successful_task)} /></div>}
    <div className="grid g2" style={{ marginTop: 14, alignItems: 'start' }}>
      <Card title="Tokens by model">{byModel.length ? <ResponsiveContainer width="100%" height={220}><BarChart data={byModel}><CartesianGrid strokeDasharray="3 3" opacity={0.3} /><XAxis dataKey="model" fontSize={11} /><YAxis fontSize={11} /><Tooltip /><Bar dataKey="tokens" fill="var(--accent)" /></BarChart></ResponsiveContainer> : <div className="muted">No usage yet.</div>}</Card>
      <Card title="Forecast &amp; anomalies">{fc.data && (fc.data.available ? <pre>{JSON.stringify(fc.data, null, 2)}</pre> : <Notice>Forecast unavailable: {fc.data.reason}</Notice>)}<div style={{ height: 10 }} />{an.data && (an.data.available ? <Table rows={an.data.anomalies} empty="No anomalies detected." cols={[{ h: 'Day', r: (r: any) => r.day }, { h: 'Cost', r: (r: any) => fmt.usd(r.cost) }, { h: 'z-score', r: (r: any) => r.z }]} /> : <Notice>Anomaly detection unavailable: {an.data.reason}</Notice>)}</Card>
    </div>
    <div className="grid g2" style={{ marginTop: 14, alignItems: 'start' }}>
      <Card title="Response cache">{cache.data && <div className="grid g2"><Stat label="Entries" value={cache.data.entries} /><Stat label="Hits" value={cache.data.hits} /><Stat label="Tokens saved" value={fmt.num(cache.data.tokens_saved)} /><Stat label="Duplicate prompts seen" value={cache.data.duplicate_prompts_observed} /></div>}<div className="small muted" style={{ marginTop: 8 }}>Semantic matches require the same numbers, so “10%” and “90%” never collide.</div></Card>
      <Card title="Budgets"><Table rows={budgets.data} empty="No budgets set." cols={[{ h: 'Name', r: (r: any) => r.name }, { h: 'Scope', r: (r: any) => `${r.scope}/${r.period}` }, { h: 'Limit', r: (r: any) => fmt.usd(r.limit_usd) }, { h: 'Used', r: (r: any) => r.used == null ? '—' : fmt.usd(r.used) }, { h: 'Action', r: (r: any) => <Badge v={r.action} /> },
        { h: '', r: (r: any) => <button className="sm danger" onClick={async () => { if (await act(() => api.del(`/budgets/${r.id}`), 'Deleted')) void budgets.reload() }}>Delete</button> }]} />
        <form className="grid g3" style={{ marginTop: 12 }} onSubmit={async (e) => { e.preventDefault(); if (await act(() => api.post('/budgets', f), 'Budget created')) void budgets.reload() }}>
          <Field label="Name"><input required minLength={2} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
          <Field label="Scope"><select value={f.scope} onChange={(e) => setF({ ...f, scope: e.target.value })}>{['org', 'user', 'workflow', 'agent', 'execution'].map((x) => <option key={x}>{x}</option>)}</select></Field>
          <Field label="Period"><select value={f.period} onChange={(e) => setF({ ...f, period: e.target.value })}>{['execution', 'day', 'month'].map((x) => <option key={x}>{x}</option>)}</select></Field>
          <Field label="Limit USD"><input type="number" min={0.0001} step="any" value={f.limit_usd} onChange={(e) => setF({ ...f, limit_usd: Number(e.target.value) })} /></Field>
          <Field label="When exceeded"><select value={f.action} onChange={(e) => setF({ ...f, action: e.target.value })}>{['block', 'pause', 'downgrade', 'alert'].map((x) => <option key={x}>{x}</option>)}</select></Field>
          <div style={{ alignSelf: 'end' }}><button className="primary">Add budget</button></div></form></Card>
    </div>
  </Page>
}
