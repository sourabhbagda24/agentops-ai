import { Activity, BarChart3, BookOpen, Boxes, Cpu, DollarSign, FlaskConical, Gauge, GitBranch, LayoutDashboard, LogOut, Play, Settings as Cog, ShieldCheck, Stamp, MessageSquare, Receipt, Telescope, Users, Briefcase, Waypoints, type LucideIcon } from 'lucide-react'
import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { api, setAuthLostHandler, tokens } from './api'
import { act, Field, Notice, Toasts } from './ui'
import Agents from './pages/Agents'
import Approvals from './pages/Approvals'
import Business from './pages/Business'
import Cost from './pages/Cost'
import CostReport from './pages/CostReport'
import Evaluation from './pages/Evaluation'
import Executions from './pages/Executions'
import Knowledge from './pages/Knowledge'
import Lab from './pages/Lab'
import Models from './pages/Models'
import Observability from './pages/Observability'
import Overview from './pages/Overview'
import RagEval from './pages/RagEval'
import Ask from './pages/Ask'
import Security from './pages/Security'
import Settings from './pages/Settings'
import LoadTest from './pages/LoadTest'
import Traces from './pages/Traces'
import Workflows from './pages/Workflows'

type Route = { path: string; label: string; icon: LucideIcon; el: (arg?: string) => ReactNode; group: string }
const routes: Route[] = [
  { path: 'overview', label: 'Overview', icon: LayoutDashboard, el: () => <Overview />, group: 'Run' },
  { path: 'ask', label: 'Ask documents', icon: MessageSquare, el: () => <Ask />, group: 'Run' },
  { path: 'agents', label: 'Agents', icon: Boxes, el: () => <Agents />, group: 'Run' },
  { path: 'workflows', label: 'Workflows', icon: GitBranch, el: (a) => <Workflows openId={a} />, group: 'Run' },
  { path: 'executions', label: 'Executions', icon: Play, el: (a) => <Executions openId={a} />, group: 'Run' },
  { path: 'approvals', label: 'Approvals', icon: Stamp, el: () => <Approvals />, group: 'Run' },
  { path: 'evaluation', label: 'Evaluation', icon: BarChart3, el: () => <Evaluation />, group: 'Quality' },
  { path: 'rageval', label: 'RAG Eval', icon: Telescope, el: () => <RagEval />, group: 'Quality' },
  { path: 'lab', label: 'Experiments & Lab', icon: FlaskConical, el: () => <Lab />, group: 'Quality' },
  { path: 'models', label: 'Models & Routing', icon: Cpu, el: () => <Models />, group: 'Quality' },
  { path: 'traces', label: 'Traces', icon: Waypoints, el: (a) => <Traces openId={a} />, group: 'Operate' },
  { path: 'loadtest', label: 'Load test', icon: Gauge, el: () => <LoadTest />, group: 'Operate' },
  { path: 'cost', label: 'Cost & Budgets', icon: DollarSign, el: () => <Cost />, group: 'Operate' },
  { path: 'costreport', label: 'Cost report', icon: Receipt, el: () => <CostReport />, group: 'Operate' },
  { path: 'observability', label: 'Observability', icon: Activity, el: () => <Observability />, group: 'Operate' },
  { path: 'security', label: 'Security & Governance', icon: ShieldCheck, el: () => <Security />, group: 'Operate' },
  { path: 'knowledge', label: 'Knowledge & Marketplace', icon: BookOpen, el: () => <Knowledge />, group: 'Platform' },
  { path: 'business', label: 'ROI, SLA & Billing', icon: Briefcase, el: () => <Business />, group: 'Platform' },
  { path: 'settings', label: 'Settings & Access', icon: Cog, el: () => <Settings />, group: 'Platform' },
]

