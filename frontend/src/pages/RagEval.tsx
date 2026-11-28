/* eslint-disable @typescript-eslint/no-explicit-any */
import { useEffect, useRef, useState } from 'react'
import { api } from '../api'
import { RAG_DATASETS, type RagItem } from '../ragDatasets'
import { Badge, Card, Field, fmt, Loading, Notice, Page, Stat, Table, useLoad } from '../ui'

// ---- metrics (same definitions as backend/app/evaluation/rag_eval.py) ----
const squeeze = (s: string) => (s || '').toLowerCase().replace(/\s+/g, '')
const hasAny = (text: string, alts: string[]) => { const t = squeeze(text); return alts.some((a) => t.includes(squeeze(a))) }
const relevant = (text: string, facts: string[][]) => facts.some((f) => hasAny(text, f))

/** Short fingerprint of the question list: two runs are only fairly comparable when it matches. */
function fingerprint(rs: { id: string; question: string }[]) {
  let h = 5381
  for (const ch of rs.map((r) => `${r.id}|${r.question}`).join('\n')) h = ((h << 5) + h + ch.charCodeAt(0)) >>> 0
  return h.toString(36).slice(0, 6)
}
function parseRun(name: string) {
  const m = /^rag eval \(UI\): (.*?) \| k=(\d+) \| q=(\d+) \| hit=([\d.]+) recall=([\d.]+) mrr=([\d.]+) ndcg=([\d.]+)(?: \| set=(\w+))?(?: \| note: (.*))?$/.exec(name || '')
  return m ? { label: m[1], k: Number(m[2]), q: Number(m[3]), hit: Number(m[4]), recall: Number(m[5]), mrr: Number(m[6]), ndcg: Number(m[7]), set: m[8] || '', note: m[9] || '' } : null
}

function metrics(chunks: string[], facts: string[][], k: number) {
  const top = chunks.slice(0, k)
  const rel = top.map((c) => relevant(c, facts))
  const found = facts.filter((f) => top.some((c) => hasAny(c, f))).length
  const first = rel.indexOf(true) + 1
  const relCount = rel.filter(Boolean).length
  const dcg = rel.reduce((a, r, i) => a + (r ? 1 / Math.log2(i + 2) : 0), 0)
  const nIdeal = Math.min(k, Math.max(facts.length, relCount))
  let ideal = 0
  for (let i = 1; i <= nIdeal; i++) ideal += 1 / Math.log2(i + 1)
  return { hit: relCount > 0 ? 1 : 0, recall: found / facts.length, precision: k ? relCount / k : 0, mrr: first ? 1 / first : 0, ndcg: ideal ? dcg / ideal : 0, found, total: facts.length }
}
const mean = (xs: number[]) => (xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : null)
const pct = (v: number | null) => (v == null ? 'n/a' : `${(v * 100).toFixed(0)}%`)
const num = (v: number | null) => (v == null ? 'n/a' : v.toFixed(2))

type Row = { id: string; question: string; answerable: boolean; m: ReturnType<typeof metrics> | null; top: number | null; ms?: number; chunks: { score: number; text: string; ok: boolean }[] }

