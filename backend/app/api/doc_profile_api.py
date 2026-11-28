"""Document card: after an upload, say what the document is and what to do with it.

Deterministic part (free, instant): type guess, pages, words, chunks, number of questions found inside the document.
Model part (one call, saved on the document): a short summary and three example questions.
Everything is stored in Document.meta["profile"], so no migration is needed. The type is a guess; the user can override it."""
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
from .rag_eval_api import extract_pdf_questions

router = APIRouter(prefix="/api/v1", tags=["documents"])

TYPES = {"qa": "Q&A / interview guide", "resume": "Resume / CV", "pricing": "Pricing / product sheet", "report": "Report / notes / manual",
         "scanned": "Little or no text (scanned image?)"}
_RESUME = ("experience", "education", "skills", "projects", "internship", "linkedin", "cgpa", "certification", "resume", "curriculum vitae", "github")
_PRICING = ("per user", "per month", "plan", "pricing", "price", "billing", "trial", "usd", "subscription", "discount")


def detect_type(text: str, n_questions: int) -> str:
    low = (text or "").lower()
    if len(low.strip()) < 200:
        return "scanned"
    if n_questions >= 5:
        return "qa"
    if sum(k in low for k in _RESUME) >= 4 and len(low) < 15000:
        return "resume"
    if sum(k in low for k in _PRICING) >= 4:
        return "pricing"
    return "report"


def basic_profile(text: str, chunks: list[str]) -> dict:
    pages = [int(n) for n in re.findall(r"\[page\s*(\d+)\]", text or "", re.I)]
    qs = extract_pdf_questions(text, chunks)
    kind = detect_type(text, len(qs))
    return {"type": kind, "type_label": TYPES[kind], "pages": max(pages) if pages else None, "words": len((text or "").split()),
            "chunks": len(chunks), "questions_found": len(qs), "type_source": "auto"}


def sample_text(text: str, budget: int = 6000) -> str:
    text = re.sub(r"\[page\s*\d+\]", " ", text or "", flags=re.I)
    text = " ".join(text.split())
    if len(text) <= budget:
        return text
    third = budget // 3  # start, middle and end, so a long document is not described by its cover page only
    mid = len(text) // 2
    return f"{text[:third]} ... {text[mid - third // 2: mid + third // 2]} ... {text[-third:]}"


class AnalyzeIn(BaseModel):
    type: str | None = Field(default=None, max_length=20)  # manual override, no model call


@router.post("/documents/{document_id}/analyze")
def analyze(document_id: str, body: AnalyzeIn | None = None, user: User = Depends(require("document.write"))) -> dict:
    org = user.organization_id
    with session_scope(org) as db:
        doc = db.get(Document, document_id)
        if doc is None or doc.organization_id != org:
            raise HTTPException(status_code=404, detail="document not found")
        filename, text, meta = doc.filename, doc.text or "", dict(doc.meta or {})
        chunks = [c.text for c in db.scalars(select(DocumentChunk).where(DocumentChunk.document_id == doc.id, DocumentChunk.organization_id == org).order_by(DocumentChunk.position))]

    old = meta.get("profile") or {}
    if body and body.type:
        if body.type not in TYPES:
            raise HTTPException(status_code=422, detail=f"type must be one of {sorted(TYPES)}")
        profile = {**old, "type": body.type, "type_label": TYPES[body.type], "type_source": "you"}
        return _save(org, document_id, profile)

    profile = basic_profile(text, chunks)
    if old.get("type_source") == "you":
        profile.update(type=old["type"], type_label=old["type_label"], type_source="you")
    if profile["type"] == "scanned" or not chunks:
        profile["summary"], profile["example_questions"] = None, []
        profile["note"] = "This file has almost no readable text. Scanned PDFs need OCR, which is not configured, so search and Ask will find nothing."
        return _save(org, document_id, profile)

    prompt = ("Read this document excerpt (start, middle and end of the file). Reply with JSON only: "
              '{"summary": "2-3 simple sentences on what this document is and covers", "example_questions": ["3 questions a user could ask that this document answers"]}\n'
              "Write in simple English even if the document is Hinglish. Use only the excerpt.\n\n"
              f"File name: {filename}\nExcerpt:\n{sample_text(text)}")
    try:
        res = call_llm(CallContext(org_id=org, user_id=user.id, purpose="doc-profile", agent_role="reviewer", use_cache=False), role="reviewer",
                       instructions="Follow the format in the prompt exactly and reply with JSON only.", prompt=prompt, max_tokens=500)
        data = rag_eval.parse_json_object(res.response.text) or {}
        summary = str(data.get("summary") or "").strip()
        qs = [q.strip() for q in (data.get("example_questions") or []) if isinstance(q, str) and len(q.strip()) >= 8][:3]
        profile.update(summary=summary or None, example_questions=qs, model=getattr(res.model, "model_name", None))
        if not summary:
            profile["note"] = "The model did not return a usable summary. Press Analyze again."
    except Exception as exc:
        profile.update(summary=None, example_questions=[], note=f"Summary skipped: {exc}")
    return _save(org, document_id, profile)


def _save(org: str, document_id: str, profile: dict) -> dict:
    profile["analyzed_at"] = now_utc().isoformat()
    with db_lock, session_scope(org) as db:
        doc = db.get(Document, document_id)
        if doc is not None:
            meta = dict(doc.meta or {})
            meta["profile"] = profile
            doc.meta = meta  # new dict so the JSON column change is detected
    return {"document_id": document_id, "profile": profile}