import { useState } from 'react'
import { api } from '../api'
import { act, Badge, Card, Field, fmt, JsonView, KV, Page, Stat, Table, useLoad } from '../ui'

export default function Business() {
  const [f, setF] = useState({ manual_minutes_per_task: '30', hourly_rate: '20', review_minutes_per_task: '3', days: '30' })
  const roi = useLoad(() => api.get('/analytics/roi', f), [JSON.stringify(f)])
  const sla = useLoad(() => api.get('/analytics/sla'))
  const cap = useLoad(() => api.get('/analytics/capacity'))
  const sub = useLoad(() => api.get('/billing/subscription'))
  const usage = useLoad(() => api.get('/billing/usage'))
  const set = (k: keyof typeof f) => (e: React.ChangeEvent<HTMLInputElement>) => setF({ ...f, [k]: e.target.value })
  return <Page title="ROI, SLA & Billing" sub="ROI is an estimate from the assumptions you enter below — it is not measured savings.">
    <Card title="ROI estimate (assumption-driven)">
      <div className="grid g4">
        <Field label="Manual minutes per task"><input type="number" min={0} value={f.manual_minutes_per_task} onChange={set('manual_minutes_per_task')} /></Field>
        <Field label="Hourly rate"><input type="number" min={0} value={f.hourly_rate} onChange={set('hourly_rate')} /></Field>
        <Field label="Review minutes per task"><input type="number" min={0} value={f.review_minutes_per_task} onChange={set('review_minutes_per_task')} /></Field>
        <Field label="Window (days)"><input type="number" min={1} value={f.days} onChange={set('days')} /></Field>
      </div>
      <div style={{ height: 10 }} />{roi.data ? <JsonView value={roi.data} /> : <div className="muted">Loading…</div>}
    </Card>
    <Card title="SLA">{sla.data ? <JsonView value={sla.data} /> : <div className="muted">Loading…</div>}</Card>
    <Card title="Capacity">{cap.data ? <JsonView value={cap.data} /> : <div className="muted">Loading…</div>}</Card>
    <Card title="Subscription" actions={<select style={{ width: 'auto' }} value={sub.data?.plan || ''} onChange={async (e) => { const plan = e.target.value; const stripe = sub.data?.billing_provider === 'stripe' && plan !== 'free'; const r = await act(() => stripe ? api.post('/billing/checkout', { plan }) : api.put('/billing/subscription', { plan }), stripe ? undefined : 'Plan updated'); if (r?.checkout_url) location.href = r.checkout_url; else void sub.reload() }}>
      {['free', 'team', 'enterprise'].map((p) => <option key={p}>{p}</option>)}</select>}>
      {sub.data ? <KV data={{ Plan: <Badge v={sub.data.plan} />, Status: <Badge v={sub.data.status} />, Billing: sub.data.billing_provider }} /> : null}
    </Card>
    <Card title="Usage this period">{usage.data ? <JsonView value={usage.data} /> : null}
      {Array.isArray(usage.data?.items) && <Table rows={usage.data.items} cols={[{ h: 'Metric', r: (r) => r.metric }, { h: 'Quantity', r: (r) => fmt.num(r.quantity) }]} />}</Card>
    <div className="grid g3"><Stat label="Billing" value={sub.data?.billing_provider === 'stripe' ? 'Stripe' : 'Manual'} note="Paid plans change only after a signed Stripe webhook" /></div>
  </Page>
}