export default function RagEval() {
  const [dsKey, setDsKey] = useState('')
  const [genN, setGenN] = useState(10)
  const [generating, setGenerating] = useState(false)
  const [custom, setCustom] = useState<RagItem[] | null>(null)
  const [customName, setCustomName] = useState('')
  const [k, setK] = useState(5)
  const [rows, setRows] = useState<Row[]>([])
  const [running, setRunning] = useState(false)
  const [progress, setProgress] = useState(0)
  const [sel, setSel] = useState<string | null>(null)
  const [saved, setSaved] = useState('')
  const [note, setNote] = useState('')
  const [rewrite, setRewrite] = useState(false)
  const [reranker, setReranker] = useState('')  // '' = server default
  const [tune, setTune] = useState<any>(null)
  const [tuning, setTuning] = useState(false)
  const [checks, setChecks] = useState<any[]>([])
  const [checking, setChecking] = useState(false)
  const [cmp, setCmp] = useState<string[]>([])
  const [err, setErr] = useState('')
  const fileRef = useRef<HTMLInputElement>(null)
  const docs = useLoad(() => api.get('/documents'), [])
  const hist = useLoad(() => api.get('/traces', { project: 'rag-eval', days: 90, limit: 30 }), [])
  const cmpRuns = cmp.map((id) => { const t = (hist.data || []).find((x: any) => x.trace_id === id); return t ? { ...t, p: parseRun(t.name)! } : null }).filter(Boolean) as any[]

  const docList: any[] = docs.data ?? []
  const docSel = dsKey.startsWith('doc:') ? docList.find((d) => `doc:${d.id}` === dsKey) : undefined
  const docItems: RagItem[] = docSel?.meta?.rag_eval_dataset?.items ?? []
  const items: RagItem[] = dsKey === 'custom' ? custom ?? [] : docSel ? docItems : RAG_DATASETS.find((d) => d.key === dsKey)?.items ?? []
  const meta = RAG_DATASETS.find((d) => d.key === dsKey)
  const label = docSel ? docSel.filename : dsKey === 'custom' ? customName : meta?.label
  // newest upload is selected by default, so whatever you upload shows up here ready to test
  useEffect(() => { if (!dsKey && !docs.loading) { let want = ''; try { want = sessionStorage.getItem('rageval_doc') || ''; sessionStorage.removeItem('rageval_doc') } catch { /* private mode */ } setDsKey(want && docList.some((d) => d.id === want) ? `doc:${want}` : docList.length ? `doc:${docList[0].id}` : RAG_DATASETS[0].key) } }, [dsKey, docs.loading, docList.length]) // eslint-disable-line react-hooks/exhaustive-deps
  const names = (docs.data ?? []).map((d: any) => d.filename as string)
  const dupes = names.filter((n: string, i: number) => names.indexOf(n) !== i)

  const loadFile = async (f: File | undefined) => {
    if (!f) return
    try {
      const data = JSON.parse(await f.text())
      if (!Array.isArray(data) || !data.every((x) => x && typeof x.question === 'string' && typeof x.id === 'string')) throw new Error('Expected a JSON list of {id, question, facts, answerable}')
      setCustom(data); setCustomName(f.name); setDsKey('custom'); setErr('')
    } catch (e: any) { setErr(`Could not read the file: ${e.message}`) }
  }

  const generate = async (): Promise<RagItem[] | null> => {
    if (!docSel) return null
    setGenerating(true); setErr('')
    try {
      const res: any = await api.post('/rag-eval/generate', { document_id: docSel.id, n: genN, unanswerable: 3 })
      void docs.reload(true)
      return res?.dataset?.items ?? null
    } catch (e: any) { setErr(e?.message ?? String(e)); return null } finally { setGenerating(false) }
  }

  // First choice: the questions already written inside the PDF ("Q1. ..."). Returns null when there are none.
  const pdfMsg = useRef('')
  const fromPdf = async (): Promise<RagItem[] | null> => {
    if (!docSel) return null
    pdfMsg.current = ''
    setGenerating(true); setErr('')
    try {
      const res: any = await api.post('/rag-eval/from-document', { document_id: docSel.id })
      void docs.reload(true)
      return res?.dataset?.items ?? null
    } catch (e: any) { pdfMsg.current = e?.message ?? String(e); return null } finally { setGenerating(false) }
  }

  const run = async () => {
    if (running || generating) return
    setErr('')
    let list = items
    if (docSel && !list.length) { let made = await fromPdf()
      if (!made?.length) { made = await generate(); if (made?.length) setErr(`Is PDF mein 'Q1. …' jaise sawal nahi mile, isliye sawal AI ne banaye (IDs a01, a02…). Server ka jawab: ${pdfMsg.current || '-'}`) }
      if (!made?.length) return; list = made }
    if (!list.length) return
    setRunning(true); setRows([]); setChecks([]); setSel(null); setSaved(''); setProgress(0)
    const out: Row[] = []
    const started = Date.now()
    try {
      for (const it of list) {
        const t0 = performance.now()
        // Search runs over every document in the org, so when one document is selected we fetch extra and keep only that document's chunks.
        const res: any = await api.get('/documents/search', { q: it.question, top_k: docSel ? Math.min(20, k * 4) : k, ...(rewrite ? { rewrite: 'true' } : {}), ...(reranker ? { reranker } : {}) })
        const took = Math.round(performance.now() - t0)
        const hits: any[] = (docSel ? (res?.results ?? []).filter((h: any) => h.document_id === docSel.id) : res?.results ?? []).slice(0, k)
        const facts = it.facts ?? []
        const chunks = hits.map((h) => ({ score: h.score, text: h.text as string, ok: it.answerable && relevant(h.text, facts) }))
        out.push({ id: it.id, question: it.question, answerable: it.answerable, m: it.answerable && facts.length ? metrics(chunks.map((c) => c.text), facts, k) : null, top: hits[0]?.score ?? null, ms: took, chunks })
        setRows([...out]); setProgress(out.length)
      }
      await save(out, Date.now() - started)
    } catch (e: any) { setErr(e?.message ?? String(e)) } finally { setRunning(false) }
  }

  const fullNote = [rewrite ? 'rewrite' : '', reranker ? `rerank=${reranker}` : '', note.trim()].filter(Boolean).join(' ')
  const save = async (rs: Row[], ms: number) => {
    try {
      const tid = `rag-ui-${Date.now().toString(36)}`
      const ans = rs.filter((r) => r.m)
      const summary = { hit_rate: mean(ans.map((r) => r.m!.hit)), recall: mean(ans.map((r) => r.m!.recall)), mrr: mean(ans.map((r) => r.m!.mrr)), ndcg: mean(ans.map((r) => r.m!.ndcg)), precision: mean(ans.map((r) => r.m!.precision)), k, questions: rs.length }
      const now = new Date().toISOString()
      const spans: any[] = [{ trace_id: tid, span_id: 'root', project: 'rag-eval', name: `rag eval (UI): ${label} | k=${k} | q=${rs.length} | hit=${(summary.hit_rate ?? 0).toFixed(3)} recall=${(summary.recall ?? 0).toFixed(3)} mrr=${(summary.mrr ?? 0).toFixed(3)} ndcg=${(summary.ndcg ?? 0).toFixed(3)}${` | set=${fingerprint(rs)}`}${fullNote ? ` | note: ${fullNote.slice(0, 60)}` : ''}`, kind: 'chain', input: `k=${k}`, output: JSON.stringify(summary, null, 1), duration_ms: ms, started_at: now, tags: ['rag-eval', 'ui'], metadata: summary }]
      rs.slice(0, 190).forEach((r) => spans.push({ trace_id: tid, span_id: r.id.replace(/[^A-Za-z0-9_.:-]/g, '_').slice(0, 60), parent_id: 'root', project: 'rag-eval', name: r.question.slice(0, 190), kind: 'retriever', input: r.question, output: r.chunks.map((c) => `${c.ok ? '✓' : '✗'} ${c.score} ${c.text.slice(0, 160)}`).join('\n'), started_at: now, tags: [r.answerable ? 'answerable' : 'unanswerable'], metadata: { retrieval: r.m, top_score: r.top } }))
      await api.post('/traces/ingest', { spans })
      setSaved(tid); void hist.reload(true)
    } catch { /* saving is optional */ }
  }

  // Answer check: ask the real question through the Ask endpoint, then grade the reply with the same facts (no extra judge model).
  const checkAnswers = async () => {
    setChecking(true); setChecks([]); setErr('')
    const out: any[] = []
    try {
      for (const r of rows) {
        const it = items.find((x) => x.id === r.id)
        const res: any = await api.post('/documents/ask', { question: r.question, top_k: k, document_id: docSel?.id ?? null })
        const cited = (res?.sources ?? []).filter((s: any) => (res.cited ?? []).includes(s.n))
        const citedOk = r.answerable && it?.facts?.length ? cited.some((s: any) => relevant(s.text, it.facts!)) : null
        out.push({ id: r.id, question: r.question, answerable: r.answerable, abstained: !!res?.abstained, answer: res?.answer ?? '', citedOk, cost: Number(res?.actual_cost ?? 0), escalated: !!res?.cascade?.escalated })
        setChecks([...out])
      }
    } catch (e: any) { setErr(e?.message ?? String(e)) } finally { setChecking(false) }
  }
  const runTune = async () => {
    if (!docSel) return
    setTuning(true); setErr(''); setTune(null)
    try { setTune(await api.post('/rag-eval/tune', { document_id: docSel.id, k })) } catch (e: any) { setErr(e?.message ?? String(e)) } finally { setTuning(false) }
  }
  const ansChecks = checks.filter((c) => c.answerable), refChecks = checks.filter((c) => !c.answerable)
  const answerRate = ansChecks.length ? ansChecks.filter((c) => !c.abstained).length / ansChecks.length : null
  const citedRate = ansChecks.filter((c) => !c.abstained).length ? ansChecks.filter((c) => c.citedOk).length / ansChecks.filter((c) => !c.abstained).length : null
  const refusalRate = refChecks.length ? refChecks.filter((c) => c.abstained).length / refChecks.length : null
  const ans = rows.filter((r) => r.m)
  const unans = rows.filter((r) => !r.answerable)
  const S = {
    hit: mean(ans.map((r) => r.m!.hit)), recall: mean(ans.map((r) => r.m!.recall)), mrr: mean(ans.map((r) => r.m!.mrr)),
    ndcg: mean(ans.map((r) => r.m!.ndcg)), prec: mean(ans.map((r) => r.m!.precision)),
  }
  const picked = rows.find((r) => r.id === sel)

  return <Page title="RAG Eval" sub="Checks how well document search finds the right passage. It asks every question below, looks at the chunks that come back and marks each one right (✓) or wrong (✗).">
    <div className="grid" style={{ gridTemplateColumns: 'minmax(0,1fr) minmax(0,1.8fr)', alignItems: 'start' }}>
      <div className="stack">
        <Card title="1. Documents in Knowledge">
          <Loading error={docs.error} loading={docs.loading} />
          <div className="stack">
            {(docs.data ?? []).length === 0 && !docs.loading && <Notice kind="warn">No documents yet. Upload a PDF in Knowledge &amp; Marketplace first.</Notice>}
            {(docs.data ?? []).map((d: any) => <div key={d.id} className="small">{d.filename} <span className="muted">· {d.chunks} chunks</span></div>)}
            {dupes.length > 0 && <Notice kind="warn">{[...new Set(dupes)].join(', ')} is uploaded more than once. Delete the extra copy, or the same chunk is counted twice.</Notice>}
            <div><button onClick={() => void docs.reload(true)}>Refresh list</button></div>
          </div>
        </Card>
        <Card title="2. Questions">
          <div className="stack">
            <Field label="Question set">
              <select value={dsKey} onChange={(e) => setDsKey(e.target.value)} disabled={running || generating}>
                {docList.length > 0 && <optgroup label="Your uploaded documents (questions are written automatically)">
                  {docList.map((d: any) => <option key={d.id} value={`doc:${d.id}`}>{d.filename} - {d.meta?.rag_eval_dataset?.items?.length ? `${d.meta.rag_eval_dataset.items.length} questions` : 'questions not generated yet'}</option>)}
                </optgroup>}
                <optgroup label="Ready-made question sets">
                  {RAG_DATASETS.map((d) => <option key={d.key} value={d.key}>{d.label}</option>)}
                  {custom && <option value="custom">Your file: {customName} - {custom.length} questions</option>}
                </optgroup>
              </select>
            </Field>
            {meta && <div className="small muted">{meta.hint}</div>}
            {docSel && !docItems.length && <Notice kind="info">No questions for this document yet. Pressing the button asks your model to write them from the document&apos;s own text (about 10-30 seconds, uses a little of your model quota), then runs the check.</Notice>}
            {docSel && docItems.length > 0 && <div className="small muted">Questions were written automatically by {docSel.meta.rag_eval_dataset.model ?? 'a model'}, so they are usually easier than hand-written ones and can flatter the score.</div>}
            {docSel && <Field label="Questions to write" hint="Used when generating."><select value={genN} onChange={(e) => setGenN(Number(e.target.value))} disabled={running || generating}>{[6, 10, 15, 20].map((n) => <option key={n} value={n}>{n}</option>)}</select></Field>}
            <div className="row">
              <input ref={fileRef} type="file" accept="application/json,.json" style={{ display: 'none' }} onChange={(e) => void loadFile(e.target.files?.[0])} />
              <button onClick={() => fileRef.current?.click()} disabled={running}>Use my own JSON file</button>
            </div>
            <Field label="Chunks to look at (k)" hint="Search returns this many chunks per question."><select value={k} onChange={(e) => setK(Number(e.target.value))} disabled={running}>{[3, 5, 8].map((n) => <option key={n} value={n}>{n}</option>)}</select></Field>
            <Field label="Query rewrite" hint="Asks the model to rewrite each question before searching (1 extra model call per question)."><select value={rewrite ? 'on' : 'off'} onChange={(e) => setRewrite(e.target.value === 'on')} disabled={running}><option value="off">off</option><option value="on">on</option></select></Field>
            <Field label="Reranker" hint="Second pass that re-orders the chunks. 'llm' uses your model (1 call per question)."><select value={reranker} onChange={(e) => setReranker(e.target.value)} disabled={running}><option value="">server default</option><option value="none">none</option><option value="heuristic">heuristic (free)</option><option value="llm">llm (Groq / your model)</option></select></Field>
            <Field label="Run note (optional)" hint="Shown in Earlier runs, e.g. 'gemini embeddings' or 'before chunker fix'."><input value={note} onChange={(e) => setNote(e.target.value)} disabled={running} placeholder="what is different in this run?" /></Field>
            {err && <Notice kind="bad">{err}</Notice>}
            <div className="row">
              <button className="primary" onClick={() => void run()} disabled={running || generating || (!items.length && !docSel)}>
                {generating ? 'Writing questions…' : running ? `Running ${progress}/${items.length}…` : docSel && !docItems.length ? 'Generate questions & run' : `Run on ${items.length} questions`}</button>
              {docSel && docItems.length > 0 && <button disabled={running || generating} onClick={async () => { if (!window.confirm('This replaces the current questions. Runs made with the old questions cannot be compared fairly with new ones. Continue?')) return; const r = await fromPdf(); if (!r?.length) setErr(`PDF ke sawal nahi mile. Server ka jawab: ${pdfMsg.current || 'koi jawab nahi (backend restart / rag_eval_api.py replace kiya?)'}`) }}>Use the PDF's own questions</button>}
              {docSel && docItems.length > 0 && <button disabled={running || generating} onClick={() => { if (window.confirm('This writes a NEW set of questions. Runs made with the old questions cannot be compared fairly with new ones. Continue?')) void generate() }}>Write new questions (AI)</button>}
            </div>
            <div className="small muted">Free: no AI model is called, only search. Answer quality, citations and the &quot;I don&apos;t know&quot; check need a model and run from the terminal script (scripts/run_rag_eval.py).</div>
          </div>
        </Card>
      </div>

      <div className="stack">
        {rows.length === 0
          ? <Card><div className="muted">Pick a question set and press Run. Results appear here as each question finishes.</div></Card>
          : <Card title="Result" actions={saved ? <span className="small muted">saved to Traces (rag-eval)</span> : undefined}>
            <div className="stack">
              <div className="grid g4">
                <Stat label="Found it (Hit)" value={pct(S.hit)} note="right chunk in the top results" />
                <Stat label="Recall" value={pct(S.recall)} note="share of needed facts found" />
                <Stat label="MRR" value={num(S.mrr)} note="1.00 = right chunk is first" />
                <Stat label="nDCG" value={num(S.ndcg)} note="ranking quality, 1.00 best" />
              </div>
              <div className="small muted">Search speed: avg {Math.round(mean(rows.map((r) => r.ms ?? 0)) ?? 0)} ms, slowest {Math.max(0, ...rows.map((r) => r.ms ?? 0))} ms per question · question set {fingerprint(rows)}</div>
              <div className="small muted">Counted over {ans.length} answerable questions · precision {pct(S.prec)} (other chunks are normally filler, so this is low by design).</div>
              <Table rows={rows} empty="" onRow={(r: any) => setSel(r.id)} cols={[
                { h: 'ID', r: (r: any) => r.id },
                { h: 'Question', r: (r: any) => <span className="small">{r.question}</span> },
                { h: 'Right chunk?', r: (r: any) => r.m ? <Badge v={r.m.hit ? 'ok' : 'failed'} /> : <span className="small muted">no answer expected</span> },
                { h: 'Facts', r: (r: any) => r.m ? `${r.m.found}/${r.m.total}` : '' },
                { h: 'MRR', r: (r: any) => r.m ? r.m.mrr.toFixed(2) : '' },
                { h: 'Top score', r: (r: any) => r.top == null ? 'no result' : r.top.toFixed(3) },
              ]} />
              {unans.length > 0 && <Notice kind="info">Questions with no answer in the document ({unans.length}): ideally search finds nothing strong. Check their top score; a high score means the search is confidently returning something unrelated, which a model could turn into a made-up answer.</Notice>}
            </div>
          </Card>}
        {docSel && docItems.length > 0 && <Card title="Find the best chunk size (free)">
          <div className="small muted" style={{ marginBottom: 8 }}>Re-chunks this document at several sizes and checks, with the same questions, which setting finds the right passage best. No model call and nothing is changed. It uses keyword (BM25) search only, so use it to compare settings with each other, not with the live score.</div>
          <button disabled={tuning || running} onClick={() => void runTune()}>{tuning ? 'Testing sizes…' : tune ? 'Run again' : 'Find best chunk size'}</button>
          {tune && <>
            <Notice kind="info">Best: chunk size {tune.best.chunk_size}, reranker {tune.best.reranker} (hit {pct(tune.best.hit)}, MRR {num(tune.best.mrr)}) - {tune.verdict}. To use another size, change the chunk size in the upload code and re-upload the document.</Notice>
            <Table rows={tune.results.map((r: any, i: number) => ({ ...r, id: String(i) }))} empty="" cols={[
              { h: 'Chunk size', r: (r: any) => <span>{r.chunk_size}{r.current ? ' (today)' : ''}</span> }, { h: 'Reranker', r: (r: any) => r.reranker },
              { h: 'Chunks', r: (r: any) => r.chunks }, { h: 'Hit', r: (r: any) => pct(r.hit) }, { h: 'Recall', r: (r: any) => pct(r.recall) }, { h: 'MRR', r: (r: any) => num(r.mrr) }]} />
          </>}
        </Card>}
        {rows.length > 0 && !running && <Card title="Answer check (optional)">
          <div className="small muted" style={{ marginBottom: 8 }}>Search can be right and the final answer still wrong. This asks every question through "Ask documents" (one model call each) and checks: did it answer, did it cite the right chunk, and did it refuse the questions that are not in the document.</div>
          <button disabled={checking} onClick={() => void checkAnswers()}>{checking ? `Checking ${checks.length}/${rows.length}…` : checks.length ? 'Check answers again' : 'Also check answers'}</button>
          {checks.length > 0 && <>
            <div className="grid" style={{ gridTemplateColumns: 'repeat(4, minmax(0,1fr))', marginTop: 10 }}>
              <Stat label="Answered" value={answerRate == null ? '-' : pct(answerRate)} note="answerable questions that got an answer" />
              <Stat label="Cited right chunk" value={citedRate == null ? '-' : pct(citedRate)} note="cited source holds the expected fact" />
              <Stat label="Refused correctly" value={refusalRate == null ? '-' : pct(refusalRate)} note="not-in-document questions refused" />
              <Stat label="Cost" value={`$${checks.reduce((s, c) => s + c.cost, 0).toFixed(4)}`} note={`${checks.filter((c) => c.escalated).length} escalated to a bigger model`} />
            </div>
            <Table rows={checks} empty="" cols={[
              { h: 'ID', r: (r: any) => r.id },
              { h: 'Question', r: (r: any) => <span className="small">{r.question}</span> },
              { h: 'Expected', r: (r: any) => r.answerable ? 'answer' : 'refuse' },
              { h: 'Model did', r: (r: any) => <Badge v={r.abstained ? 'refused' : 'answered'} /> },
              { h: 'Cited right chunk?', r: (r: any) => r.citedOk == null ? '' : <Badge v={r.citedOk ? 'ok' : 'failed'} /> },
              { h: 'Verdict', r: (r: any) => { const good = r.answerable ? !r.abstained && r.citedOk !== false : r.abstained; return <Badge v={good ? 'ok' : 'failed'} /> } },
            ]} />
          </>}
        </Card>}
        {picked && <Card title={`${picked.id}: ${picked.question}`}>
          <div className="stack">
            {picked.chunks.length === 0 && <div className="muted">Search returned nothing for this question.</div>}
            {picked.chunks.map((c, i) => <div key={i} className="small" style={{ borderLeft: `3px solid ${c.ok ? '#22c55e' : 'rgba(127,127,127,.4)'}`, paddingLeft: 8 }}>
              <b>{picked.answerable ? (c.ok ? '✓ right chunk' : '✗ not needed') : 'returned'}</b> · rank {i + 1} · score {c.score}<div className="muted">{c.text.slice(0, 380)}{c.text.length > 380 ? '…' : ''}</div></div>)}
          </div>
        </Card>}
        <Card title="Earlier runs">
          <Loading error={hist.error} loading={false} />
          <div className="small muted" style={{ marginBottom: 6 }}>Tick two runs to compare them (first ticked = before, second = after).</div>
          <Table rows={hist.data?.map((t: any) => ({ ...t, id: t.trace_id, p: parseRun(t.name) }))} empty="No runs saved yet." cols={[
            { h: '', r: (r: any) => r.p ? <input type="checkbox" checked={cmp.includes(r.id)} onChange={() => setCmp((c) => c.includes(r.id) ? c.filter((x) => x !== r.id) : [...c, r.id].slice(-2))} /> : null },
            { h: 'Run', r: (r: any) => <span className="small">{r.p ? `${r.p.label} · k=${r.p.k}${r.p.note ? ` · ${r.p.note}` : ''}` : r.name}</span> },
            { h: 'Hit', r: (r: any) => r.p ? pct(r.p.hit) : '' }, { h: 'Recall', r: (r: any) => r.p ? pct(r.p.recall) : '' },
            { h: 'MRR', r: (r: any) => r.p ? r.p.mrr.toFixed(2) : '' }, { h: 'nDCG', r: (r: any) => r.p ? r.p.ndcg.toFixed(2) : '' },
            { h: 'When', r: (r: any) => fmt.dt(r.started_at) }]} />
        </Card>
        {cmpRuns.length === 2 && <Card title="Compare: before → after">
          <div className="small muted" style={{ marginBottom: 6 }}>Before: {cmpRuns[0].p.label} · k={cmpRuns[0].p.k}{cmpRuns[0].p.note ? ` · ${cmpRuns[0].p.note}` : ''}<br />After: {cmpRuns[1].p.label} · k={cmpRuns[1].p.k}{cmpRuns[1].p.note ? ` · ${cmpRuns[1].p.note}` : ''}</div>
          <Table rows={(['hit', 'recall', 'mrr', 'ndcg'] as const).map((m) => ({ id: m, m, a: cmpRuns[0].p[m], b: cmpRuns[1].p[m] }))} cols={[
            { h: 'Metric', r: (r: any) => ({ hit: 'Found it (Hit)', recall: 'Recall', mrr: 'MRR', ndcg: 'nDCG' } as any)[r.m] },
            { h: 'Before', r: (r: any) => r.a.toFixed(3) }, { h: 'After', r: (r: any) => r.b.toFixed(3) },
            { h: 'Change', r: (r: any) => { const d = r.b - r.a; return <b style={{ color: Math.abs(d) < 0.0005 ? undefined : d > 0 ? '#22c55e' : '#ef4444' }}>{d > 0 ? '+' : ''}{d.toFixed(3)} {Math.abs(d) < 0.0005 ? '(same)' : d > 0 ? '▲ better' : '▼ worse'}</b> } }]} />
          {(() => {
            const [x, y] = [cmpRuns[0].p, cmpRuns[1].p]
            if (x.set && y.set) return x.set === y.set ? <div className="small muted">Same question set ({x.set}), so this is a fair comparison.</div> : <Notice kind="warn">The question sets are different ({x.set} vs {y.set}), so this comparison is not fair. Run both on the same questions.</Notice>
            return <Notice kind="warn">One of these runs was saved before question-set tracking existed, so fairness cannot be checked. New runs show it.</Notice>
          })()}
        </Card>}
      </div>
    </div>
  </Page>
}