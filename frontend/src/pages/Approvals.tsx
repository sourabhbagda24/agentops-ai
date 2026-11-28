import { useState } from 'react'
import { api } from '../api'
import { act, Badge, Card, Field, fmt, JsonView, Page, Table, Tabs, useLoad } from '../ui'

export default function Approvals() {
  const [status, setStatus] = useState('pending')
  const list = useLoad(() => api.get('/approvals', { status }), [status], 8000)
  const policies = useLoad(() => api.get('/policies/approvals'))
  const [comment, setComment] = useState('')
  const [tab, setTab] = useState('Requests')
  const decide = async (id: string, approve: boolean) => { if (await act(() => api.post(`/approvals/${id}/decide`, { approve, comment }), approve ? 'Approved — execution resumed' : 'Rejected')) { setComment(''); void list.reload() } }
  return <Page title="Approvals" sub="Human-in-the-loop gates for steps, risky tools and budget overruns.">
    <Tabs tabs={['Requests', 'Policies']} value={tab} onChange={setTab} />
    {tab === 'Requests' && <Card title="Requests" actions={<select style={{ width: 'auto' }} value={status} onChange={(e) => setStatus(e.target.value)}>{['pending', 'approved', 'rejected'].map((s) => <option key={s}>{s}</option>)}</select>}>
      <Field label="Decision comment (optional)"><input value={comment} onChange={(e) => setComment(e.target.value)} /></Field><div style={{ height: 10 }} />
      <Table rows={list.data} empty="No requests with this status." cols={[{ h: 'Kind', r: (r) => <Badge v={r.kind} /> }, { h: 'Title', r: (r) => r.title }, { h: 'Risk', r: (r) => <Badge v={r.risk_level} /> }, { h: 'Approver role', r: (r) => r.approver_role }, { h: 'Requested', r: (r) => fmt.dt(r.created_at) },
        { h: 'Context', r: (r) => <details><summary className="small">view</summary><JsonView value={r.payload} /></details> },
        { h: '', r: (r) => r.status === 'pending' ? <div className="row"><button className="sm primary" onClick={() => decide(r.id, true)}>Approve</button><button className="sm danger" onClick={() => decide(r.id, false)}>Reject</button><a href={`#/executions/${r.execution_id}`}>run</a></div> : <Badge v={r.status} /> }]} /></Card>}
    {tab === 'Policies' && <Policies list={policies} />}
  </Page>
}

function Policies({ list }: { list: ReturnType<typeof useLoad<any>> }) {
  const [f, setF] = useState({ name: '', risk_level: 'medium', approver_role: 'admin', tool: '', agent_role: '', escalate_after_minutes: '' })
  return <div className="stack"><Card title="Approval policies"><Table rows={list.data} cols={[{ h: 'Name', r: (r) => r.name }, { h: 'Match', r: (r) => JSON.stringify(r.match) }, { h: 'Risk', r: (r) => <Badge v={r.risk_level} /> }, { h: 'Approver', r: (r) => r.approver_role }, { h: 'Escalate', r: (r) => r.escalate_after_minutes ? `${r.escalate_after_minutes}m → ${r.escalate_to_role}` : '—' },
    { h: '', r: (r) => <button className="sm danger" onClick={async () => { if (await act(() => api.del(`/policies/approvals/${r.id}`), 'Deleted')) void list.reload() }}>Delete</button> }]} /></Card>
    <Card title="New policy"><form className="grid g3" onSubmit={async (e) => { e.preventDefault(); const match: Record<string, string> = {}; if (f.tool) match.tool = f.tool; if (f.agent_role) match.agent_role = f.agent_role
      if (await act(() => api.post('/policies/approvals', { name: f.name, match, risk_level: f.risk_level, approver_role: f.approver_role, escalate_after_minutes: f.escalate_after_minutes ? Number(f.escalate_after_minutes) : null, escalate_to_role: f.escalate_after_minutes ? 'owner' : null }), 'Policy created')) void list.reload() }}>
      <Field label="Name"><input required value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
      <Field label="Match tool"><input placeholder="e.g. send_email" value={f.tool} onChange={(e) => setF({ ...f, tool: e.target.value })} /></Field>
      <Field label="Match agent role"><input value={f.agent_role} onChange={(e) => setF({ ...f, agent_role: e.target.value })} /></Field>
      <Field label="Risk"><select value={f.risk_level} onChange={(e) => setF({ ...f, risk_level: e.target.value })}>{['low', 'medium', 'high', 'critical'].map((x) => <option key={x}>{x}</option>)}</select></Field>
      <Field label="Approver role"><select value={f.approver_role} onChange={(e) => setF({ ...f, approver_role: e.target.value })}>{['developer', 'admin', 'owner'].map((x) => <option key={x}>{x}</option>)}</select></Field>
      <Field label="Escalate after (minutes)"><input type="number" min={1} value={f.escalate_after_minutes} onChange={(e) => setF({ ...f, escalate_after_minutes: e.target.value })} /></Field>
      <div><button className="primary">Create policy</button></div></form></Card></div>
}
