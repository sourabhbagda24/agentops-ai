"""External trace ingestion and browsing (LangSmith-style): any app can send spans here, with a user token or an X-API-Key.

Secrets are redacted before storage, text is truncated, ingestion is idempotent per (trace_id, span_id) so SDK retries are safe,
and cost is computed from the organisation's own model prices (never guessed: unpriced models stay NULL).
"""
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from ..database import get_db
from ..guardrails import redaction
from ..models import User, now_utc
from ..models_platform import ModelConfig, TraceFeedback, TraceSpan
from ..security import get_current_user, require

router = APIRouter(prefix="/api/v1", tags=["traces"])

MAX_TEXT = 20000
ID_PATTERN = r"^[A-Za-z0-9_.:-]{1,64}$"


class SpanIn(BaseModel):
    trace_id: str = Field(pattern=ID_PATTERN)
    span_id: str = Field(pattern=ID_PATTERN)
    parent_id: str | None = Field(default=None, pattern=ID_PATTERN)
    project: str = Field(default="default", min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=200)
    kind: Literal["chain", "llm", "tool", "retriever"] = "chain"
    status: Literal["ok", "error"] = "ok"
    input: str = Field(default="", max_length=200_000)
    output: str = Field(default="", max_length=200_000)
    error: str | None = Field(default=None, max_length=20_000)
    provider: str | None = Field(default=None, max_length=40)
    model: str | None = Field(default=None, max_length=120)
    input_tokens: int = Field(default=0, ge=0, le=10_000_000)
    output_tokens: int = Field(default=0, ge=0, le=10_000_000)
    started_at: datetime | None = None
    duration_ms: float = Field(default=0.0, ge=0, le=86_400_000)
    tags: list[str] = Field(default_factory=list, max_length=20)
    metadata: dict = Field(default_factory=dict)


class IngestIn(BaseModel):
    spans: list[SpanIn] = Field(min_length=1, max_length=200)


class FeedbackIn(BaseModel):
    score: Literal[1, -1]
    comment: str = Field(default="", max_length=2000)


def _clip(text: str) -> str:
    text = redaction.redact_secrets(text or "")
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + "\n...(truncated)"


def _aware(value: datetime | None) -> datetime:
    if value is None:
        return now_utc()
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _cost(db: Session, org_id: str, cache: dict, provider: str | None, model: str | None, tin: int, tout: int) -> float | None:
    if not model:
        return None
    key = (provider or "", model)
    if key not in cache:
        stmt = select(ModelConfig).where(ModelConfig.organization_id == org_id, ModelConfig.model_name == model)
        if provider:
            stmt = stmt.where(ModelConfig.provider == provider)
        cache[key] = db.scalars(stmt.limit(1)).first()
    cfg = cache[key]
    if cfg is None or cfg.price_in_per_1m is None or cfg.price_out_per_1m is None:
        return None
    return round(tin * cfg.price_in_per_1m / 1e6 + tout * cfg.price_out_per_1m / 1e6, 8)


@router.post("/traces/ingest")
def ingest(payload: IngestIn, db: Session = Depends(get_db), user: User = Depends(require("trace.ingest"))) -> dict:
    org = user.organization_id
    keys = {(s.trace_id, s.span_id) for s in payload.spans}
    existing = {(t, s) for t, s in db.execute(select(TraceSpan.trace_id, TraceSpan.span_id).where(TraceSpan.organization_id == org, TraceSpan.trace_id.in_({k[0] for k in keys})))} & keys
    price_cache: dict = {}
    accepted, duplicates, seen = 0, 0, set()
    for s in payload.spans:
        k = (s.trace_id, s.span_id)
        if k in existing or k in seen:
            duplicates += 1
            continue
        seen.add(k)
        db.add(TraceSpan(
            organization_id=org, project=s.project, trace_id=s.trace_id, span_id=s.span_id, parent_id=s.parent_id, name=s.name, kind=s.kind,
            status="error" if (s.status == "error" or s.error) else "ok", input_text=_clip(s.input), output_text=_clip(s.output),
            error=_clip(s.error)[:2000] if s.error else None, provider=s.provider, model=s.model, input_tokens=s.input_tokens, output_tokens=s.output_tokens,
            cost_usd=_cost(db, org, price_cache, s.provider, s.model, s.input_tokens, s.output_tokens), started_at=_aware(s.started_at),
            duration_ms=s.duration_ms, tags=[t[:40] for t in s.tags], meta=redaction.redact_obj(s.metadata),
        ))
        accepted += 1
    db.commit()
    return {"accepted": accepted, "duplicates": duplicates}


