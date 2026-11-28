/* eslint-disable @typescript-eslint/no-explicit-any */
import { addEdge, Background, Controls, Handle, MarkerType, Position, ReactFlow, useEdgesState, useNodesState, type Connection, type Edge, type Node, type NodeProps } from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import { useEffect, useMemo, useState } from 'react'
import { api } from '../api'
import { act, Badge, Card, Field, Notice, Page, Table, toast, useLoad } from '../ui'

const ROLES = ['planner', 'researcher', 'analyst', 'data_analyst', 'writer', 'reviewer', 'coder', 'custom']
const TOOLS = ['document_search', 'calculator', 'csv_analyze', 'python_sandbox', 'web_fetch', 'sql_query', 'send_email']

type StepData = { key: string; agent_role: string; instructions: string; condition: string; requires_approval: boolean; tools: string[]; max_retries: number; model_override: string; [k: string]: unknown }
const blank = (key: string, role = 'writer'): StepData => ({ key, agent_role: role, instructions: '', condition: '', requires_approval: false, tools: [], max_retries: 2, model_override: '' })

function StepNode({ data, selected }: NodeProps<Node<StepData>>) {
  return <div className="card" style={{ padding: '8px 12px', minWidth: 150, borderColor: selected ? 'var(--accent)' : undefined, borderWidth: selected ? 2 : 1 }}>
    <Handle type="target" position={Position.Left} />
    <div style={{ fontWeight: 600 }}>{data.key}</div>
    <div className="small muted">{data.agent_role}{data.requires_approval ? ' · approval' : ''}{data.condition ? ' · conditional' : ''}</div>
    <Handle type="source" position={Position.Right} />
  </div>
}
const nodeTypes = { step: StepNode }

/** Longest-path layering so dependencies flow left to right. */
function layout(steps: { key: string; depends_on: string[] }[]): Record<string, { x: number; y: number }> {
  const depth: Record<string, number> = {}
  const visit = (k: string, seen: Set<string>): number => {
    if (depth[k] !== undefined) return depth[k]
    if (seen.has(k)) return 0
    seen.add(k)
    const s = steps.find((x) => x.key === k)
    depth[k] = s && s.depends_on.length ? 1 + Math.max(...s.depends_on.map((d) => visit(d, seen))) : 0
    return depth[k]
  }
  steps.forEach((s) => visit(s.key, new Set()))
  const perCol: Record<number, number> = {}
  const pos: Record<string, { x: number; y: number }> = {}
  steps.forEach((s) => { const d = depth[s.key]; perCol[d] = (perCol[d] ?? -1) + 1; pos[s.key] = { x: d * 230, y: perCol[d] * 110 } })
  return pos
}

export default function Workflows({ openId }: { openId?: string }) {
  const list = useLoad(() => api.get('/workflows'))
  const templates = useLoad(() => api.get('/workflow-templates'))
  const [editing, setEditing] = useState<any | 'new' | null>(openId ? null : null)
  useEffect(() => { if (openId && list.data) { const w = list.data.find((x: any) => x.id === openId); if (w) setEditing(w) } }, [openId, list.data])
  return <Page title="Workflows" sub="Define agent steps as a graph. Edges mean “depends on”; independent branches run in parallel."
    actions={<button className="primary" onClick={() => setEditing('new')}>New workflow</button>}>
    {editing ? <Builder key={editing === 'new' ? 'new' : editing.id} wf={editing === 'new' ? null : editing} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); void list.reload() }} /> : <div className="stack">
      <Card title="Your workflows"><Table rows={list.data} onRow={setEditing} cols={[{ h: 'Name', r: (r) => r.name }, { h: 'Steps', r: (r) => r.steps.length }, { h: 'Version', r: (r) => `v${r.version}` }, { h: 'Status', r: (r) => <Badge v={r.status} /> }, { h: 'Budget', r: (r) => r.budget_usd ?? '—' }, { h: '', r: (r) => <RunButton id={r.id} /> }]} /></Card>
      <Card title="Templates"><Table rows={templates.data?.map((t: any) => ({ ...t, id: t.slug }))} cols={[{ h: 'Template', r: (r) => r.name }, { h: 'Description', r: (r) => r.description }, { h: 'Steps', r: (r) => r.steps.length },
        { h: '', r: (r) => <button className="sm" onClick={async () => { if (await act(() => api.post(`/workflow-templates/${r.slug}/instantiate`), 'Workflow created from template')) void list.reload() }}>Use</button> }]} /></Card>
    </div>}
  </Page>
}

