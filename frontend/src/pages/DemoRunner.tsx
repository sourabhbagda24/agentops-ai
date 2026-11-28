import { useState } from 'react'
import { api } from '../api'
import { DEMO_DOC, DEMO_FILENAME, DEMO_QUESTIONS } from '../demoData'
import { act, Card, Notice } from '../ui'

/** One-click demo: uploads the sample document (once), finds the built-in demo workflow, runs it, opens the execution. */
export default function DemoRunner() {
  const [q, setQ] = useState(DEMO_QUESTIONS[0].text)
  const [busy, setBusy] = useState(false)
  const [step, setStep] = useState('')

  const run = async () => {
    setBusy(true)
    try {
      setStep('Checking sample document…')
      const docs: any[] = await api.get('/documents')
      if (!docs.some((d) => d.filename === DEMO_FILENAME)) {
        setStep('Uploading sample document…')
        const form = new FormData()
        form.append('file', new File([DEMO_DOC], DEMO_FILENAME, { type: 'text/plain' }))
        await api.upload('/documents', form)
      }
      setStep('Finding demo workflow…')
      const wfs: any[] = await api.get('/workflows')
      const wf = wfs.find((w) => /demo/i.test(w.name)) ?? wfs.find((w) => !(w.settings_json?.is_template))
      if (!wf) throw new Error('No workflow found. Create one under Workflows first.')
      setStep('Starting run…')
      const ex = await api.post(`/workflows/${wf.id}/execute`, { input_text: q })
      location.hash = `#/executions/${ex.id}`
    } catch (e) {
      await act(async () => { throw e })
    } finally { setBusy(false); setStep('') }
  }

  return <Card title="Try it: run the demo workflow">
    <p className="muted small">Uploads a small invented pricing document, then runs the 5-agent workflow (planner → researcher → analyst → writer → reviewer) on your question. You land on the execution page with live progress, trace waterfall, cost and evaluation score.</p>
    <div className="row" style={{ marginBottom: 8 }}>
      {DEMO_QUESTIONS.map((d) => <button key={d.label} className="sm" onClick={() => setQ(d.text)} disabled={busy}>{d.label}</button>)}
    </div>
    <textarea rows={2} value={q} onChange={(e) => setQ(e.target.value)} disabled={busy} />
    <div className="row" style={{ marginTop: 10 }}>
      <button className="primary" onClick={run} disabled={busy || q.trim().length < 3}>{busy ? 'Working…' : 'Run demo'}</button>
      {step && <span className="muted small">{step}</span>}
    </div>
    <Notice kind="info">With no provider key configured this uses the deterministic mock provider (output is templated, not a real LLM). Add a key under Settings → Providers for real answers.</Notice>
  </Card>
}