@router.get("/traces/projects")
def projects(days: int = 30, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    since = now_utc() - timedelta(days=max(1, min(days, 365)))
    rows = db.execute(
        select(TraceSpan.project, func.count(func.distinct(TraceSpan.trace_id)), func.count(), func.coalesce(func.sum(TraceSpan.cost_usd), 0.0),
               func.coalesce(func.sum(TraceSpan.input_tokens + TraceSpan.output_tokens), 0), func.sum(case((TraceSpan.status == "error", 1), else_=0)))
        .where(TraceSpan.organization_id == user.organization_id, TraceSpan.started_at >= since).group_by(TraceSpan.project).order_by(TraceSpan.project)
    ).all()
    return [{"project": p, "traces": t, "spans": n, "cost_usd": round(c, 6), "tokens": tok, "error_spans": e or 0} for p, t, n, c, tok, e in rows]


@router.get("/traces")
def list_traces(project: str | None = None, status: Literal["ok", "error"] | None = None, q: str | None = None, days: int = 7, limit: int = 50,
                db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    org = user.organization_id
    since = now_utc() - timedelta(days=max(1, min(days, 365)))
    base = select(TraceSpan.trace_id).where(TraceSpan.organization_id == org, TraceSpan.started_at >= since)
    if project:
        base = base.where(TraceSpan.project == project)
    if q:
        base = base.where(TraceSpan.name.contains(q, autoescape=True) | TraceSpan.input_text.contains(q, autoescape=True) | TraceSpan.output_text.contains(q, autoescape=True))
    err_sum = func.sum(case((TraceSpan.status == "error", 1), else_=0))
    stmt = (select(TraceSpan.trace_id, func.min(TraceSpan.started_at), func.max(TraceSpan.project), func.count(), func.coalesce(func.sum(TraceSpan.input_tokens + TraceSpan.output_tokens), 0),
                   func.sum(TraceSpan.cost_usd), func.max(TraceSpan.duration_ms), err_sum)
            .where(TraceSpan.organization_id == org, TraceSpan.trace_id.in_(base)).group_by(TraceSpan.trace_id))
    if status == "error":
        stmt = stmt.having(err_sum > 0)
    elif status == "ok":
        stmt = stmt.having(err_sum == 0)
    rows = db.execute(stmt.order_by(func.min(TraceSpan.started_at).desc()).limit(max(1, min(limit, 200)))).all()
    ids = [r[0] for r in rows]
    roots = {t: (n, i, o) for t, n, i, o in db.execute(select(TraceSpan.trace_id, TraceSpan.name, TraceSpan.input_text, TraceSpan.output_text)
                                                       .where(TraceSpan.organization_id == org, TraceSpan.trace_id.in_(ids), TraceSpan.parent_id.is_(None)))} if ids else {}
    fb = dict(db.execute(select(TraceFeedback.trace_id, func.sum(TraceFeedback.score)).where(TraceFeedback.organization_id == org, TraceFeedback.trace_id.in_(ids)).group_by(TraceFeedback.trace_id)).all()) if ids else {}
    out = []
    for tid, started, proj, spans, tokens, cost, dur, errs in rows:
        name, inp, outp = roots.get(tid, ("(no root span)", "", ""))
        out.append({"trace_id": tid, "project": proj, "name": name, "started_at": started, "spans": spans, "tokens": tokens, "cost_usd": None if cost is None else round(cost, 6),
                    "duration_ms": dur, "status": "error" if errs else "ok", "input_preview": inp[:160], "output_preview": outp[:160], "feedback": fb.get(tid)})
    return out


@router.get("/traces/{trace_id}")
def get_trace(trace_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    org = user.organization_id
    spans = list(db.scalars(select(TraceSpan).where(TraceSpan.organization_id == org, TraceSpan.trace_id == trace_id).order_by(TraceSpan.started_at, TraceSpan.created_at)))
    if not spans:
        raise HTTPException(status_code=404, detail="Trace not found")
    feedback = list(db.scalars(select(TraceFeedback).where(TraceFeedback.organization_id == org, TraceFeedback.trace_id == trace_id).order_by(TraceFeedback.created_at)))
    priced = [s.cost_usd for s in spans if s.cost_usd is not None]
    return {
        "trace_id": trace_id, "project": spans[0].project, "total_tokens": sum(s.input_tokens + s.output_tokens for s in spans),
        "cost_usd": round(sum(priced), 6) if priced else None, "unpriced_spans": sum(1 for s in spans if s.model and s.cost_usd is None),
        "status": "error" if any(s.status == "error" for s in spans) else "ok",
        "spans": [{"span_id": s.span_id, "parent_id": s.parent_id, "name": s.name, "kind": s.kind, "status": s.status, "input": s.input_text, "output": s.output_text, "error": s.error,
                   "provider": s.provider, "model": s.model, "input_tokens": s.input_tokens, "output_tokens": s.output_tokens, "cost_usd": s.cost_usd, "started_at": s.started_at,
                   "duration_ms": s.duration_ms, "tags": s.tags, "metadata": s.meta} for s in spans],
        "feedback": [{"score": f.score, "comment": f.comment, "created_at": f.created_at} for f in feedback],
    }


@router.post("/traces/{trace_id}/feedback", status_code=201)
def add_feedback(trace_id: str, payload: FeedbackIn, db: Session = Depends(get_db), user: User = Depends(require("feedback.write"))) -> dict:
    exists = db.scalar(select(func.count()).select_from(TraceSpan).where(TraceSpan.organization_id == user.organization_id, TraceSpan.trace_id == trace_id))
    if not exists:
        raise HTTPException(status_code=404, detail="Trace not found")
    db.add(TraceFeedback(organization_id=user.organization_id, trace_id=trace_id, score=payload.score, comment=redaction.redact_secrets(payload.comment), user_id=user.id))
    db.commit()
    return {"ok": True}