import { useRef, useState } from 'react'
import { api } from '../api'
import { act, Badge, Card, Field, JsonView, Page, Table, Tabs, useLoad } from '../ui'

export default function Knowledge() {
  const [tab, setTab] = useState('Documents')
  return <Page title="Knowledge & Marketplace" sub="Documents for retrieval, the system graph, and reusable agent templates.">
    <Tabs tabs={['Documents', 'Graph', 'Marketplace']} value={tab} onChange={setTab} />
    {tab === 'Documents' && <Docs />}{tab === 'Graph' && <Graph />}{tab === 'Marketplace' && <Market />}
  </Page>
}

function Docs() {
  const docs = useLoad(() => api.get('/documents'))
  const file = useRef<HTMLInputElement>(null)
  const [sens, setSens] = useState('internal')
  const [q, setQ] = useState('')
  const [hits, setHits] = useState<any>(null)
  const [topK, setTopK] = useState(5)
  const [openId, setOpenId] = useState('')
  const [analyzing, setAnalyzing] = useState('')
  const upload = async () => {
    const f = file.current?.files?.[0]; if (!f) return
    const form = new FormData(); form.append('file', f); form.append('sensitivity', sens)
    const up: any = await act(() => api.upload('/documents', form), 'Uploaded')
    if (up) { if (file.current) file.current.value = ''; void docs.reload(); if (up.id) { setOpenId(up.id); void analyze(up.id) } }  // tell the user what the file is, right away
  }
  const analyze = async (id: string, type?: string) => {
    setAnalyzing(id)
    try { await act(() => api.post(`/documents/${id}/analyze`, type ? { type } : {}), type ? 'Type updated' : 'Document analysed') } finally { setAnalyzing('') }
    void docs.reload()
  }
  const openDoc = (docs.data || []).find((d: any) => d.id === openId)
  return <div className="stack">
    <Card title="Upload (text, PDF, CSV/XLSX; images and audio only store metadata unless OCR/vision is configured)">
      <div className="row"><input type="file" ref={file} /><select style={{ width: 'auto' }} value={sens} onChange={(e) => setSens(e.target.value)}>{['public', 'internal', 'confidential'].map((s) => <option key={s}>{s}</option>)}</select><button className="primary" onClick={upload}>Upload</button></div>
    </Card>
    <Card title="Documents"><Table rows={docs.data} cols={[{ h: 'File', r: (r) => r.filename }, { h: 'Kind', r: (r) => r.kind }, { h: 'Looks like', r: (r) => r.meta?.profile?.type_label ?? <span className="muted small">not analysed</span> }, { h: 'Chunks', r: (r) => r.chunks }, { h: 'Sensitivity', r: (r) => <Badge v={r.sensitivity} /> },
      { h: '', r: (r) => <button className="sm" onClick={() => setOpenId(r.id === openId ? '' : r.id)}>{r.id === openId ? 'Hide' : 'Details'}</button> },
      { h: '', r: (r) => <button className="sm danger" onClick={async () => { if (await act(() => api.del(`/documents/${r.id}`), 'Deleted')) void docs.reload() }}>Delete</button> }]} /></Card>
    {openDoc && <DocCard doc={openDoc} busy={analyzing === openDoc.id} onAnalyze={(type) => void analyze(openDoc.id, type)} />}
    <Card title="Test retrieval"><form className="row" onSubmit={async (e) => { e.preventDefault(); setHits(await act(() => api.get('/documents/search', { q, top_k: topK }))) }}>
      <Field label="Query"><input value={q} onChange={(e) => setQ(e.target.value)} /></Field>
      <Field label="Results"><select style={{ width: 'auto' }} value={topK} onChange={(e) => setTopK(Number(e.target.value))}>{[3, 5, 10, 20, 30].map((n) => <option key={n} value={n}>{n}</option>)}</select></Field><button className="primary">Search</button></form>{hits && <JsonView value={hits} />}</Card>
  </div>
}

const TYPE_OPTIONS: Record<string, string> = { qa: 'Q&A / interview guide', resume: 'Resume / CV', pricing: 'Pricing / product sheet', report: 'Report / notes / manual', scanned: 'Little or no text (scanned image?)' }

