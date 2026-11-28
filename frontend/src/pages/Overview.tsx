import { Area, AreaChart, Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { api } from '../api'
import { Badge, Card, fmt, Loading, Notice, Page, Stat, Table, useLoad } from '../ui'

export default function Overview() {
  const m = useLoad(() => api.get('/metrics/overview'), [], 10000)
  const alerts = useLoad(() => api.get('/alerts'), [], 15000)
  const d = m.data
  return <Page title="Overview" sub="Live numbers from your organisation's executions. Nothing here is sample data.">
    <Loading error={m.error} loading={m.loading && !d} />
    {d && <div className="stack">
      <div className="grid g4">
        <Stat label="Executions" value={fmt.num(d.executions_total)} note={`${fmt.pct(d.success_rate)} succeeded`} />
        <Stat label="Avg / p95 latency" value={`${fmt.ms(d.avg_latency_ms)} / ${fmt.ms(d.p95_latency_ms)}`} />
        <Stat label="Avg evaluation score" value={fmt.score(d.avg_evaluation_score)} note="lexical-proxy metrics; see Evaluation" />
        <Stat label="Actual cost" value={fmt.usd(d.actual_cost)} note={`${fmt.num(d.total_tokens)} tokens · estimate ${fmt.usd(d.estimated_cost)}`} />
        <Stat label="Agents" value={`${d.agents_active}/${d.agents_total}`} note="active / total" />
        <Stat label="Workflows" value={d.workflows_total} />
        <Stat label="Open alerts" value={d.open_alerts} />
        <Stat label="Pending approvals" value={d.pending_approvals} />
      </div>
      <div className="grid g2">
        <Card title="Quality trend">{d.quality_trend?.length ? <ResponsiveContainer width="100%" height={220}><AreaChart data={d.quality_trend}><CartesianGrid strokeDasharray="3 3" opacity={0.3} /><XAxis dataKey="day" fontSize={11} /><YAxis domain={[0, 1]} fontSize={11} /><Tooltip /><Area dataKey="avg_score" stroke="var(--accent)" fill="var(--accent)" fillOpacity={0.15} /></AreaChart></ResponsiveContainer> : <div className="muted">No scored executions yet. Run a workflow.</div>}</Card>
        <Card title="Model usage">{d.model_usage?.length ? <ResponsiveContainer width="100%" height={220}><BarChart data={d.model_usage}><CartesianGrid strokeDasharray="3 3" opacity={0.3} /><XAxis dataKey="model" fontSize={11} /><YAxis fontSize={11} /><Tooltip /><Bar dataKey="calls" fill="var(--accent)" /></BarChart></ResponsiveContainer> : <div className="muted">No LLM calls yet.</div>}</Card>
      </div>
      <div className="grid g2">
        <Card title="Agent performance"><Table rows={d.agent_performance} cols={[{ h: 'Agent role', r: (r) => r.agent }, { h: 'LLM calls', r: (r) => r.calls }, { h: 'Error rate', r: (r) => fmt.pct(r.error_rate) }, { h: 'Avg latency', r: (r) => fmt.ms(r.avg_latency_ms) }]} /></Card>
        <Card title="Alerts &amp; incidents">
          {alerts.data?.length ? <Table rows={alerts.data} cols={[{ h: 'Severity', r: (r) => <Badge v={r.severity} /> }, { h: 'Kind', r: (r) => r.kind }, { h: 'Title', r: (r) => r.title ?? r.message }]} /> : <Notice kind="ok">No open alerts.</Notice>}
        </Card>
      </div>
    </div>}
  </Page>
}
