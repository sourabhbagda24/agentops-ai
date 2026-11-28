"""Failure diagnosis and bounded, authorised auto-remediation."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import WorkflowExecution
from ..models_platform import DeadLetter, ExecutionLog, LLMCall, RemediationRecord, ToolCall
from ..orchestration import service
from ..reliability.circuit_breaker import breaker

CLASSES = {
    "timeout": ("api_timeout", "The provider did not respond within the timeout.", ["retry", "retry_fallback"]),
    "rate_limit": ("rate_limit", "The provider throttled requests.", ["retry_fallback", "retry"]),
    "unavailable": ("provider_unavailable", "The provider (or its circuit breaker) was unavailable.", ["retry_fallback", "retry"]),
    "invalid_response": ("invalid_model_response", "The model returned a malformed or empty response.", ["retry", "retry_fallback"]),
    "auth": ("provider_auth", "Provider credentials were rejected.", []),
    "database": ("database_failure", "A database operation failed mid-execution.", ["retry"]),
    "invalid_state": ("invalid_workflow_state", "The workflow reached an inconsistent state.", []),
    "security": ("security_block", "A guardrail blocked the request.", []),
    "budget": ("budget_exceeded", "A configured budget blocked the call.", []),
    "tool": ("tool_failure", "A tool call failed.", []),
}


def diagnose(db: Session, org_id: str, execution_id: str) -> dict:
    e = db.scalar(select(WorkflowExecution).where(WorkflowExecution.id == execution_id, WorkflowExecution.organization_id == org_id))
    if not e:
        raise service.ServiceError("execution not found", 404)
    errors = list(db.scalars(select(LLMCall).where(LLMCall.execution_id == e.id, LLMCall.status == "error").order_by(LLMCall.created_at)))
    tool_errors = list(db.scalars(select(ToolCall).where(ToolCall.execution_id == e.id, ToolCall.status == "error")))
    dead = list(db.scalars(select(DeadLetter).where(DeadLetter.execution_id == e.id)))
    logs = list(db.scalars(select(ExecutionLog).where(ExecutionLog.execution_id == e.id, ExecutionLog.level == "ERROR")))
    kind = e.failure_class or (dead[-1].error_kind if dead else None) or (errors[-1].error_kind if errors else None)
    evidence = [{"type": "llm_error", "step": c.step_key, "kind": c.error_kind, "model": f"{c.provider}/{c.model}", "attempt": c.attempt, "message": c.error_message} for c in errors[-5:]]
    evidence += [{"type": "tool_error", "step": t.step_key, "tool": t.tool_name, "message": t.error} for t in tool_errors[:5]]
    evidence += [{"type": "log", "step": lg.step_key, "message": lg.message, "exc": lg.exc_type} for lg in logs[-3:]]
    if e.status == "succeeded" and e.evaluation and e.evaluation.overall_score < 0.5:
        classification, cause, actions = "evaluation_failure", f"Execution completed but scored {e.evaluation.overall_score:.2f} on automatic evaluation.", []
    elif e.status not in ("failed",) and not tool_errors:
        return {"execution_id": e.id, "status": e.status, "classification": None, "root_cause": "execution did not fail", "evidence": evidence, "recommendations": []}
    elif kind in CLASSES:
        classification, cause, actions = CLASSES[kind]
    elif tool_errors:
        classification, cause, actions = CLASSES["tool"]
    else:
        classification, cause, actions = "unknown", "No specific signature matched; inspect the trace and logs.", []
    attempts = len(db.scalars(select(RemediationRecord.id).where(RemediationRecord.execution_id == e.id)).all())
    cap = get_settings().max_retry_cap
    recs = [{"action": a, "automatic": True, "requires_permission": "remediation.run", "remaining_attempts": max(0, cap - attempts)} for a in actions]
    recs.append({"action": "inspect_trace", "automatic": False})
    return {"execution_id": e.id, "status": e.status, "classification": classification, "root_cause": cause, "failed_step": (dead[-1].step_key if dead else None),
            "evidence": evidence, "recommendations": recs, "remediation_attempts": attempts}


def compare_with_success(db: Session, org_id: str, execution_id: str) -> dict:
    from .replay import compare

    e = db.scalar(select(WorkflowExecution).where(WorkflowExecution.id == execution_id, WorkflowExecution.organization_id == org_id))
    ok = db.scalar(select(WorkflowExecution).where(WorkflowExecution.organization_id == org_id, WorkflowExecution.workflow_id == e.workflow_id, WorkflowExecution.status == "succeeded").order_by(WorkflowExecution.created_at.desc()))
    return compare(db, org_id, ok.id, e.id) if ok else {"note": "no successful execution of this workflow to compare with"}


def remediate(db: Session, org_id: str, user_id: str | None, execution_id: str, action: str) -> dict:
    """Execute an authorised recovery action. Always bounded: at most max_retry_cap attempts per execution."""
    if action not in ("retry", "retry_fallback"):
        raise service.ServiceError("unsupported remediation action", 422)
    diag = diagnose(db, org_id, execution_id)
    if diag["classification"] is None:
        raise service.ServiceError("execution has not failed", 409)
    allowed = [r["action"] for r in diag["recommendations"] if r["automatic"]]
    if action not in allowed:
        raise service.ServiceError(f"action '{action}' is not a safe automatic recovery for {diag['classification']}", 409)
    attempts = diag["remediation_attempts"]
    if attempts >= get_settings().max_retry_cap:
        raise service.ServiceError("remediation attempt limit reached; manual intervention required", 409)
    e = db.get(WorkflowExecution, execution_id)
    if action == "retry_fallback":
        for c in db.scalars(select(LLMCall).where(LLMCall.execution_id == e.id, LLMCall.status == "error")):
            for _ in range(5):
                breaker.failure(f"{c.provider}/{c.model}")  # open the breaker so routing chooses a fallback model
    rec = RemediationRecord(organization_id=org_id, execution_id=e.id, failure_class=diag["classification"], root_cause=diag["root_cause"], recommended=diag["recommendations"],
                            action_taken=action, authorized_by=user_id, attempt=attempts + 1)
    db.add(rec)
    db.commit()
    service.resume(db, e)
    db.refresh(e)
    rec.outcome = "recovered" if e.status == "succeeded" else e.status
    rec.new_execution_id = e.id
    db.commit()
    return {"execution_id": e.id, "action": action, "attempt": rec.attempt, "status": e.status, "evaluation": e.evaluation.overall_score if e.evaluation else None}
