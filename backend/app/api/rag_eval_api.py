"""Auto-generate a RAG evaluation question set for ANY uploaded document, using the platform's own model gateway.

The questions are written by an LLM from the document's own chunks; every label is checked by code (see evaluation/rag_eval.py).
The dataset is stored on the document itself (Document.meta["rag_eval_dataset"]), so no migration is needed and it disappears with the document.
Calls go through the gateway like any other LLM call: they use the org's enabled models, count towards budgets and show in LLM calls (purpose "rag-eval")."""
import re

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..database import db_lock, session_scope
from ..evaluation import rag_eval
from ..models import User, now_utc
from ..models_platform import Document, DocumentChunk
from ..orchestration.gateway import CallContext, call_llm
from ..security import require

router = APIRouter(prefix="/api/v1", tags=["rag-eval"])

META_KEY = "rag_eval_dataset"


class GenerateIn(BaseModel):
    document_id: str = Field(min_length=1, max_length=64)
    n: int = Field(default=10, ge=3, le=20)
    unanswerable: int = Field(default=3, ge=0, le=5)


_Q_START = re.compile(r"(?:^|(?<=\s))(?:Q|Question|Ques)\s?\.?\s?(\d{1,3})\s*[.:)\-\u2013\u2014]\s*(?=\S)", re.I)
_LABEL = re.compile(r"(?i)^\s*(english answer|interview answer.*|answers?|ans|jawab|uttar|hinglish( explanation| answer)?|short answer|sample answer|simple explanation|explanation)\s*[:\-\u2013\u2014]?\s*(?=\S|$)")
_PAGE = re.compile(r"(?im)^\s*\[?page\s*\d+\]?\s*$|\[page\s*\d+\]")
_QLINE_PREFIX = re.compile(r"^\s*(?:(?:Q|Question|Ques)\s*\d*\s*[.:)\-\u2013\u2014]?\s*|\d{1,3}\s*[.):\-\u2013\u2014]\s*|[\u2022*\-]\s+)", re.I)


def _finish(items: list, qid: str, question: str, rest: str, squeezed_chunks: list[str], seen: set) -> None:
    question = " ".join(question.split())
    lines = [ln.strip() for ln in rest.splitlines() if ln.strip()]
    while lines and _LABEL.fullmatch(lines[0]):
        lines.pop(0)  # a line that is only a label such as "English Answer"
    body = _LABEL.sub("", " ".join(lines), count=1).strip()
    words = body.split()[:9]
    snippet = " ".join(words)
    if len(question) < 8 or len(words) < 4 or qid in seen or not any(rag_eval.squeeze(snippet) in c for c in squeezed_chunks):
        return
    seen.add(qid)
    items.append({"id": qid, "question": question, "answerable": True, "facts": [[snippet]], "auto": False, "source": "pdf"})


def extract_pdf_questions(text: str, chunks: list[str], limit: int = 40) -> list[dict]:
    """Use the questions the document ALREADY contains instead of asking a model to invent new ones.
    Pass 1: numbered labels ("Q1.", "Q2)", "Question 3:").  Pass 2 (if pass 1 finds nothing): any line that is a question
    (ends with '?'), optionally prefixed "1." / "Q:" / bullet.  Works for English and Hinglish and with or without line breaks.
    The expected fact is the first words of the answer after the question; kept only if it sits inside a single chunk."""
    text = _PAGE.sub("\n", (text or "").replace("\r", ""))
    squeezed_chunks = [rag_eval.squeeze(c) for c in chunks]
    items: list[dict] = []
    seen: set = set()
    marks = list(_Q_START.finditer(text))
    for idx, m in enumerate(marks):
        seg = text[m.end(): marks[idx + 1].start() if idx + 1 < len(marks) else len(text)]
        nl, q_end = seg.find("\n"), seg.find("?")
        if 0 <= q_end <= 220 and (nl < 0 or q_end < nl + 1 or nl > 220):
            question, rest = seg[: q_end + 1], seg[q_end + 1:]
        elif 0 <= nl <= 220:
            question, rest = seg[:nl], seg[nl:]
        else:
            continue
        _finish(items, f"q{m.group(1).zfill(2)}", question, rest, squeezed_chunks, seen)
        if len(items) >= limit:
            return items
    if items:
        return items
    # pass 2: question lines ending with '?'
    lines = text.splitlines()
    starts = [i for i, ln in enumerate(lines) if ln.strip().endswith("?") and 12 <= len(ln.strip()) <= 220]
    for n, i in enumerate(starts, 1):
        end = starts[n] if n < len(starts) else len(lines)
        _finish(items, f"q{n:02d}", _QLINE_PREFIX.sub("", lines[i].strip(), count=1), "\n".join(lines[i + 1:end]), squeezed_chunks, seen)
        if len(items) >= limit:
            break
    return items