/** What is this file, and what can I do with it? Detected by the server right after upload. */
function DocCard({ doc, busy, onAnalyze }: { doc: any; busy: boolean; onAnalyze: (type?: string) => void }) {
  const p = doc.meta?.profile
  const go = (hash: string, key: string, val: string) => { try { sessionStorage.setItem(key, val) } catch { /* private mode */ } location.hash = hash }
  if (!p) return <Card title={`About: ${doc.filename}`}><p className="muted small">Not analysed yet.</p><button className="primary" disabled={busy} onClick={() => onAnalyze()}>{busy ? 'Analysing…' : 'Analyse this document'}</button></Card>
  return <Card title={`About: ${doc.filename}`} actions={<button className="sm" disabled={busy} onClick={() => onAnalyze()}>{busy ? 'Analysing…' : 'Analyse again'}</button>}>
    <div className="stack">
      <div className="row"><Badge v={p.type_label} /><span className="muted small">{p.type_source === 'you' ? 'set by you' : 'auto-detected, can be wrong'}</span>
        <select style={{ width: 'auto' }} value={p.type} onChange={(e) => onAnalyze(e.target.value)} disabled={busy}>{Object.entries(TYPE_OPTIONS).map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select></div>
      <div className="small muted">{p.pages ? `${p.pages} pages · ` : ''}{p.words} words · {p.chunks} chunks{p.questions_found ? ` · ${p.questions_found} questions found inside the file` : ''}</div>
      {p.summary && <div style={{ lineHeight: 1.6 }}>{p.summary}</div>}
      {p.note && <div className="small muted">{p.note}</div>}
      {p.example_questions?.length > 0 && <div><div className="small muted">Try asking:</div><div className="stack">{p.example_questions.map((q: string) => <button key={q} className="sm" style={{ textAlign: 'left' }} onClick={() => { try { sessionStorage.setItem('ask_doc', doc.id); sessionStorage.setItem('ask_q', q) } catch { /* private mode */ } location.hash = '#/ask' }}>{q}</button>)}</div></div>}
      {p.type !== 'scanned' && <div className="row">
        <button className="primary" onClick={() => go('#/ask', 'ask_doc', doc.id)}>Ask this document</button>
        <button onClick={() => { try { sessionStorage.setItem('ask_doc', doc.id); sessionStorage.setItem('ask_summarize', '1') } catch { /* private mode */ } location.hash = '#/ask' }}>Summarize</button>
        <button onClick={() => go('#/rageval', 'rageval_doc', doc.id)}>{p.questions_found ? `Test search with the file's own ${p.questions_found} questions` : 'Test search quality'}</button>
      </div>}
    </div>
  </Card>
}

function Graph() {
  const g = useLoad(() => api.get('/graph'))
  const nodes: any[] = g.data?.nodes || [], edges: any[] = g.data?.edges || []
  return <div className="stack"><Card title="Entities" actions={<button className="sm" onClick={async () => { await act(() => api.post('/graph/sync'), 'Sync requested') }}>Sync to Neo4j (if configured)</button>}>
    <p className="muted small">Built from the relational database; Neo4j is optional.</p>
    <Table rows={nodes} cols={[{ h: 'Type', r: (r) => <Badge v={r.type} /> }, { h: 'Label', r: (r) => r.label || r.name || r.id }, { h: 'Id', r: (r) => <code>{String(r.id).slice(0, 8)}</code> }]} />
  </Card><Card title="Relationships"><Table rows={edges} cols={[{ h: 'From', r: (r) => String(r.source).slice(0, 8) }, { h: 'Relation', r: (r) => r.type || r.relation }, { h: 'To', r: (r) => String(r.target).slice(0, 8) }]} /></Card></div>
}

function Market() {
  const list = useLoad(() => api.get('/marketplace'))
  const [spec, setSpec] = useState('{\n  "name": "My Agent",\n  "role": "writer",\n  "system_prompt": "You write concise, sourced summaries.",\n  "tools": []\n}')
  const [slug, setSlug] = useState('')
  return <div className="stack"><Card title="Templates"><Table rows={list.data} cols={[{ h: 'Name', r: (r) => r.name }, { h: 'Category', r: (r) => r.category }, { h: 'Status', r: (r) => <Badge v={r.status} /> }, { h: 'Version', r: (r) => r.version }, { h: 'Imports', r: (r) => r.imports },
    { h: '', r: (r) => <div className="row"><button className="sm primary" onClick={async () => { await act(() => api.post(`/marketplace/${r.id}/import`, {}), 'Imported as an agent') }}>Import</button>
      {r.status === 'pending' && <button className="sm" onClick={async () => { if (await act(() => api.post(`/marketplace/${r.id}/review`, { approve: true }), 'Approved')) void list.reload() }}>Approve</button>}</div> }]} /></Card>
    <Card title="Publish template"><form className="stack" onSubmit={async (e) => { e.preventDefault(); let parsed; try { parsed = JSON.parse(spec) } catch { return void act(async () => { throw new Error('Spec is not valid JSON') }) }
      if (await act(() => api.post('/marketplace/publish', { slug, spec: parsed, visibility: 'org' }), 'Submitted for approval')) void list.reload() }}>
      <Field label="Slug" hint="lowercase letters, digits, dashes"><input required pattern="[a-z0-9-]{2,60}" value={slug} onChange={(e) => setSlug(e.target.value)} /></Field>
      <Field label="Spec (JSON)"><textarea rows={8} value={spec} onChange={(e) => setSpec(e.target.value)} /></Field><div><button className="primary">Publish</button></div></form></Card></div>
}