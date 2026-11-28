"""Retention policies and data-deletion workflows."""
from datetime import timedelta

from sqlalchemy import delete, select

from ..database import session_scope
from ..models import ExecutionEvent, WorkflowExecution, now_utc
from ..models_platform import AuditLog, CacheEntry, Document, DocumentChunk, ExecutionCheckpoint, ExecutionLog, LLMCall, RetentionPolicy, Span, ToolCall

TABLES = {"llm_calls": LLMCall, "spans": Span, "logs": ExecutionLog, "audit": AuditLog, "tool_calls": ToolCall, "cache": CacheEntry}


def purge_org(db, org_id: str) -> dict:
    report = {}
    for pol in db.scalars(select(RetentionPolicy).where(RetentionPolicy.organization_id == org_id, RetentionPolicy.enabled.is_(True))):
        cutoff = now_utc() - timedelta(days=pol.days)
        if pol.data_type in TABLES:
            model = TABLES[pol.data_type]
            report[pol.data_type] = db.execute(delete(model).where(model.organization_id == org_id, model.created_at < cutoff)).rowcount
        elif pol.data_type == "executions":
            ids = [i for (i,) in db.execute(select(WorkflowExecution.id).where(WorkflowExecution.organization_id == org_id, WorkflowExecution.created_at < cutoff,
                                                                              WorkflowExecution.status.in_(["succeeded", "failed", "cancelled", "rejected"])))]
            for model in (ExecutionEvent, ExecutionCheckpoint, LLMCall, ToolCall, Span, ExecutionLog):
                col = model.execution_id
                db.execute(delete(model).where(col.in_(ids)))
            from ..models import EvaluationResult
            db.execute(delete(EvaluationResult).where(EvaluationResult.execution_id.in_(ids)))
            db.execute(delete(WorkflowExecution).where(WorkflowExecution.id.in_(ids)))
            report["executions"] = len(ids)
        elif pol.data_type == "documents":
            ids = [i for (i,) in db.execute(select(Document.id).where(Document.organization_id == org_id, Document.created_at < cutoff))]
            db.execute(delete(DocumentChunk).where(DocumentChunk.document_id.in_(ids)))
            db.execute(delete(Document).where(Document.id.in_(ids)))
            report["documents"] = len(ids)
    return report


def purge_all() -> dict:
    out = {}
    with session_scope(bypass_rls=True) as db:
        for org_id in {p.organization_id for p in db.scalars(select(RetentionPolicy).where(RetentionPolicy.enabled.is_(True)))}:
            out[org_id] = purge_org(db, org_id)
    return out
