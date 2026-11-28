/* eslint-disable @typescript-eslint/no-explicit-any */
import { useState } from 'react'
import { api } from '../api'
import { act, Badge, Card, Field, fmt, JsonView, Notice, Page, parseJson, Table, Tabs, toast, useLoad } from '../ui'

export default function Evaluation() {
  const [tab, setTab] = useState('Runs')
  return <Page title="Evaluation" sub="Versioned datasets, evaluation runs, regression compare and release gates.">
    <Tabs tabs={['Runs', 'Datasets', 'Quality gates', 'Releases', 'Score a sample']} value={tab} onChange={setTab} />
    {tab === 'Runs' && <Runs />}{tab === 'Datasets' && <Datasets />}{tab === 'Quality gates' && <Gates />}{tab === 'Releases' && <Releases />}{tab === 'Score a sample' && <Score />}
  </Page>
}

function Runs() {
  const runs = useLoad(() => api.get('/evaluations/runs'), [], 6000)
  const ds = useLoad(() => api.get('/datasets'))
  const wf = useLoad(() => api.get('/workflows'))
  const [f, setF] = useState({ dataset_id: '', target_id: '', evaluator: 'lexical' })
  const [open, setOpen] = useState<string | null>(null)
  const [cmp, setCmp] = useState<{ a?: string; b?: string }>({})
  const [diff, setDiff] = useState<any>(null)
  return <div className="stack">
    <Card title="Start a run"><form className="grid g4" onSubmit={async (e) => { e.preventDefault(); if (await act(() => api.post('/evaluations/runs', { ...f, target_type: 'workflow' }), 'Run started')) void runs.reload() }}>
      <Field label="Dataset"><select required value={f.dataset_id} onChange={(e) => setF({ ...f, dataset_id: e.target.value })}><option value="">Select…</option>{ds.data?.map((d: any) => <option key={d.id} value={d.id}>{d.name}</option>)}</select></Field>
      <Field label="Workflow"><select required value={f.target_id} onChange={(e) => setF({ ...f, target_id: e.target.value })}><option value="">Select…</option>{wf.data?.map((w: any) => <option key={w.id} value={w.id}>{w.name}</option>)}</select></Field>
      <Field label="Evaluator" hint="judge = LLM-as-judge (uses a model; reports confidence & limitations)"><select value={f.evaluator} onChange={(e) => setF({ ...f, evaluator: e.target.value })}><option value="lexical">lexical proxy</option><option value="judge">LLM judge</option><option value="both">both</option></select></Field>
      <div style={{ alignSelf: 'end' }}><button className="primary">Run evaluation</button></div></form></Card>
    <Card title="Runs" actions={<div className="row small"><select style={{ width: 'auto' }} value={cmp.a ?? ''} onChange={(e) => setCmp({ ...cmp, a: e.target.value })}><option value="">baseline…</option>{runs.data?.map((r: any) => <option key={r.id} value={r.id}>{r.id.slice(0, 8)}</option>)}</select>
      <select style={{ width: 'auto' }} value={cmp.b ?? ''} onChange={(e) => setCmp({ ...cmp, b: e.target.value })}><option value="">new…</option>{runs.data?.map((r: any) => <option key={r.id} value={r.id}>{r.id.slice(0, 8)}</option>)}</select>
      <button className="sm" disabled={!cmp.a || !cmp.b} onClick={async () => setDiff(await act(() => api.get(`/evaluations/runs/${cmp.a}/compare/${cmp.b}`)))}>Compare</button></div>}>
      <Table rows={runs.data} onRow={(r) => setOpen(r.id)} cols={[{ h: 'Run', r: (r) => r.id.slice(0, 8) }, { h: 'Status', r: (r) => <Badge v={r.status} /> }, { h: 'Evaluator', r: (r) => r.evaluator }, { h: 'Overall', r: (r) => fmt.score(r.summary?.overall) }, { h: 'Pass rate', r: (r) => fmt.pct(r.summary?.pass_rate) }, { h: 'Gate', r: (r) => r.gate?.passed === undefined ? '—' : <Badge v={r.gate.passed ? 'passed' : 'failed'} /> }, { h: 'Started', r: (r) => fmt.dt(r.created_at) }]} /></Card>
    {diff && <Card title="Comparison"><JsonView value={diff} /></Card>}
    {open && <RunDetail id={open} />}
  </div>
}

