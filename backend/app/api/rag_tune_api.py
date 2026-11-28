"""RAG tuning: which chunk size (and reranker on/off) finds the right passage best for THIS document?

Runs entirely in memory on the document's own text and its stored evaluation questions (Document.meta["rag_eval_dataset"]): the text is
re-chunked at several sizes and searched with BM25, with and without the heuristic reranker. No LLM call, no embeddings call, nothing is
written, so it is free and fast.

Honest scope: BM25 only (embeddings are not recomputed per size), so absolute numbers are lower than the live hybrid search shows. Use it to
compare settings with each other, then confirm the winner in RAG Eval (re-upload the document after changing the chunk size)."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..database import session_scope
from ..models import User
from ..models_platform import Document
from ..security import require
from ..tools import rerank, retrieval

router = APIRouter(prefix="/api/v1", tags=["rag-tune"])
SIZES = (60, 90, 120, 180, 260)
CURRENT_SIZE = 120  # what upload uses today (intelligence_api: retrieval.chunk_text(text, 120, 20))
CANDIDATES = 30


class TuneIn(BaseModel):
    document_id: str = Field(min_length=1, max_length=64)
    k: int = Field(default=5, ge=1, le=10)


def _squeeze(s: str) -> str:
    return "".join((s or "").lower().split())


def _has_any(text: str, alts: list[str]) -> bool:
    t = _squeeze(text)
    return any(_squeeze(a) in t for a in alts)


def evaluate(text: str, filename: str, items: list[dict], k: int, size: int, use_rerank: bool) -> dict:
    chunks = retrieval.chunk_text(text, size, max(10, size // 6), title=filename)
    hits = mrr = recall = 0.0
    n = 0
    for it in items:
        facts = it.get("facts") or []
        if not it.get("answerable") or not facts:
            continue
        order = [i for i, _ in retrieval.bm25_rank(it["question"], chunks, k=max(k, CANDIDATES))]
        cand = [chunks[i] for i in order[:max(k, CANDIDATES)]]
        if use_rerank and cand:
            sc = rerank.rerank(it["question"], cand)
            cand = [c for _, c in sorted(zip(sc, cand), key=lambda x: -x[0])]
        top = cand[:k]
        rel = [any(_has_any(c, f) for f in facts) for c in top]
        first = rel.index(True) + 1 if any(rel) else 0
        hits += 1 if any(rel) else 0
        mrr += 1 / first if first else 0
        recall += sum(any(_has_any(c, f) for c in top) for f in facts) / len(facts)
        n += 1
    if not n:
        return {"questions": 0}
    return {"chunk_size": size, "reranker": "heuristic" if use_rerank else "none", "chunks": len(chunks), "questions": n,
            "hit": round(hits / n, 3), "mrr": round(mrr / n, 3), "recall": round(recall / n, 3), "current": size == CURRENT_SIZE and not use_rerank}


@router.post("/rag-eval/tune")
def tune(body: TuneIn, user: User = Depends(require("document.write"))) -> dict:
    org = user.organization_id
    with session_scope(org) as db:
        doc = db.get(Document, body.document_id)
        if doc is None or doc.organization_id != org:
            raise HTTPException(status_code=404, detail="document not found")
        filename, text = doc.filename, doc.text or ""
        items = list(((doc.meta or {}).get("rag_eval_dataset") or {}).get("items") or [])
    if not items:
        raise HTTPException(status_code=422, detail="this document has no evaluation questions yet: run RAG Eval on it once first")
    if not text:
        raise HTTPException(status_code=422, detail="this document has no stored text")
    results = [r for size in SIZES for use_rerank in (False, True) if (r := evaluate(text, filename, items, body.k, size, use_rerank)).get("questions")]
    if not results:
        raise HTTPException(status_code=422, detail="the stored questions have no expected facts to score against")
    ranked = sorted(results, key=lambda r: (-r["mrr"], -r["hit"], -r["recall"]))
    best, current = ranked[0], next((r for r in results if r["current"]), None)
    verdict = "same as today" if current and (best["mrr"], best["hit"]) == (current["mrr"], current["hit"]) else "better than today" if current else "n/a"
    return {"k": body.k, "results": ranked, "best": best, "current": current, "verdict": verdict, "scope": "BM25 only, in memory: compare settings with each other, not with the live hybrid score"}