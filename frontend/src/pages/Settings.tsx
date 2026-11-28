import { useState } from 'react'
import { api } from '../api'
import { act, Badge, Card, Field, fmt, JsonView, Page, Table, Tabs, useLoad } from '../ui'

export default function Settings() {
  const [tab, setTab] = useState('Users')
  return <Page title="Settings & Access" sub="Users, API keys, provider credentials, retention and workspaces.">
    <Tabs tabs={['Users', 'API keys', 'Providers', 'Retention', 'Workspaces', 'System']} value={tab} onChange={setTab} />
    {tab === 'Users' && <Users />}{tab === 'API keys' && <Keys />}{tab === 'Providers' && <Providers />}{tab === 'Retention' && <Retention />}{tab === 'Workspaces' && <Workspaces />}{tab === 'System' && <System />}
  </Page>
}

function Users() {
  const users = useLoad(() => api.get('/users'))
  const [f, setF] = useState({ email: '', role: 'member' })
  const [token, setToken] = useState('')
  return <div className="stack"><Card title="Members"><Table rows={users.data} cols={[{ h: 'Email', r: (r) => r.email }, { h: 'Role', r: (r) => <Badge v={r.role} /> }, { h: 'Active', r: (r) => String(r.is_active) }, { h: 'Last login', r: (r) => fmt.dt(r.last_login_at) }]} /></Card>
    <Card title="Invite"><form className="row" onSubmit={async (e) => { e.preventDefault(); const r = await act(() => api.post('/users/invitations', f), 'Invitation created'); if (r) setToken(r.invitation_token) }}>
      <Field label="Email"><input type="email" required value={f.email} onChange={(e) => setF({ ...f, email: e.target.value })} /></Field>
      <Field label="Role"><select value={f.role} onChange={(e) => setF({ ...f, role: e.target.value })}>{['viewer', 'member', 'developer', 'admin'].map((r) => <option key={r}>{r}</option>)}</select></Field><button className="primary">Invite</button></form>
      {token && <p className="small">Give this one-time token to the invitee (shown once): <code>{token}</code></p>}</Card></div>
}

function Keys() {
  const keys = useLoad(() => api.get('/api-keys'))
  const [f, setF] = useState({ name: '', role: 'developer', expires_in_days: 90 })
  const [shown, setShown] = useState('')
  return <div className="stack"><Card title="API keys (send as X-API-Key)"><Table rows={keys.data} cols={[{ h: 'Name', r: (r) => r.name }, { h: 'Prefix', r: (r) => <code>{r.prefix}</code> }, { h: 'Role', r: (r) => r.role }, { h: 'Expires', r: (r) => fmt.dt(r.expires_at) },
    { h: '', r: (r) => <button className="sm danger" onClick={async () => { if (await act(() => api.del(`/api-keys/${r.id}`), 'Revoked')) void keys.reload() }}>Revoke</button> }]} /></Card>
    <Card title="Create key"><form className="row" onSubmit={async (e) => { e.preventDefault(); const r = await act(() => api.post('/api-keys', f), 'Key created'); if (r) { setShown(r.api_key); void keys.reload() } }}>
      <Field label="Name"><input required minLength={2} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
      <Field label="Role"><select value={f.role} onChange={(e) => setF({ ...f, role: e.target.value })}>{['viewer', 'member', 'developer', 'admin'].map((r) => <option key={r}>{r}</option>)}</select></Field><button className="primary">Create</button></form>
      {shown && <p className="small">Copy now — it will not be shown again: <code>{shown}</code></p>}</Card></div>
}

function Providers() {
  const creds = useLoad(() => api.get('/provider-credentials'))
  const info = useLoad(() => api.get('/providers'))
  const [f, setF] = useState({ provider: 'openai', api_key: '', label: '' })
  return <div className="stack"><Card title="Provider status"><JsonView value={info.data} /></Card>
    <Card title="Stored credentials (encrypted at rest, never returned)"><Table rows={creds.data} cols={[{ h: 'Provider', r: (r) => r.provider }, { h: 'Label', r: (r) => r.label }, { h: 'Hint', r: (r) => r.hint || '••••' },
      { h: '', r: (r) => <button className="sm danger" onClick={async () => { if (await act(() => api.del(`/provider-credentials/${r.provider}`), 'Removed')) void creds.reload() }}>Remove</button> }]} /></Card>
    <Card title="Set credential"><form className="row" onSubmit={async (e) => { e.preventDefault(); if (await act(() => api.put('/provider-credentials', f), 'Saved')) { setF({ ...f, api_key: '' }); void creds.reload(); void info.reload() } }}>
      <Field label="Provider"><select value={f.provider} onChange={(e) => setF({ ...f, provider: e.target.value })}>{['openai', 'groq', 'anthropic', 'gemini'].map((p) => <option key={p}>{p}</option>)}</select></Field>
      <Field label="API key"><input type="password" required minLength={8} autoComplete="off" value={f.api_key} onChange={(e) => setF({ ...f, api_key: e.target.value })} /></Field><button className="primary">Save</button></form></Card></div>
}

function Retention() {
  const r = useLoad(() => api.get('/governance/retention'))
  const gov = useLoad(() => api.get('/governance/settings'))
  const [f, setF] = useState({ data_type: 'executions', days: 90 })
  return <div className="stack"><Card title="Retention policies"><Table rows={r.data} cols={[{ h: 'Data', r: (x) => x.data_type }, { h: 'Days', r: (x) => x.days }, { h: 'Enabled', r: (x) => String(x.enabled) }]} />
    <div style={{ height: 10 }} /><button className="sm danger" onClick={async () => { await act(() => api.post('/governance/retention/apply'), 'Retention applied') }}>Apply now</button></Card>
    <Card title="Set policy"><form className="row" onSubmit={async (e) => { e.preventDefault(); if (await act(() => api.put('/governance/retention', { ...f, enabled: true }), 'Saved')) void r.reload() }}>
      <Field label="Data type"><select value={f.data_type} onChange={(e) => setF({ ...f, data_type: e.target.value })}>{['executions', 'llm_calls', 'spans', 'logs', 'audit', 'documents'].map((x) => <option key={x}>{x}</option>)}</select></Field>
      <Field label="Days"><input type="number" min={1} value={f.days} onChange={(e) => setF({ ...f, days: Number(e.target.value) })} /></Field><button className="primary">Save</button></form></Card>
    <Card title="Governance settings"><JsonView value={gov.data} /></Card></div>
}

function Workspaces() {
  const ws = useLoad(() => api.get('/workspaces'))
  const [name, setName] = useState('')
  return <div className="stack"><Card title="Workspaces"><Table rows={ws.data} cols={[{ h: 'Name', r: (r) => r.name }, { h: 'Description', r: (r) => r.description }]} /></Card>
    <Card title="New workspace"><form className="row" onSubmit={async (e) => { e.preventDefault(); if (await act(() => api.post('/workspaces', { name }), 'Created')) { setName(''); void ws.reload() } }}>
      <Field label="Name"><input required minLength={2} value={name} onChange={(e) => setName(e.target.value)} /></Field><button className="primary">Create</button></form></Card></div>
}

function System() {
  const info = useLoad(() => api.get('/system/info'))
  return <Card title="System info"><JsonView value={info.data} /></Card>
}
