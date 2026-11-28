/* eslint-disable @typescript-eslint/no-explicit-any */
import { useState } from 'react'
import { api } from '../api'
import { act, Badge, Card, Field, fmt, JsonView, Notice, Page, Table, Tabs, useLoad } from '../ui'

export default function Models() {
  const [tab, setTab] = useState('Models')
  return <Page title="Models & Routing" sub="Routing is quality-weighted and tier-floored — the cheapest model is never chosen by default.">
    <Tabs tabs={['Models', 'Comparison', 'Routing preview', 'Decisions']} value={tab} onChange={setTab} />
    {tab === 'Models' && <ModelList />}{tab === 'Comparison' && <Comparison />}{tab === 'Routing preview' && <Preview />}{tab === 'Decisions' && <Decisions />}
  </Page>
}

function ModelList() {
  const m = useLoad(() => api.get('/models'))
  const prov = useLoad(() => api.get('/providers'))
  const [f, setF] = useState({ provider: 'openai', model_name: '', tier: 'medium', price_in_per_1m: '', price_out_per_1m: '', quality_prior: '' })
  const num = (s: string) => s === '' ? null : Number(s)
  return <div className="stack">
    <Card title="Providers">{prov.data?.map((p: any) => <span key={p.provider} style={{ marginRight: 8 }}><Badge v={p.configured ? 'active' : 'draft'} /> {p.provider} </span>)}<div className="small muted" style={{ marginTop: 8 }}>“configured” means an API key is set in the environment or stored for your organisation (Settings → Provider credentials). Real provider calls have not been verified by the maintainers — test with your own key.</div></Card>
    <Card title="Registered models"><Table rows={m.data} cols={[{ h: 'Model', r: (r) => `${r.provider}/${r.model_name}` }, { h: 'Tier', r: (r) => r.tier }, { h: 'Price in/out per 1M', r: (r) => <PriceCell row={r} onSaved={() => void m.reload()} /> }, { h: 'Quality prior', r: (r) => r.quality_prior ?? '—' }, { h: 'Circuit', r: (r) => <Badge v={r.circuit} /> }, { h: 'Enabled', r: (r) => <input type="checkbox" style={{ width: 'auto' }} checked={r.enabled} onChange={async (e) => { if (await act(() => api.patch(`/models/${r.id}`, { enabled: e.target.checked }))) void m.reload() }} /> }]} /></Card>
    <Notice kind="warn">Prices are never guessed. Enter the provider's current price yourself; leave blank and the model is reported as <b>unpriced</b> (cost shown as unknown, not $0).</Notice>
    <Card title="Add a model"><form className="grid g3" onSubmit={async (e) => { e.preventDefault(); if (await act(() => api.post('/models', { provider: f.provider, model_name: f.model_name, tier: f.tier, price_in_per_1m: num(f.price_in_per_1m), price_out_per_1m: num(f.price_out_per_1m), quality_prior: num(f.quality_prior) }), 'Model added')) void m.reload() }}>
      <Field label="Provider"><select value={f.provider} onChange={(e) => setF({ ...f, provider: e.target.value })}>{['openai', 'groq', 'anthropic', 'gemini', 'mock'].map((p) => <option key={p}>{p}</option>)}</select></Field>
      <Field label="Model name (exact provider id)"><input required value={f.model_name} onChange={(e) => setF({ ...f, model_name: e.target.value })} /></Field>
      <Field label="Tier"><select value={f.tier} onChange={(e) => setF({ ...f, tier: e.target.value })}><option>small</option><option>medium</option><option>large</option></select></Field>
      <Field label="Price in / 1M tokens (USD)"><input type="number" step="any" min={0} value={f.price_in_per_1m} onChange={(e) => setF({ ...f, price_in_per_1m: e.target.value })} /></Field>
      <Field label="Price out / 1M tokens (USD)"><input type="number" step="any" min={0} value={f.price_out_per_1m} onChange={(e) => setF({ ...f, price_out_per_1m: e.target.value })} /></Field>
      <Field label="Quality prior 0–1 (optional)" hint="Replaced by measured quality once evaluation data exists"><input type="number" step="0.01" min={0} max={1} value={f.quality_prior} onChange={(e) => setF({ ...f, quality_prior: e.target.value })} /></Field>
      <div><button className="primary">Add model</button></div></form></Card></div>
}

