/* eslint-disable @typescript-eslint/no-explicit-any */
import { useEffect, useState } from 'react'
import { api } from '../api'
import { act, Badge, Card, Field, fmt, Loading, Notice, Page, Stat, Table, useLoad } from '../ui'

export default function LoadTest() {
  const [users, setUsers] = useState(50)
  const [seconds, setSeconds] = useState(60)
  const [withWorkflows, setWithWorkflows] = useState(false)
  const [sel, setSel] = useState<string | null>(null)
  const st = useLoad(() => api.get('/loadtest/status'), [], 2000)
  const history = useLoad(() => api.get('/traces', { project: 'load-tests', days: 90, limit: 30 }), [], 8000)
  const s = st.data
  const running = s?.status === 'running' || s?.status === 'stopping'
  useEffect(() => { if (s?.status === 'finished' && s.trace_id) setSel(s.trace_id) }, [s?.status, s?.trace_id])

  const start = async () => {
    if (await act(() => api.post('/loadtest/start', { users, duration_s: seconds, include_workflows: withWorkflows }), 'Load test started')) { setSel(null); void st.reload(true) }
  }
  const [prep, setPrep] = useState<any>(null)
  const prepare = async () => { const r = await act(() => api.post('/loadtest/prepare', {}), 'Ready for Locust'); if (r) setPrep(r) }
  const stop = async () => { if (await act(() => api.post('/loadtest/stop', {}), 'Stopping…')) void st.reload(true) }

  return <Page title="Load test" sub="Send many users' worth of requests to this server and see how fast it answers. Runs on this machine; results are saved in Traces (project load-tests).">
    <div className="grid" style={{ gridTemplateColumns: 'minmax(0,1fr) minmax(0,1.6fr)', alignItems: 'start' }}>
      <div className="stack">
      <Card title="Run Locust yourself">
        <div className="stack">
          <div className="small muted">Prefer your own terminal? Click once, then run the command below in the project folder. When Locust stops, its result shows up on this page.</div>
          <div><button onClick={() => void prepare()} disabled={running}>Prepare for Locust</button></div>
          {prep && <Notice kind="ok">Ready ({prep.keys} temporary keys written, valid 7 days). Now run: <pre>{prep.command}</pre>Open http://localhost:8089, start the test, press Stop when done.</Notice>}
        </div>
      </Card>
      <Card title="Run a test">
        <div className="stack">
          <Field label="Virtual users (1–200)" hint="Each one keeps sending requests, like a real client."><input type="number" min={1} max={200} value={users} onChange={(e) => setUsers(Number(e.target.value))} disabled={running} /></Field>
          <Field label="Duration in seconds (10–300)"><input type="number" min={10} max={300} value={seconds} onChange={(e) => setSeconds(Number(e.target.value))} disabled={running} /></Field>
          <label className="row small"><input type="checkbox" checked={withWorkflows} onChange={(e) => setWithWorkflows(e.target.checked)} disabled={running} style={{ width: 'auto' }} /> Also run real workflows</label>
          {withWorkflows && <Notice kind="warn">Workflows will call whatever models are enabled. If one is a paid provider (e.g. Groq), this uses your quota and may cost money.</Notice>}
          {running
            ? <div className="stack">
              <div className="small muted">Running: {s.users} users · {Math.round(s.elapsed_s ?? 0)}s of {s.duration_s}s</div>
              <div style={{ height: 8, background: 'rgba(127,127,127,.2)', borderRadius: 4 }}><div style={{ height: 8, borderRadius: 4, background: '#3b82f6', width: `${Math.min(100, ((s.elapsed_s ?? 0) / s.duration_s) * 100)}%` }} /></div>
              <div><button onClick={() => void stop()} disabled={s.status === 'stopping'}>Stop</button></div>
            </div>
            : <div><button className="primary" onClick={() => void start()}>Start load test</button></div>}
          {s?.status === 'failed' && <Notice kind="bad">The test failed: {s.error}</Notice>}
          <div className="small muted">Needs the Locust package on the server (pip install "locust&gt;=2.29,&lt;3") and an admin account. Uses temporary API keys that are revoked when it ends. Numbers are a floor: the load generator shares this computer with the server.</div>
        </div>
      </Card>
      </div>
      <div className="stack">
        {sel ? <Result id={sel} /> : <Card><div className="muted">{running ? 'Result appears here when the test ends.' : 'Start a test, or pick an earlier one below.'}</div></Card>}
        <Card title="Earlier tests">
          <Loading error={history.error} loading={false} />
          <Table rows={history.data?.map((t: any) => ({ ...t, id: t.trace_id }))} empty="No load tests yet." onRow={(r) => setSel(r.trace_id)}
            cols={[{ h: 'Status', r: (r) => <Badge v={r.status} /> }, { h: 'Test', r: (r) => r.name }, { h: 'Result', r: (r) => <span className="small">{(r.output_preview ?? '').split(',').slice(2, 4).join(',')}</span> }, { h: 'When', r: (r) => fmt.dt(r.started_at) }]} />
        </Card>
      </div>
    </div>
  </Page>
}

function Result({ id }: { id: string }) {
  const t = useLoad(() => api.get(`/traces/${id}`), [id])
  if (!t.data) return <Card><Loading error={t.error} loading={t.loading} /></Card>
  const root = t.data.spans.find((x: any) => !x.parent_id)
  const rows = t.data.spans.filter((x: any) => x.parent_id).map((x: any) => ({ id: x.span_id, name: x.name, ...x.metadata }))
  const reqs = rows.reduce((a: number, r: any) => a + (r.requests ?? 0), 0)
  const fails = rows.reduce((a: number, r: any) => a + (r.failures ?? 0), 0)
  return <Card title={root?.name ?? 'Result'} actions={<Badge v={t.data.status} />}>
    <div className="stack">
      <div className="grid g4">
        <Stat label="Requests" value={fmt.num(reqs)} /><Stat label="Failed" value={fmt.num(fails)} note={reqs ? `${((fails / reqs) * 100).toFixed(1)}%` : undefined} />
        <Stat label="Users" value={String(root?.metadata?.users ?? '')} /><Stat label="Worst 95%" value={`${Math.max(0, ...rows.map((r: any) => r.p95_ms ?? 0)).toFixed(0)} ms`} note="slowest endpoint" />
      </div>
      <div className="small muted">{(root?.output ?? '').split('\n')[0]}</div>
      <Table rows={rows} empty="No data" cols={[{ h: 'Endpoint', r: (r) => r.name }, { h: 'Requests', r: (r) => r.requests }, { h: 'Fails', r: (r) => r.failures },
        { h: 'Median', r: (r) => `${(r.median_ms ?? 0).toFixed(0)} ms` }, { h: '95%', r: (r) => `${(r.p95_ms ?? 0).toFixed(0)} ms` }, { h: '99%', r: (r) => `${(r.p99_ms ?? 0).toFixed(0)} ms` }]} />
      <div className="small muted">Fewer failures and lower numbers are better. A request that waits too long (about 30 s or more) is counted as failed.</div>
    </div>
  </Card>
}