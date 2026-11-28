/* eslint-disable @typescript-eslint/no-explicit-any */
import { useState } from 'react'
import { api } from '../api'
import { act, Badge, Card, Field, fmt, JsonView, Notice, Page, Table, Tabs, useLoad } from '../ui'

export default function Lab() {
  const [tab, setTab] = useState('Prompts')
  return <Page title="Experiments & Lab" sub="Prompt versions, A/B experiments, benchmarks, simulations, drift and chaos. Synthetic runs are always labelled.">
    <Tabs tabs={['Prompts', 'A/B experiments', 'Benchmarks', 'Simulations', 'Drift', 'Chaos']} value={tab} onChange={setTab} />
    {tab === 'Prompts' && <Prompts />}{tab === 'A/B experiments' && <Experiments />}{tab === 'Benchmarks' && <Benchmarks />}{tab === 'Simulations' && <Simulations />}{tab === 'Drift' && <Drift />}{tab === 'Chaos' && <Chaos />}
  </Page>
}

function Prompts() {
  const p = useLoad(() => api.get('/prompts'))
  const [f, setF] = useState({ name: '', template: 'Answer using only the context.\n\nContext: {context}\nQuestion: {input}' })
  const [pair, setPair] = useState<string[]>([])
  const [diff, setDiff] = useState<any>(null)
  return <div className="stack"><Card title="Prompt versions" actions={<button className="sm" disabled={pair.length !== 2} onClick={async () => setDiff(await act(() => api.get('/prompts/diff', { a: pair[0], b: pair[1] })))}>Diff selected (2)</button>}>
    <Table rows={p.data} cols={[{ h: '', r: (r: any) => <input type="checkbox" style={{ width: 'auto' }} checked={pair.includes(r.id)} onChange={(e) => setPair(e.target.checked ? [...pair, r.id].slice(-2) : pair.filter((x) => x !== r.id))} /> }, { h: 'Name', r: (r: any) => r.name }, { h: 'Version', r: (r: any) => `v${r.version}` }, { h: 'Stage', r: (r: any) => <Badge v={r.stage} /> }, { h: 'Template', r: (r: any) => <code>{String(r.template).slice(0, 70)}</code> }]} /></Card>
    {diff && <Card title="Diff"><pre>{diff.diff.join('\n') || '(identical)'}</pre></Card>}
    <Card title="New version"><form className="stack" onSubmit={async (e) => { e.preventDefault(); if (await act(() => api.post('/prompts', f), 'Prompt version saved')) void p.reload() }}>
      <Field label="Name (re-using a name creates the next version)"><input required minLength={2} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
      <Field label="Template"><textarea value={f.template} onChange={(e) => setF({ ...f, template: e.target.value })} /></Field><div><button className="primary">Save</button></div></form></Card></div>
}

function Experiments() {
  const ex = useLoad(() => api.get('/experiments'), [], 8000)
  const ds = useLoad(() => api.get('/datasets'))
  const wf = useLoad(() => api.get('/workflows'))
  const [f, setF] = useState({ name: '', dataset_id: '', a: '', b: '' })
  return <div className="stack"><Card title="Experiments"><Table rows={ex.data} cols={[{ h: 'Name', r: (r: any) => r.name }, { h: 'Status', r: (r: any) => <Badge v={r.status} /> }, { h: 'Mode', r: (r: any) => r.mode }, { h: 'Winner', r: (r: any) => r.winner ?? '—' }, { h: 'Results', r: (r: any) => <details><summary className="small">view</summary><JsonView value={r.results} /></details> }]} /></Card>
    <Notice>Variants are compared on the same dataset version. The result reports a bootstrap confidence interval; if it spans zero, no winner is declared.</Notice>
    <Card title="New workflow A/B"><form className="grid g4" onSubmit={async (e) => { e.preventDefault(); if (await act(() => api.post('/experiments', { name: f.name, kind: 'workflow', dataset_id: f.dataset_id, variants: [{ name: 'A', workflow_id: f.a }, { name: 'B', workflow_id: f.b }] }), 'Experiment started')) void ex.reload() }}>
      <Field label="Name"><input required value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
      <Field label="Dataset"><select required value={f.dataset_id} onChange={(e) => setF({ ...f, dataset_id: e.target.value })}><option value="">Select…</option>{ds.data?.map((d: any) => <option key={d.id} value={d.id}>{d.name}</option>)}</select></Field>
      <Field label="Variant A workflow"><select required value={f.a} onChange={(e) => setF({ ...f, a: e.target.value })}><option value="">Select…</option>{wf.data?.map((w: any) => <option key={w.id} value={w.id}>{w.name}</option>)}</select></Field>
      <Field label="Variant B workflow"><select required value={f.b} onChange={(e) => setF({ ...f, b: e.target.value })}><option value="">Select…</option>{wf.data?.map((w: any) => <option key={w.id} value={w.id}>{w.name}</option>)}</select></Field>
      <div><button className="primary">Run</button></div></form></Card></div>
}

