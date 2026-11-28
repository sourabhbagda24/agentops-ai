import { useState } from 'react'
import { api } from '../api'
import { act, Badge, Card, Field, fmt, JsonView, Page, Table, Tabs, toast, useLoad } from '../ui'

const ROLES = ['planner', 'researcher', 'analyst', 'data_analyst', 'writer', 'reviewer', 'coder', 'custom']
const TOOLS = ['document_search', 'calculator', 'csv_analyze', 'python_sandbox', 'web_fetch', 'sql_query', 'send_email']

export default function Agents() {
  const list = useLoad(() => api.get('/agents'))
  const [sel, setSel] = useState<string | null>(null)
  const [creating, setCreating] = useState(false)
  return <Page title="Agents" sub="Roles, prompts, tools and versions. Production changes go through quality gates." actions={<button className="primary" onClick={() => { setCreating(true); setSel(null) }}>New agent</button>}>
    <div className="grid g2" style={{ alignItems: 'start' }}>
      <Card title="Registry"><Table rows={list.data} onRow={(r) => { setSel(r.id); setCreating(false) }} cols={[
        { h: 'Name', r: (r) => r.name }, { h: 'Role', r: (r) => r.role }, { h: 'Version', r: (r) => `v${r.version}${r.production_version ? ` (prod v${r.production_version})` : ''}` }, { h: 'Status', r: (r) => <Badge v={r.status} /> }]} /></Card>
      {creating ? <Create onDone={() => { setCreating(false); void list.reload() }} /> : sel ? <Detail key={sel} id={sel} onChange={() => void list.reload()} /> : <Card><div className="muted">Select an agent to view or edit it.</div></Card>}
    </div>
  </Page>
}

function Create({ onDone }: { onDone: () => void }) {
  const [f, setF] = useState({ name: '', role: 'writer', description: '', system_prompt: '', tools: [] as string[] })
  return <Card title="New agent"><form className="stack" onSubmit={async (e) => { e.preventDefault(); if (await act(() => api.post('/agents', { ...f, tools_json: f.tools, tools: f.tools }), 'Agent created')) onDone() }}>
    <Field label="Name"><input required minLength={2} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
    <Field label="Role"><select value={f.role} onChange={(e) => setF({ ...f, role: e.target.value })}>{ROLES.map((r) => <option key={r}>{r}</option>)}</select></Field>
    <Field label="Description"><input value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} /></Field>
    <Field label="System prompt"><textarea value={f.system_prompt} onChange={(e) => setF({ ...f, system_prompt: e.target.value })} /></Field>
    <Field label="Tools (deny-by-default; the tool policy still applies)"><div className="row">{TOOLS.map((t) => <label key={t} className="row small"><input type="checkbox" style={{ width: 'auto' }} checked={f.tools.includes(t)} onChange={(e) => setF({ ...f, tools: e.target.checked ? [...f.tools, t] : f.tools.filter((x) => x !== t) })} />{t}</label>)}</div></Field>
    <button className="primary">Create</button></form></Card>
}

function Detail({ id, onChange }: { id: string; onChange: () => void }) {
  const a = useLoad(() => api.get(`/agents/${id}`), [id])
  const v = useLoad(() => api.get(`/agents/${id}/versions`), [id])
  const [tab, setTab] = useState('Edit')
  const [prompt, setPrompt] = useState<string | null>(null)
  const [mem, setMem] = useState<string | null>(null)
  const memory = useLoad(() => api.get(`/agents/${id}/memory`), [id])
  if (!a.data) return <Card><div className="muted">Loading…</div></Card>
  const d = a.data
  return <Card title={d.name} actions={<Badge v={d.status} />}>
    <Tabs tabs={['Edit', 'Versions', 'Memory']} value={tab} onChange={setTab} />
    {tab === 'Edit' && <div className="stack">
      <Field label="System prompt (saving creates a new version)"><textarea style={{ minHeight: 160 }} value={prompt ?? d.system_prompt} onChange={(e) => setPrompt(e.target.value)} /></Field>
      <div className="row"><button className="primary" disabled={prompt === null} onClick={async () => { if (await act(() => api.patch(`/agents/${id}`, { system_prompt: prompt }), 'New version saved')) { setPrompt(null); await a.reload(); await v.reload(); onChange() } }}>Save as new version</button></div>
    </div>}
    {tab === 'Versions' && <div className="stack">
      <Table rows={v.data} cols={[{ h: 'Version', r: (r) => `v${r.version}` }, { h: 'Stage', r: (r) => <Badge v={r.stage} /> }, { h: 'Canary %', r: (r) => r.canary_percent ?? 0 }, { h: 'Note', r: (r) => r.change_note || '—' }, { h: 'Created', r: (r) => fmt.dt(r.created_at) },
        { h: '', r: (r) => <div className="row">
          <button className="sm" onClick={async () => { const x = await act(() => api.post('/releases/promote', { target_type: 'agent', target_id: id, version: r.version, stage: 'canary', canary_percent: 10 }), 'Canary 10% started'); if (x) { await v.reload(); onChange() } }}>Canary 10%</button>
          <button className="sm" onClick={async () => { const x = await act(() => api.post('/releases/promote', { target_type: 'agent', target_id: id, version: r.version, stage: 'production' }), 'Promoted to production'); if (x) { await v.reload(); onChange() } }}>Promote</button></div> }]} />
      <div className="small muted">A promotion is blocked (HTTP 409) when a quality gate applies and the version has no passing evaluation run.</div></div>}
    {tab === 'Memory' && <div className="stack"><Field label="Agent memory (JSON)"><textarea className="mono" style={{ minHeight: 140 }} value={mem ?? JSON.stringify(memory.data ?? {}, null, 2)} onChange={(e) => setMem(e.target.value)} /></Field>
      <div className="row"><button onClick={async () => { try { await act(() => api.put(`/agents/${id}/memory`, JSON.parse(mem ?? '{}')), 'Memory saved') } catch { toast.err('Invalid JSON') } }} disabled={mem === null}>Save memory</button></div><JsonView value={memory.data} /></div>}
  </Card>
}