function Comparison() {
  const c = useLoad(() => api.get('/models/comparison'))
  return <Card title="Observed model performance"><Table rows={c.data?.map((r: any) => ({ ...r, id: r.model }))} cols={[{ h: 'Model', r: (r) => r.model }, { h: 'Calls', r: (r) => r.calls }, { h: 'Error rate', r: (r) => fmt.pct(r.error_rate) }, { h: 'p50 / p95', r: (r) => `${fmt.ms(r.latency_p50_ms)} / ${fmt.ms(r.latency_p95_ms)}` }, { h: 'Measured quality', r: (r) => r.measured_quality == null ? 'n/a' : `${fmt.score(r.measured_quality)} (n=${r.quality_samples})` }, { h: 'Actual cost', r: (r) => r.priced ? fmt.usd(r.actual_cost_usd) : 'unpriced' }]} /></Card>
}

function Preview() {
  const [f, setF] = useState({ role: 'writer', prompt: 'Summarise the quarterly report in three bullet points.', min_quality: '' })
  const [out, setOut] = useState<any>(null)
  return <div className="grid g2" style={{ alignItems: 'start' }}><Card title="Preview routing"><form className="stack" onSubmit={async (e) => { e.preventDefault(); setOut(await act(() => api.post('/routing/preview', { role: f.role, prompt: f.prompt, constraints: f.min_quality ? { min_quality: Number(f.min_quality) } : {} }))) }}>
    <Field label="Agent role"><input value={f.role} onChange={(e) => setF({ ...f, role: e.target.value })} /></Field>
    <Field label="Prompt"><textarea value={f.prompt} onChange={(e) => setF({ ...f, prompt: e.target.value })} /></Field>
    <Field label="Min quality (optional)"><input type="number" step="0.05" min={0} max={1} value={f.min_quality} onChange={(e) => setF({ ...f, min_quality: e.target.value })} /></Field><div><button className="primary">Preview</button></div></form></Card>
    <Card title="Decision">{out ? <div className="stack"><Notice>{out.reason}</Notice><Table rows={out.candidates?.map((c: any) => ({ ...c, id: c.model_id }))} cols={[{ h: 'Candidate', r: (c: any) => c.model }, { h: 'Quality', r: (c: any) => `${c.quality} (${c.quality_source})` }, { h: 'Est. cost', r: (c: any) => c.priced ? fmt.usd(c.est_cost) : 'unpriced' }, { h: 'Score', r: (c: any) => c.score }, { h: 'Excluded', r: (c: any) => c.excluded ?? '' }]} /></div> : <div className="muted">No preview yet.</div>}</Card></div>
}

function Decisions() {
  const d = useLoad(() => api.get('/routing/decisions'))
  return <Card title="Recorded routing decisions"><Table rows={d.data} cols={[{ h: 'When', r: (r) => fmt.dt(r.created_at) }, { h: 'Step', r: (r) => r.step_key }, { h: 'Chosen', r: (r) => r.chosen_model ?? r.model }, { h: 'Task', r: (r) => `${r.task_type}/${r.complexity}` }, { h: 'Reason', r: (r) => r.reason }]} />{d.data?.[0] && <details style={{ marginTop: 10 }}><summary className="small">raw first record</summary><JsonView value={d.data[0]} /></details>}</Card>
}

function PriceCell({ row, onSaved }: { row: any; onSaved: () => void }) {
  const [edit, setEdit] = useState(false)
  const [pin, setPin] = useState(String(row.price_in_per_1m ?? ''))
  const [pout, setPout] = useState(String(row.price_out_per_1m ?? ''))
  if (!edit) return <span className="row">{row.priced ? `${row.price_in_per_1m} / ${row.price_out_per_1m}` : <Badge v="unpriced" />}<button onClick={() => setEdit(true)}>{row.priced ? 'Edit' : 'Set price'}</button></span>
  const save = async () => {
    if (pin === '' || pout === '' || Number(pin) < 0 || Number(pout) < 0) return
    if (await act(() => api.patch(`/models/${row.id}`, { price_in_per_1m: Number(pin), price_out_per_1m: Number(pout) }), 'Price saved')) { setEdit(false); onSaved() }
  }
  return <span className="row"><input type="number" step="any" min={0} style={{ width: 80 }} placeholder="in" value={pin} onChange={(e) => setPin(e.target.value)} />
    <input type="number" step="any" min={0} style={{ width: 80 }} placeholder="out" value={pout} onChange={(e) => setPout(e.target.value)} />
    <button className="primary" onClick={() => void save()}>Save</button><button onClick={() => setEdit(false)}>Cancel</button></span>
}