export function RunButton({ id }: { id: string }) {
  return <button className="sm" onClick={async (e) => {
    e.stopPropagation()
    const input = window.prompt('Task input for this run (min 5 characters):')
    if (!input) return
    const ex = await act(() => api.post(`/workflows/${id}/execute`, { input_text: input }), 'Execution started')
    if (ex) location.hash = `#/executions/${ex.id}`
  }}>Run</button>
}

function Builder({ wf, onClose, onSaved }: { wf: any | null; onClose: () => void; onSaved: () => void }) {
  const initial = useMemo(() => {
    const steps: StepData[] = wf ? wf.steps.map((s: any) => ({ key: s.step_key, agent_role: s.agent_role, instructions: s.instructions, condition: s.condition || '', requires_approval: s.requires_approval, tools: (s.tools || []).map((t: any) => typeof t === 'string' ? t : t.name), max_retries: s.max_retries, model_override: s.model_override || '' })) : [blank('plan', 'planner'), blank('write', 'writer')]
    const deps: Record<string, string[]> = wf ? Object.fromEntries(wf.steps.map((s: any) => [s.step_key, s.depends_on ?? []])) : { write: ['plan'] }
    const pos = layout(steps.map((s) => ({ key: s.key, depends_on: deps[s.key] || [] })))
    const nodes: Node<StepData>[] = steps.map((s) => ({ id: s.key, type: 'step', position: pos[s.key], data: s }))
    const edges: Edge[] = steps.flatMap((s) => (deps[s.key] || []).map((d) => ({ id: `${d}->${s.key}`, source: d, target: s.key, markerEnd: { type: MarkerType.ArrowClosed } })))
    return { nodes, edges }
  }, [wf])
  const [nodes, setNodes, onNodesChange] = useNodesState<Node<StepData>>(initial.nodes)
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>(initial.edges)
  const [selected, setSelected] = useState<string | null>(null)
  const [meta, setMeta] = useState({ name: wf?.name ?? '', description: wf?.description ?? '', max_revisions: wf?.max_revisions ?? 2, budget_usd: wf?.budget_usd ?? '', sla_seconds: wf?.sla_seconds ?? '', notify_email: wf?.notify_email ?? '' })
  const [error, setError] = useState('')
  const node = nodes.find((n) => n.id === selected)
  const patch = (p: Partial<StepData>) => setNodes((ns) => ns.map((n) => n.id === selected ? { ...n, data: { ...n.data, ...p } } : n))
  const onConnect = (c: Connection) => setEdges((es) => addEdge({ ...c, markerEnd: { type: MarkerType.ArrowClosed } }, es))

  function addStep() {
    let i = nodes.length + 1; while (nodes.some((n) => n.id === `step${i}`)) i++
    const key = `step${i}`
    setNodes((ns) => [...ns, { id: key, type: 'step', position: { x: 40 + ns.length * 30, y: 40 + ns.length * 30 }, data: blank(key) }]); setSelected(key)
  }
  function removeStep() {
    if (!selected) return
    setNodes((ns) => ns.filter((n) => n.id !== selected)); setEdges((es) => es.filter((e) => e.source !== selected && e.target !== selected)); setSelected(null)
  }
  function rename(newKey: string) {
    if (!selected || !/^[A-Za-z0-9_-]{1,60}$/.test(newKey) || nodes.some((n) => n.id === newKey)) return
    setNodes((ns) => ns.map((n) => n.id === selected ? { ...n, id: newKey, data: { ...n.data, key: newKey } } : n))
    setEdges((es) => es.map((e) => ({ ...e, id: `${e.source === selected ? newKey : e.source}->${e.target === selected ? newKey : e.target}`, source: e.source === selected ? newKey : e.source, target: e.target === selected ? newKey : e.target })))
    setSelected(newKey)
  }
  async function save() {
    setError('')
    if (meta.name.trim().length < 2) return setError('Give the workflow a name.')
    const steps = nodes.map((n) => ({
      key: n.id, agent_role: n.data.agent_role, instructions: n.data.instructions, depends_on: edges.filter((e) => e.target === n.id).map((e) => e.source),
      condition: n.data.condition || null, requires_approval: n.data.requires_approval, tools: n.data.tools, max_retries: n.data.max_retries, model_override: n.data.model_override || null,
    }))
    const body = { name: meta.name, description: meta.description, max_revisions: Number(meta.max_revisions), budget_usd: meta.budget_usd === '' ? null : Number(meta.budget_usd), sla_seconds: meta.sla_seconds === '' ? null : Number(meta.sla_seconds), notify_email: meta.notify_email.trim() === '' ? null : meta.notify_email.trim(), steps }
    try { await (wf ? api.put(`/workflows/${wf.id}`, body) : api.post('/workflows', body)); toast.ok('Workflow saved'); onSaved() } catch (e) { setError(e instanceof Error ? e.message : 'Save failed') }
  }
  return <div className="stack">
    <Card title={wf ? `Edit: ${wf.name}` : 'New workflow'} actions={<><button onClick={onClose}>Close</button><button className="primary" onClick={save}>Save</button></>}>
      <div className="grid g4">
        <Field label="Name"><input value={meta.name} onChange={(e) => setMeta({ ...meta, name: e.target.value })} /></Field>
        <Field label="Max reviewer revisions (0–3)"><input type="number" min={0} max={3} value={meta.max_revisions} onChange={(e) => setMeta({ ...meta, max_revisions: e.target.value as any })} /></Field>
        <Field label="Budget USD (optional)"><input type="number" min={0} step="0.01" value={meta.budget_usd} onChange={(e) => setMeta({ ...meta, budget_usd: e.target.value })} /></Field>
        <Field label="SLA seconds (optional)"><input type="number" min={1} value={meta.sla_seconds} onChange={(e) => setMeta({ ...meta, sla_seconds: e.target.value })} /></Field>
        <Field label="Notify email (optional)" hint="Result is mailed here when a run finishes. Needs SMTP_* in .env."><input type="email" value={meta.notify_email} onChange={(e) => setMeta({ ...meta, notify_email: e.target.value })} /></Field>
      </div>
      {error && <div style={{ marginTop: 10 }}><Notice kind="bad">{error}</Notice></div>}
    </Card>
    <div className="grid g2" style={{ gridTemplateColumns: 'minmax(0,2fr) minmax(0,1fr)', alignItems: 'start' }}>
      <div className="stack"><div className="row"><button onClick={addStep}>Add step</button><span className="small muted">Drag from a step's right handle to another step's left handle to make the second depend on the first. Select an edge and press Backspace to remove it.</span></div>
        <div className="flow"><ReactFlow nodes={nodes} edges={edges} nodeTypes={nodeTypes} onNodesChange={onNodesChange} onEdgesChange={onEdgesChange} onConnect={onConnect} onNodeClick={(_, n) => setSelected(n.id)} onPaneClick={() => setSelected(null)} fitView proOptions={{ hideAttribution: true }}><Background /><Controls /></ReactFlow></div></div>
      <Card title={node ? `Step: ${node.id}` : 'Step details'} actions={node && <button className="sm danger" onClick={removeStep}>Delete</button>}>
        {!node ? <div className="muted">Select a step.</div> : <div className="stack">
          <Field label="Key"><input defaultValue={node.id} key={node.id} onBlur={(e) => rename(e.target.value)} /></Field>
          <Field label="Agent role"><select value={node.data.agent_role} onChange={(e) => patch({ agent_role: e.target.value })}>{ROLES.map((r) => <option key={r}>{r}</option>)}</select></Field>
          <Field label="Instructions"><textarea value={node.data.instructions} onChange={(e) => patch({ instructions: e.target.value })} /></Field>
          <Field label="Condition (optional)" hint="e.g. steps.review.verdict == 'REVISE' — step is skipped when false"><input value={node.data.condition} onChange={(e) => patch({ condition: e.target.value })} /></Field>
          <label className="row"><input type="checkbox" style={{ width: 'auto' }} checked={node.data.requires_approval} onChange={(e) => patch({ requires_approval: e.target.checked })} /> Require human approval before this step</label>
          <Field label="Tools"><div className="row">{TOOLS.map((t) => <label key={t} className="row small"><input type="checkbox" style={{ width: 'auto' }} checked={node.data.tools.includes(t)} onChange={(e) => patch({ tools: e.target.checked ? [...node.data.tools, t] : node.data.tools.filter((x) => x !== t) })} />{t}</label>)}</div></Field>
          <div className="grid g2"><Field label="Max retries (0–5)"><input type="number" min={0} max={5} value={node.data.max_retries} onChange={(e) => patch({ max_retries: Number(e.target.value) })} /></Field>
            <Field label="Model override"><input placeholder="provider/model (optional)" value={node.data.model_override} onChange={(e) => patch({ model_override: e.target.value })} /></Field></div>
        </div>}
      </Card>
    </div>
  </div>
}