function Benchmarks() {
  const b = useLoad(() => api.get('/benchmarks'), [], 8000)
  const wf = useLoad(() => api.get('/workflows'))
  const [f, setF] = useState({ name: '', workflow_id: '', total_tasks: 20, concurrency: 4 })
  return <div className="stack"><Card title="Benchmark runs"><Table rows={b.data} cols={[{ h: 'Name', r: (r: any) => r.name }, { h: 'Status', r: (r: any) => <Badge v={r.status} /> }, { h: 'Tasks', r: (r: any) => r.total_tasks }, { h: 'Result', r: (r: any) => <details><summary className="small">view</summary><JsonView value={r.results ?? r.summary} /></details> }]} /></Card>
    <Card title="New benchmark"><form className="grid g4" onSubmit={async (e) => { e.preventDefault(); if (await act(() => api.post('/benchmarks', f), 'Benchmark started')) void b.reload() }}>
      <Field label="Name"><input required value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
      <Field label="Workflow"><select required value={f.workflow_id} onChange={(e) => setF({ ...f, workflow_id: e.target.value })}><option value="">Select…</option>{wf.data?.map((w: any) => <option key={w.id} value={w.id}>{w.name}</option>)}</select></Field>
      <Field label="Tasks (1–1000)"><input type="number" min={1} max={1000} value={f.total_tasks} onChange={(e) => setF({ ...f, total_tasks: Number(e.target.value) })} /></Field>
      <Field label="Concurrency (1–64)"><input type="number" min={1} max={64} value={f.concurrency} onChange={(e) => setF({ ...f, concurrency: Number(e.target.value) })} /></Field><div><button className="primary">Run</button></div></form></Card></div>
}

function Simulations() {
  const s = useLoad(() => api.get('/simulations'), [], 8000)
  const wf = useLoad(() => api.get('/workflows'))
  const [f, setF] = useState({ name: '', workflow_id: '', tasks_per_scenario: 5 })
  return <div className="stack"><Notice kind="warn">Simulations use generated, synthetic inputs and are labelled as such. They are not production traffic.</Notice>
    <Card title="Simulation runs"><Table rows={s.data} cols={[{ h: 'Name', r: (r: any) => r.name }, { h: 'Status', r: (r: any) => <Badge v={r.status} /> }, { h: 'Result', r: (r: any) => <details><summary className="small">view</summary><JsonView value={r.results ?? r.summary} /></details> }]} /></Card>
    <Card title="New simulation"><form className="grid g4" onSubmit={async (e) => { e.preventDefault(); if (await act(() => api.post('/simulations', f), 'Simulation started')) void s.reload() }}>
      <Field label="Name"><input required value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
      <Field label="Workflow"><select required value={f.workflow_id} onChange={(e) => setF({ ...f, workflow_id: e.target.value })}><option value="">Select…</option>{wf.data?.map((w: any) => <option key={w.id} value={w.id}>{w.name}</option>)}</select></Field>
      <Field label="Tasks per scenario"><input type="number" min={1} max={200} value={f.tasks_per_scenario} onChange={(e) => setF({ ...f, tasks_per_scenario: Number(e.target.value) })} /></Field><div style={{ alignSelf: 'end' }}><button className="primary">Run</button></div></form></Card></div>
}

function Drift() {
  const d = useLoad(() => api.get('/drift/reports'))
  const [days, setDays] = useState(7)
  return <div className="stack"><Card title="Drift reports" actions={<div className="row"><input style={{ width: 80 }} type="number" min={1} value={days} onChange={(e) => setDays(Number(e.target.value))} /><button className="primary sm" onClick={async () => { if (await act(() => api.post(`/drift/analyze?window_days=${days}`), 'Analysis complete')) void d.reload() }}>Analyze last {days}d vs previous</button></div>}>
    <Table rows={d.data} empty="No reports. Drift needs data in both windows (PSI / KS / Welch tests)." cols={[{ h: 'When', r: (r: any) => fmt.dt(r.created_at) }, { h: 'Severity', r: (r: any) => <Badge v={r.severity} /> }, { h: 'Findings', r: (r: any) => <details><summary className="small">{r.findings?.length ?? 0} finding(s)</summary><JsonView value={r.findings} /></details> }]} /></Card></div>
}

function Chaos() {
  const sc = useLoad(() => api.get('/chaos/scenarios'))
  const runs = useLoad(() => api.get('/chaos/runs'))
  const [scenario, setScenario] = useState('')
  return <div className="stack">{sc.data && !sc.data.allowed_in_this_environment && <Notice kind="bad">Chaos experiments are disabled in this environment ({sc.data.environment}).</Notice>}
    <Card title="Run a chaos scenario"><div className="row"><select style={{ width: 240 }} value={scenario} onChange={(e) => setScenario(e.target.value)}><option value="">Scenario…</option>{sc.data?.scenarios.map((s: string) => <option key={s}>{s}</option>)}</select>
      <button className="primary" disabled={!scenario || !sc.data?.allowed_in_this_environment} onClick={async () => { if (await act(() => api.post('/chaos/runs', { scenario }), 'Chaos run finished')) void runs.reload() }}>Run</button></div></Card>
    <Card title="Chaos runs"><Table rows={runs.data} cols={[{ h: 'Scenario', r: (r: any) => r.scenario }, { h: 'Status', r: (r: any) => <Badge v={r.status} /> }, { h: 'Outcome', r: (r: any) => <details><summary className="small">view</summary><JsonView value={r.result ?? r.outcome ?? r} /></details> }]} /></Card></div>
}
