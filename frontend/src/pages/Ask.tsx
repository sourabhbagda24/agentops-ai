import { useEffect, useState } from 'react'
import { api } from '../api'
import { DEMO_DOC, DEMO_FILENAME } from '../demoData'
import { act, Badge, Card, Page } from '../ui'

type Source = { n: number; document_id: string; filename: string; chunk_id: string; score: number | null; text: string }
type Answer = { question: string; answer: string; abstained: boolean; sources: Source[]; cited: number[]; model?: string; actual_cost?: number; cached?: boolean; mode?: string; cascade?: { enabled: boolean; escalated: boolean; first_model: string | null } }

// Splits "... [1] ..." into plain text + clickable citation chips.
function WithCites({ text, onPick }: { text: string; onPick: (n: number) => void }) {
  return <>{text.split(/(\[\d{1,2}\])/g).map((part, i) => {
    const m = /^\[(\d{1,2})\]$/.exec(part)
    return m ? <button key={i} className="sm" style={{ margin: '0 2px', padding: '0 6px' }} onClick={() => onPick(Number(m[1]))}>{part}</button> : <span key={i}>{part}</span>
  })}</>
}

export default function Ask() {
  const [docs, setDocs] = useState<any[]>([])
  const [docId, setDocId] = useState('')
  const [q, setQ] = useState('')
  const [topK, setTopK] = useState(5)
  const [cascade, setCascade] = useState(true)
  const [busy, setBusy] = useState(false)
  const [chat, setChat] = useState<Answer[]>([])
  const [autoSum, setAutoSum] = useState('')
  const [open, setOpen] = useState<{ turn: number; n: number } | null>(null)

  const loadDocs = () => api.get('/documents').then((d: any) => setDocs(Array.isArray(d) ? d : [])).catch(() => setDocs([]))
  useEffect(() => {
    void loadDocs()
    try {  // set by the document card in Knowledge
      const d = sessionStorage.getItem('ask_doc'), pq = sessionStorage.getItem('ask_q'), sm = sessionStorage.getItem('ask_summarize')
      sessionStorage.removeItem('ask_doc'); sessionStorage.removeItem('ask_q'); sessionStorage.removeItem('ask_summarize')
      if (d) setDocId(d)
      if (pq) setQ(pq)
      if (d && sm) setTimeout(() => setAutoSum(d), 0)
    } catch { /* private mode */ }
  }, [])
  useEffect(() => { if (autoSum) { setAutoSum(''); void send(true) } }, [autoSum]) // eslint-disable-line react-hooks/exhaustive-deps
  const hasSample = docs.some((d) => d.filename === DEMO_FILENAME)
  const addSample = async () => {
    const form = new FormData(); form.append('file', new File([DEMO_DOC], DEMO_FILENAME, { type: 'text/plain' }))
    if (await act(() => api.upload('/documents', form), 'Sample document added')) void loadDocs()
  }

  const send = async (summarize = false) => {
    const question = summarize ? 'Summarize this document' : q.trim(); if (!question || busy) return
    setBusy(true)
    const res: any = await act(() => api.post('/documents/ask', { question, top_k: topK, document_id: docId || null, summarize, cascade }))
    setBusy(false)
    if (res) { setChat((c) => [...c, { question, ...res }]); if (!summarize) setQ(''); setOpen(null) }
  }

  return <Page title="Ask your documents" sub="Answers come only from your uploaded files, with sources. If the files do not contain the answer, it says so.">
    <Card title="Question">
      <form className="row" onSubmit={(e) => { e.preventDefault(); void send() }}>
        <input style={{ flex: 1, minWidth: 260 }} placeholder="e.g. What is the Growth plan price?" value={q} onChange={(e) => setQ(e.target.value)} />
        <select style={{ width: 'auto' }} value={docId} onChange={(e) => setDocId(e.target.value)}>
          <option value="">All documents</option>
          {docs.map((d) => <option key={d.id} value={d.id}>{d.filename}</option>)}
        </select>
        <select style={{ width: 'auto' }} value={topK} onChange={(e) => setTopK(Number(e.target.value))}>{[3, 5, 8].map((n) => <option key={n} value={n}>{n} sources</option>)}</select>
        <label className="small row" title="Tries the cheapest model first and only uses a bigger one if its answer has no valid source citation."><input type="checkbox" checked={cascade} onChange={(e) => setCascade(e.target.checked)} />cheap model first</label>
        <button className="primary" disabled={busy || !q.trim()}>{busy ? 'Thinking…' : 'Ask'}</button>
        <button type="button" disabled={busy || docs.length === 0} onClick={() => void send(true)} title="Summarizes the selected document (or the only one you have)">Summarize document</button>
      </form>
      {docs.length === 0 && <p className="muted small">No documents yet — upload a PDF in Knowledge → Documents, or load the sample below.</p>}
      <div className="row" style={{ marginTop: 8 }}>
        {!hasSample && <button className="sm" onClick={() => void addSample()}>Load sample document (fictional pricing data)</button>}
        {hasSample && ['Compare Northwind Analytics and Contoso Insights pricing.', 'Which is cheaper for a 20-person team that needs SSO with annual billing?', 'How many customers does Northwind Analytics have?'].map((s) => <button key={s} className="sm" onClick={() => setQ(s)}>{s}</button>)}
      </div>
    </Card>
    {[...chat].reverse().map((a, ri) => {
      const turn = chat.length - 1 - ri
      const pick = open && open.turn === turn ? open.n : null
      return <Card key={turn} title={a.question}>
        <div style={{ lineHeight: 1.6 }}>
          {a.abstained ? <><Badge v="not in documents" /> <span style={{ marginLeft: 8 }}>{a.answer}</span></> : <WithCites text={a.answer} onPick={(n) => setOpen({ turn, n })} />}
        </div>
        {a.sources.length > 0 && <div className="stack" style={{ marginTop: 12 }}>
          <div className="muted small">{a.abstained ? 'Searched these passages (none had the answer):' : a.mode === 'summary' ? 'Parts of the document used' : 'Sources'}{a.model ? ` · ${a.model}` : ''}{a.cached ? ' · cached' : ''}{a.actual_cost != null ? ` · $${Number(a.actual_cost).toFixed(5)}` : ''}{a.cascade?.first_model ? (a.cascade.escalated ? ` · cheap model (${a.cascade.first_model}) failed the check, escalated` : ' · cheap model was enough') : ''}</div>
          {a.sources.map((s) => {
            const used = a.cited.includes(s.n), shown = pick === s.n
            return <div key={s.n} style={{ border: '1px solid var(--border, #ddd)', borderRadius: 8, padding: 8, opacity: a.abstained || used ? 1 : 0.65, outline: shown ? '2px solid var(--accent, #6366f1)' : 'none' }}>
              <div className="row" style={{ cursor: 'pointer' }} onClick={() => setOpen(shown ? null : { turn, n: s.n })}>
                <b>[{s.n}]</b><span>{s.filename}</span>{used && <Badge v="used" />}{s.score != null && <span className="muted small">score {Number(s.score).toFixed(3)}</span>}
              </div>
              <div className="small" style={{ marginTop: 6, whiteSpace: 'pre-wrap' }}>{shown ? s.text : s.text.slice(0, 160) + (s.text.length > 160 ? '…' : '')}</div>
            </div>
          })}
        </div>}
      </Card>
    })}
  </Page>
}