function RunDetail({ id }: { id: string }) {
  const r = useLoad(() => api.get(`/evaluations/runs/${id}`), [id])
  const [score, setScore] = useState<Record<string, string>>({})
  if (!r.data) return null
  return <Card title={`Run ${id.slice(0, 8)} — cases`}>{r.data.gate && <div style={{ marginBottom: 10 }}><Notice kind={r.data.gate.passed ? 'ok' : 'warn'}>Gate: {r.data.gate.passed ? 'passed' : 'failed'} {r.data.gate.reasons?.length ? '— ' + r.data.gate.reasons.join('; ') : ''}</Notice></div>}
    <Table rows={r.data.cases} cols={[{ h: 'Input', r: (c) => (c.input_text ?? '').slice(0, 60) }, { h: 'Overall', r: (c) => fmt.score(c.scores?.overall) }, { h: 'Passed', r: (c) => <Badge v={c.passed ? 'passed' : 'failed'} /> }, { h: 'Judge', r: (c) => c.judge?.score != null ? `${c.judge.score} (conf ${c.judge.confidence ?? 'n/a'})` : '—' }, { h: 'Latency', r: (c) => fmt.ms(c.latency_ms) },
      { h: 'Human score (stored separately)', r: (c) => <div className="row"><input style={{ width: 70 }} type="number" min={0} max={1} step="0.1" placeholder={c.human_score ?? '0–1'} value={score[c.id] ?? ''} onChange={(e) => setScore({ ...score, [c.id]: e.target.value })} /><button className="sm" disabled={score[c.id] === undefined || score[c.id] === ''} onClick={async () => { if (await act(() => api.post(`/evaluations/runs/${id}/cases/${c.id}/review`, { score: Number(score[c.id]), comment: '' }), 'Review saved')) void r.reload() }}>Save</button></div> }]} /></Card>
}

function Datasets() {
  const list = useLoad(() => api.get('/datasets'))
  const [f, setF] = useState({ name: '', cases: '[\n  {"input_text": "Compare Northwind Analytics and Contoso Insights pricing.", "reference_answer": "Northwind is cheaper."}\n]' })
  const [view, setView] = useState<any>(null)
  return <div className="stack"><Card title="Datasets"><Table rows={list.data} onRow={async (r) => setView(await act(() => api.get(`/datasets/${r.id}`)))} cols={[{ h: 'Name', r: (r) => r.name }, { h: 'Version', r: (r) => `v${r.version ?? r.current_version}` }, { h: 'Cases', r: (r) => r.case_count ?? r.cases?.length }, { h: 'Regression', r: (r) => r.is_regression ? 'yes' : 'no' }]} /></Card>
    {view && <Card title={`${view.name} v${view.version}`} actions={<a href={`/api/v1/datasets/${view.id}/export`} onClick={(e) => { e.preventDefault(); toast.info('Use the API export endpoint with your token; open /docs → GET /datasets/{id}/export') }}>export</a>}><JsonView value={view.cases} /></Card>}
    <Card title="Create dataset"><form className="stack" onSubmit={async (e) => { e.preventDefault(); let cases; try { cases = parseJson(f.cases, []) } catch { return toast.err('Cases must be a JSON array') }
      if (await act(() => api.post('/datasets', { name: f.name, cases, is_regression: true }), 'Dataset created')) void list.reload() }}>
      <Field label="Name"><input required minLength={2} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
      <Field label="Cases (JSON array: input_text, reference_answer?, contexts?, expected_tools?, criteria?, tags?)"><textarea className="mono" style={{ minHeight: 160 }} value={f.cases} onChange={(e) => setF({ ...f, cases: e.target.value })} /></Field>
      <div><button className="primary">Create</button></div></form></Card></div>
}

