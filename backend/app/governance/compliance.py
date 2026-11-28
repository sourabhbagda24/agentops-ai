"""Retention, data deletion, audit export and lineage. These are tools to help meet policies; they do not make an
organisation compliant with any regulation on their own."""
import csv
import io
import json
from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..database import db_lock, session_scope
from ..models import ExecutionEvent, User, WorkflowExecution, now_utc
from ..models_platform import ApiKey, AuditLog, Document, DocumentChunk, ExecutionCheckpoint, ExecutionLog, Feedback, LineageRecord, LLMCall, RetentionPolicy, Span, ToolCall

TABLES = {"llm_calls": (LLMCall, "created_at"), "spans": (Span, "created_at"), "logs": (ExecutionLog, "created_at"), "audit": (AuditLog, "created_at")}


def apply_retention(db: Session, org_id: str) -> dict:
    report = {}
    for p in db.scalars(select(RetentionPolicy).where(RetentionPolicy.organization_id == org_id, RetentionPolicy.enabled.is_(True))):
        cutoff = now_utc() - timedelta(days=p.days)
        if p.data_type in TABLES:
            model, col = TABLES[p.data_type]
            res = db.execute(delete(model).where(model.organization_id == org_id, getattr(model, col) < cutoff))
            report[p.data_type] = res.rowcount
        elif p.data_type == "executions":
            ids = [e.id for e in db.scalars(select(WorkflowExecution).where(WorkflowExecution.organization_id == org_id, WorkflowExecution.created_at < cutoff))]
            report["executions"] = delete_executions(db, org_id, ids)
        elif p.data_type == "documents":
            ids = [d.id for d in db.scalars(select(Document).where(Document.organization_id == org_id, Document.created_at < cutoff))]
            report["documents"] = delete_documents(db, org_id, ids)
    db.commit()
    return report


def apply_retention_all() -> dict:
    out = {}
    with session_scope(bypass_rls=True) as db:
        orgs = {p.organization_id for p in db.scalars(select(RetentionPolicy).where(RetentionPolicy.enabled.is_(True)))}
    for org in orgs:
        with db_lock, session_scope(org) as db:
            out[org] = apply_retention(db, org)
    return out


def delete_executions(db: Session, org_id: str, ids: list[str]) -> int:
    if not ids:
        return 0
    for model in (ExecutionEvent,):
        db.execute(delete(model).where(model.execution_id.in_(ids)))
    for model in (ExecutionCheckpoint, ExecutionLog, ToolCall, Span, LLMCall, LineageRecord, Feedback):
        db.execute(delete(model).where(model.organization_id == org_id, model.execution_id.in_(ids)))
    from ..models import EvaluationResult

    db.execute(delete(EvaluationResult).where(EvaluationResult.execution_id.in_(ids)))
    return db.execute(delete(WorkflowExecution).where(WorkflowExecution.organization_id == org_id, WorkflowExecution.id.in_(ids))).rowcount


def delete_documents(db: Session, org_id: str, ids: list[str]) -> int:
    if not ids:
        return 0
    db.execute(delete(DocumentChunk).where(DocumentChunk.organization_id == org_id, DocumentChunk.document_id.in_(ids)))
    return db.execute(delete(Document).where(Document.organization_id == org_id, Document.id.in_(ids))).rowcount


def delete_user_data(db: Session, org_id: str, user_id: str) -> dict:
    """Erase a user: deactivate + anonymise the account, revoke keys, drop their feedback and documents; executions are anonymised."""
    user = db.scalar(select(User).where(User.id == user_id, User.organization_id == org_id))
    if not user:
        return {"found": False}
    user.email, user.full_name, user.password_hash, user.is_active = f"deleted-{user.id}@deleted.invalid", "", "", False
    user.token_version += 1
    revoked = db.execute(ApiKey.__table__.update().where(ApiKey.user_id == user_id).values(revoked=True)).rowcount
    fb = db.execute(delete(Feedback).where(Feedback.organization_id == org_id, Feedback.user_id == user_id)).rowcount
    docs = delete_documents(db, org_id, [d.id for d in db.scalars(select(Document).where(Document.organization_id == org_id, Document.uploaded_by == user_id))])
    anon = db.execute(WorkflowExecution.__table__.update().where(WorkflowExecution.user_id == user_id).values(user_id=None)).rowcount
    db.commit()
    return {"found": True, "api_keys_revoked": revoked, "feedback_deleted": fb, "documents_deleted": docs, "executions_anonymised": anon}


def audit_export(db: Session, org_id: str, fmt: str = "json", limit: int = 5000) -> str:
    rows = list(db.scalars(select(AuditLog).where(AuditLog.organization_id == org_id).order_by(AuditLog.created_at.desc()).limit(limit)))
    records = [{"time": r.created_at.isoformat(), "actor_id": r.actor_id, "actor_type": r.actor_type, "action": r.action, "resource_type": r.resource_type, "resource_id": r.resource_id,
                "ip": r.ip, "correlation_id": r.correlation_id, "detail": r.detail} for r in rows]
    if fmt == "csv":
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=list(records[0].keys()) if records else ["time"])
        w.writeheader()
        for r in records:
            w.writerow({**r, "detail": json.dumps(r["detail"])})
        return buf.getvalue()
    return json.dumps(records, indent=2)


def lineage(db: Session, org_id: str, execution_id: str) -> dict:
    rows = list(db.scalars(select(LineageRecord).where(LineageRecord.organization_id == org_id, LineageRecord.execution_id == execution_id)))
    return {"execution_id": execution_id, "edges": [{"step": r.step_key, "source_type": r.source_type, "source_id": r.source_id, "target_type": r.target_type, "target_id": r.target_id, "detail": r.detail} for r in rows]}