@router.post("/rag-eval/from-document")
def from_document(body: GenerateIn, user: User = Depends(require("document.write"))) -> dict:
    org = user.organization_id
    with session_scope(org) as db:
        doc = db.get(Document, body.document_id)
        if doc is None or doc.organization_id != org:
            raise HTTPException(status_code=404, detail="document not found")
        filename, text = doc.filename, doc.text or ""
        chunks = [c.text for c in db.scalars(select(DocumentChunk).where(DocumentChunk.document_id == doc.id, DocumentChunk.organization_id == org).order_by(DocumentChunk.position))]
    items = extract_pdf_questions(text, chunks)
    if not items:
        qlines = [" ".join(ln.split())[:100] for ln in text.splitlines() if "?" in ln][:3]
        raise HTTPException(status_code=422, detail=f"no questions found in this document (text length {len(text)}, starts: {' '.join(text[:150].split())!r}, lines with '?': {qlines})")
    dataset = {"items": items, "generated_at": now_utc().isoformat(), "model": None, "auto": False, "source": "pdf-questions"}
    with db_lock, session_scope(org) as db:
        doc = db.get(Document, body.document_id)
        if doc is not None:
            meta = dict(doc.meta or {})
            meta[META_KEY] = dataset
            doc.meta = meta
    return {"document_id": body.document_id, "filename": filename, "dataset": dataset, "answerable": len(items), "unanswerable": 0}


@router.post("/rag-eval/generate")
def generate(body: GenerateIn, user: User = Depends(require("document.write"))) -> dict:
    org = user.organization_id
    with session_scope(org) as db:  # read first and release the connection: the LLM calls below can take a while
        doc = db.get(Document, body.document_id)
        if doc is None or doc.organization_id != org:
            raise HTTPException(status_code=404, detail="document not found")
        filename = doc.filename
        chunks = [c.text for c in db.scalars(select(DocumentChunk).where(DocumentChunk.document_id == doc.id, DocumentChunk.organization_id == org).order_by(DocumentChunk.position))]
    if not chunks:
        raise HTTPException(status_code=422, detail="this document has no chunks yet")

    model_used: dict = {}

    def ask(prompt: str) -> str:
        res = call_llm(CallContext(org_id=org, user_id=user.id, purpose="rag-eval", agent_role="reviewer", use_cache=False), role="reviewer",
                       instructions="Follow the format in the prompt exactly and reply with JSON only.", prompt=prompt, max_tokens=700)
        model_used["name"] = getattr(res.model, "model_name", None)
        return res.response.text

    try:
        out = rag_eval.generate_dataset(chunks, body.n, body.unanswerable, ask)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"could not generate questions: {exc}") from exc

    dataset = {"items": out["items"], "generated_at": now_utc().isoformat(), "model": model_used.get("name"), "auto": True}
    with db_lock, session_scope(org) as db:
        doc = db.get(Document, body.document_id)
        if doc is not None:
            meta = dict(doc.meta or {})
            meta[META_KEY] = dataset
            doc.meta = meta  # new dict so the JSON column change is detected
    return {"document_id": body.document_id, "filename": filename, "dataset": dataset, "answerable": out["answerable"], "unanswerable": out["unanswerable"],
            "skipped": out["skipped"], "errors": out["errors"][:3]}