function Gates() {
  const g = useLoad(() => api.get('/quality-gates'))
  const [f, setF] = useState({ name: '', target_type: '*', min_overall: 0.6, max_regression: 0.05, min_cases: 3 })
  return <div className="stack"><Notice>A gate applies to promotions of matching agents/prompts. A promotion with no passing evaluation run for that version is blocked.</Notice>
    <Card title="Gates"><Table rows={g.data} cols={[{ h: 'Name', r: (r) => r.name }, { h: 'Target', r: (r) => r.target_type }, { h: 'Min overall', r: (r) => r.min_overall }, { h: 'Max regression', r: (r) => r.max_regression }, { h: 'Min cases', r: (r) => r.min_cases }]} /></Card>
    <Card title="New gate"><form className="grid g4" onSubmit={async (e) => { e.preventDefault(); if (await act(() => api.post('/quality-gates', f), 'Gate created')) void g.reload() }}>
      <Field label="Name"><input required value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
      <Field label="Target"><select value={f.target_type} onChange={(e) => setF({ ...f, target_type: e.target.value })}><option value="*">any</option><option>agent</option><option>prompt</option></select></Field>
      <Field label="Min overall"><input type="number" step="0.05" min={0} max={1} value={f.min_overall} onChange={(e) => setF({ ...f, min_overall: Number(e.target.value) })} /></Field>
      <Field label="Min cases"><input type="number" min={1} value={f.min_cases} onChange={(e) => setF({ ...f, min_cases: Number(e.target.value) })} /></Field>
      <div><button className="primary">Create</button></div></form></Card></div>
}

function Releases() {
  const r = useLoad(() => api.get('/releases'))
  return <Card title="Release history"><Table rows={r.data} cols={[{ h: 'Target', r: (x) => `${x.target_type} ${x.target_id.slice(0, 8)}` }, { h: 'Version', r: (x) => `v${x.version}` }, { h: 'Stage', r: (x) => <Badge v={x.stage} /> }, { h: 'Canary %', r: (x) => x.canary_percent }, { h: 'Gate', r: (x) => x.gate_result?.passed === undefined ? '—' : <Badge v={x.gate_result.passed ? 'passed' : 'failed'} /> }, { h: 'When', r: (x) => fmt.dt(x.created_at) }]} /></Card>
}

function Score() {
  const [f, setF] = useState({ question: '', answer: '', contexts: '', reference: '' })
  const [out, setOut] = useState<any>(null)
  return <div className="grid g2" style={{ alignItems: 'start' }}><Card title="Score an answer"><form className="stack" onSubmit={async (e) => { e.preventDefault(); setOut(await act(() => api.post('/evaluations/score', { question: f.question, answer: f.answer, contexts: f.contexts.split('\n---\n').filter(Boolean), reference: f.reference || null }))) }}>
    <Field label="Question"><input required value={f.question} onChange={(e) => setF({ ...f, question: e.target.value })} /></Field>
    <Field label="Answer"><textarea required value={f.answer} onChange={(e) => setF({ ...f, answer: e.target.value })} /></Field>
    <Field label="Context passages (separate with a line containing ---)"><textarea value={f.contexts} onChange={(e) => setF({ ...f, contexts: e.target.value })} /></Field>
    <Field label="Reference answer (optional)"><input value={f.reference} onChange={(e) => setF({ ...f, reference: e.target.value })} /></Field><div><button className="primary">Score</button></div></form></Card>
    <Card title="Result">{out ? <div className="stack"><div className="small muted">{out.method}</div><Table rows={Object.entries(out.metrics).map(([k, v]) => ({ id: k, k, v }))} cols={[{ h: 'Metric', r: (r: any) => r.k }, { h: 'Score', r: (r: any) => fmt.score(r.v) }]} /><b>Overall {fmt.score(out.overall)}</b></div> : <div className="muted">Metrics without inputs show n/a rather than 1.0.</div>}</Card></div>
}