function useHash(): [string, string | undefined] {
  const parse = () => { const [p, a] = location.hash.replace(/^#\/?/, '').split('/'); return [p || 'overview', a] as [string, string | undefined] }
  const [h, setH] = useState(parse)
  useEffect(() => { const f = () => setH(parse()); window.addEventListener('hashchange', f); return () => window.removeEventListener('hashchange', f) }, [])
  return h
}

function Auth({ onDone }: { onDone: () => void }) {
  const [mode, setMode] = useState<'login' | 'register' | 'accept'>('login')
  const [f, setF] = useState({ email: '', password: '', organization_name: '', token: '', full_name: '' })
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  async function submit(e: React.FormEvent) {
    e.preventDefault(); setBusy(true); setErr('')
    try {
      const t = mode === 'login' ? await api.post('/auth/login', { email: f.email, password: f.password })
        : mode === 'accept' ? await api.post('/auth/invitations/accept', { token: f.token.trim(), password: f.password, full_name: f.full_name || 'Member' })
        : await api.post('/auth/register', { email: f.email, password: f.password, organization_name: f.organization_name })
      tokens.set(t); onDone()
    } catch (x) { setErr(x instanceof Error ? x.message : 'Failed') } finally { setBusy(false) }
  }
  return <div className="auth"><form className="card stack" onSubmit={submit}>
    <div className="brand" style={{ padding: 0 }}><Telescope size={20} /> AgentOps AI</div>
    <div className="muted">Agent lifecycle &amp; intelligence platform</div>
    {err && <Notice kind="bad">{err}</Notice>}
    {mode === 'register' && <Field label="Organization"><input required minLength={2} value={f.organization_name} onChange={(e) => setF({ ...f, organization_name: e.target.value })} /></Field>}
    {mode === 'accept' && <>
      <Notice kind="info">Paste the invitation token your admin gave you and choose a password.</Notice>
      <Field label="Invitation token"><input required value={f.token} onChange={(e) => setF({ ...f, token: e.target.value })} /></Field>
      <Field label="Your name"><input value={f.full_name} onChange={(e) => setF({ ...f, full_name: e.target.value })} /></Field>
    </>}
    {mode !== 'accept' && <Field label="Email"><input type="email" required autoComplete="username" value={f.email} onChange={(e) => setF({ ...f, email: e.target.value })} /></Field>}
    <Field label="Password" hint={mode !== 'login' ? 'At least 8 characters' : undefined}><input type="password" required minLength={8} autoComplete={mode === 'login' ? 'current-password' : 'new-password'} value={f.password} onChange={(e) => setF({ ...f, password: e.target.value })} /></Field>
    <button className="primary" disabled={busy}>{mode === 'login' ? 'Sign in' : mode === 'accept' ? 'Accept invite & sign in' : 'Create organization'}</button>
    <button type="button" onClick={() => setMode(mode === 'login' ? 'register' : 'login')}>{mode === 'login' ? 'New here? Create an organization' : 'Have an account? Sign in'}</button>
    {mode !== 'accept' && <button type="button" onClick={() => setMode('accept')}>Have an invitation token? Accept invite</button>}
  </form><Toasts /></div>
}

export default function App() {
  const [authed, setAuthed] = useState(!!tokens.get())
  const [me, setMe] = useState<{ email: string; role: string; organization: { name: string; plan: string } } | null>(null)
  const [page, arg] = useHash()
  const logout = useCallback(async () => { try { await api.post('/auth/logout') } catch { /* already invalid */ } tokens.set(null); setAuthed(false); setMe(null) }, [])
  useEffect(() => { setAuthLostHandler(() => { setAuthed(false); setMe(null) }) }, [])
  useEffect(() => { if (authed) void act(() => api.get('/auth/me')).then((m) => m && setMe(m)) }, [authed])
  if (!authed) return <Auth onDone={() => setAuthed(true)} />
  const route = routes.find((r) => r.path === page) || routes[0]
  const groups = [...new Set(routes.map((r) => r.group))]
  return <div className="shell">
    <aside className="side"><div className="brand"><Telescope size={20} /> AgentOps AI</div>
      <nav className="nav" aria-label="Main">{groups.map((g) => <div key={g}><div className="nav-group">{g}</div>
        {routes.filter((r) => r.group === g).map((r) => <a key={r.path} href={`#/${r.path}`} className={r.path === route.path ? 'active' : ''}><r.icon size={16} />{r.label}</a>)}</div>)}</nav>
      <div className="nav-group">Account</div>
      <div className="small muted" style={{ padding: '2px 10px 8px' }}><Users size={12} /> {me?.email}<br />{me?.organization.name} · {me?.role} · {me?.organization.plan}</div>
      <button className="sm" onClick={logout} style={{ margin: '0 10px' }}><LogOut size={14} /> Sign out</button>
    </aside>
    <main className="main">{route.el(arg)}</main><Toasts /></div>
}