"""Observability and system endpoints."""
from datetime import timedelta

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..database import get_db
from ..models import User, WorkflowExecution, now_utc
from ..models_platform import ExecutionLog, LLMCall, ToolCall
from ..observability import stats
from ..providers.registry import SUPPORTED, provider_available
from ..reliability.circuit_breaker import breaker
from ..security import get_current_user

router = APIRouter(prefix="/api/v1", tags=["observability"])


@router.get("/observability/summary")
def summary(days: int = 7, include_synthetic: bool = False, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    return stats.summary(db, user.organization_id, max(1, min(days, 90)), include_synthetic)


@router.get("/observability/errors")
def errors(days: int = 7, limit: int = 50, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    since = now_utc() - timedelta(days=days)
    failed = list(db.scalars(select(WorkflowExecution).where(WorkflowExecution.organization_id == user.organization_id, WorkflowExecution.status == "failed", WorkflowExecution.created_at >= since)
                             .order_by(WorkflowExecution.created_at.desc()).limit(min(limit, 200))))
    by_class: dict[str, int] = {}
    for e in failed:
        by_class[e.failure_class or "unknown"] = by_class.get(e.failure_class or "unknown", 0) + 1
    llm_errors = db.execute(select(LLMCall.error_kind, func.count()).where(LLMCall.organization_id == user.organization_id, LLMCall.status == "error", LLMCall.created_at >= since).group_by(LLMCall.error_kind)).all()
    return {"failed_executions": [{"id": e.id, "trace_id": e.trace_id, "failure_class": e.failure_class, "error": e.error_message, "created_at": e.created_at} for e in failed],
            "by_failure_class": by_class, "llm_errors_by_kind": {k or "unknown": n for k, n in llm_errors}}


@router.get("/observability/logs")
def logs(execution_id: str | None = None, level: str | None = None, limit: int = 200, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    stmt = select(ExecutionLog).where(ExecutionLog.organization_id == user.organization_id).order_by(ExecutionLog.created_at.desc()).limit(min(limit, 500))
    if execution_id:
        stmt = stmt.where(ExecutionLog.execution_id == execution_id)
    if level:
        stmt = stmt.where(ExecutionLog.level == level.upper())
    return [{"id": r.id, "execution_id": r.execution_id, "step_key": r.step_key, "level": r.level, "message": r.message, "fields": r.fields, "exc_type": r.exc_type, "created_at": r.created_at} for r in db.scalars(stmt)]


@router.get("/observability/llm-calls")
def llm_calls(execution_id: str | None = None, limit: int = 100, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    stmt = select(LLMCall).where(LLMCall.organization_id == user.organization_id).order_by(LLMCall.created_at.desc()).limit(min(limit, 500))
    if execution_id:
        stmt = stmt.where(LLMCall.execution_id == execution_id)
    return [{"id": c.id, "execution_id": c.execution_id, "step_key": c.step_key, "agent_role": c.agent_role, "provider": c.provider, "model": c.model, "input_tokens": c.input_tokens,
             "output_tokens": c.output_tokens, "estimated_cost": c.estimated_cost, "actual_cost": c.actual_cost, "priced": c.priced, "latency_ms": c.latency_ms, "status": c.status,
             "cached": c.cached, "error_kind": c.error_kind, "attempt": c.attempt, "created_at": c.created_at} for c in db.scalars(stmt)]


@router.get("/observability/tool-calls")
def tool_calls(execution_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    return [{"id": t.id, "step_key": t.step_key, "tool": t.tool_name, "status": t.status, "args": t.args, "result": t.result, "duration_ms": t.duration_ms, "error": t.error, "side_effect": t.side_effect}
            for t in db.scalars(select(ToolCall).where(ToolCall.organization_id == user.organization_id, ToolCall.execution_id == execution_id).order_by(ToolCall.created_at))]


@router.get("/system/info")
def system_info(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    s = get_settings()
    return {"environment": s.app_env, "execution_mode": s.execution_mode, "database": s.sqlalchemy_database_url.split(":")[0].split("+")[0], "redis_configured": bool(s.redis_url),
            "otel_enabled": bool(s.otel_exporter_otlp_endpoint), "providers": {p: provider_available(p, user.organization_id, db) for p in SUPPORTED},
            "circuit_breakers": {k: breaker.status(k) for k in list(breaker._states)}, "enable_rls": s.enable_rls,
            "limits": {"max_workflow_steps": s.max_workflow_steps, "max_retry_cap": s.max_retry_cap, "max_revisions_cap": s.max_revisions_cap}}
