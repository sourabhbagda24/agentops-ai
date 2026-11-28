"""Execution lifecycle: create, dispatch (inline/thread/celery), cancel, pause, resume, crash recovery."""
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..database import db_lock, session_scope
from ..governance.plans import PLANS
from ..guardrails import injection, validation
from ..logging_setup import get_logger
from ..models import Organization, Workflow, WorkflowExecution, now_utc, utc
from ..models_platform import SecurityEvent, Subscription, UsageRecord
from ..observability import metrics
from .conditions import validate_condition

log = get_logger("service")
_pool: ThreadPoolExecutor | None = None
TERMINAL = {"succeeded", "failed", "cancelled", "rejected"}


class ServiceError(Exception):
    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


def validate_steps(steps: list[dict]) -> None:
    keys = [s["key"] for s in steps]
    if len(keys) != len(set(keys)):
        raise ServiceError("step keys must be unique", 422)
    if len(keys) > get_settings().max_workflow_steps:
        raise ServiceError(f"a workflow may have at most {get_settings().max_workflow_steps} steps", 422)
    graph = {s["key"]: list(s["depends_on"]) for s in steps}
    for k, deps in graph.items():
        for d in deps:
            if d not in graph:
                raise ServiceError(f"step '{k}' depends on unknown step '{d}'", 422)
    state: dict[str, int] = {}

    def visit(n: str) -> None:
        if state.get(n) == 1:
            raise ServiceError("workflow steps contain a dependency cycle", 422)
        if state.get(n) == 2:
            return
        state[n] = 1
        for d in graph[n]:
            visit(d)
        state[n] = 2

    for k in graph:
        visit(k)
    for s in steps:
        try:
            validate_condition(s.get("condition"), set(graph))
        except ValueError as exc:
            raise ServiceError(str(exc), 422) from exc


def plan_limits(db: Session, org_id: str) -> dict:
    sub = db.scalar(select(Subscription).where(Subscription.organization_id == org_id).order_by(Subscription.created_at.desc()))
    org = db.get(Organization, org_id)
    base = PLANS.get((sub.plan if sub else org.plan) or "free", PLANS["free"])
    return {**base, **(sub.limits if sub else {})}


def month_usage(db: Session, org_id: str, kind: str) -> float:
    start = now_utc().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return float(db.scalar(select(func.coalesce(func.sum(UsageRecord.quantity), 0.0)).where(UsageRecord.organization_id == org_id, UsageRecord.kind == kind, UsageRecord.created_at >= start)) or 0)


def create_execution(db: Session, *, org_id: str, user_id: str | None, workflow: Workflow, input_text: str, mode: str = "live", synthetic: bool = False,
                     idempotency_key: str | None = None, extra_context: list[str] | None = None, faults: dict | None = None,
                     parent_execution_id: str | None = None, recorded_llm: dict | None = None, recorded_tools: dict | None = None,
                     state_extras: dict | None = None) -> WorkflowExecution:
    if idempotency_key:
        existing = db.scalar(select(WorkflowExecution).where(WorkflowExecution.organization_id == org_id, WorkflowExecution.idempotency_key == idempotency_key))
        if existing:
            return existing
    if workflow.status != "active":
        raise ServiceError("workflow is not active", 409)
    problems = validation.validate_input(input_text)
    if not problems.ok:
        raise ServiceError(f"invalid input: {', '.join(problems.issues)}", 422)
    if mode == "live":
        limits = plan_limits(db, org_id)
        cap = limits.get("executions_per_month")
        if cap is not None and month_usage(db, org_id, "execution") >= cap:
            raise ServiceError("monthly execution limit for the current plan has been reached", 402)
        tcap = limits.get("tokens_per_month")
        if tcap is not None and month_usage(db, org_id, "tokens") >= tcap:
            raise ServiceError("monthly token limit for the current plan has been reached", 402)
    execution = WorkflowExecution(workflow_id=workflow.id, organization_id=org_id, user_id=user_id, trace_id=str(uuid4()), status="queued", mode=mode, synthetic=synthetic,
                                  parent_execution_id=parent_execution_id, workflow_version=workflow.version, idempotency_key=idempotency_key, input_text=input_text,
                                  queued_at=now_utc(), state_json={"extra_context": extra_context or [], "faults": faults or {}, "recorded_llm": recorded_llm, "recorded_tools": recorded_tools, **(state_extras or {})})
    db.add(execution)
    db.flush()
    scan = injection.scan("\n".join([input_text, *(extra_context or [])]))
    if scan.flagged and mode != "chaos":
        execution.status, execution.failure_class, execution.finished_at = "failed", "security", now_utc()
        execution.error_message = f"Blocked by prompt-injection guardrail ({', '.join(scan.matches)})"
        db.add(SecurityEvent(organization_id=org_id, kind="prompt_injection", severity="high", execution_id=execution.id, blocked=True, detail={"matches": scan.matches, "score": scan.score}))
        metrics.SECURITY_EVENTS.labels("prompt_injection").inc()
        metrics.EXECUTIONS.labels("failed").inc()
    db.commit()
    db.refresh(execution)
    return execution


# Executions currently running in THIS process (thread mode). Prevents the recovery loop from starting a second copy of a live run.
_inflight: set[str] = set()
_inflight_lock = threading.Lock()


def _run_tracked(execution_id: str) -> None:
    try:
        _safe_run(execution_id)
    finally:
        with _inflight_lock:
            _inflight.discard(execution_id)


def dispatch(execution_id: str) -> None:
    global _pool
    mode = get_settings().execution_mode
    if mode == "celery":
        from ..worker import run_execution_task

        result = run_execution_task.delay(execution_id)
        with db_lock, session_scope(bypass_rls=True) as db:
            db.get(WorkflowExecution, execution_id).celery_task_id = result.id
        return

    if mode == "thread":
        _pool = _pool or ThreadPoolExecutor(max_workers=get_settings().thread_pool_size, thread_name_prefix="agentops-exec")
        with _inflight_lock:
            if execution_id in _inflight:
                return
            _inflight.add(execution_id)
        _pool.submit(_run_tracked, execution_id)
        return
    _safe_run(execution_id)


def _pool_submit(fn, *args) -> None:
    """Run arbitrary background work (evaluation runs, benchmarks...) on the shared thread pool."""
    global _pool
    _pool = _pool or ThreadPoolExecutor(max_workers=get_settings().thread_pool_size, thread_name_prefix="agentops-exec")

    def guarded() -> None:
        try:
            fn(*args)
        except Exception:  # noqa: BLE001
            log.exception("background job failed", extra={"job": getattr(fn, "__name__", "job")})

    _pool.submit(guarded)


def _safe_run(execution_id: str) -> None:
    from .engine import WorkerCrash, run_execution

    try:
        run_execution(execution_id)
    except WorkerCrash:
        log.warning("simulated worker crash", extra={"execution_id": execution_id})
    except Exception:  # noqa: BLE001
        log.exception("execution crashed", extra={"execution_id": execution_id})


def request_cancel(db: Session, execution: WorkflowExecution) -> WorkflowExecution:
    if execution.status in TERMINAL:
        raise ServiceError(f"execution already {execution.status}", 409)
    if execution.status in ("paused", "awaiting_approval", "queued"):
        execution.status, execution.finished_at = "cancelled", now_utc()
        metrics.EXECUTIONS.labels("cancelled").inc()
    execution.cancel_requested = True
    db.commit()
    return execution


def request_pause(db: Session, execution: WorkflowExecution) -> WorkflowExecution:
    if execution.status not in ("running", "queued"):
        raise ServiceError(f"cannot pause an execution that is {execution.status}", 409)
    execution.pause_requested = True
    db.commit()
    return execution


def resume(db: Session, execution: WorkflowExecution) -> WorkflowExecution:
    if execution.status not in ("paused", "awaiting_approval", "running", "failed"):
        raise ServiceError(f"cannot resume an execution that is {execution.status}", 409)
    if execution.status == "failed":
        # retry failed step(s): reopen the execution; completed steps are skipped from checkpoints
        execution.failure_class, execution.error_message, execution.finished_at = None, None, None
    execution.pause_requested = False
    execution.status, execution.queued_at = "queued", now_utc()
    db.commit()
    dispatch(execution.id)
    return execution


def recover_interrupted(stale_after_seconds: int | None = None) -> list[str]:
    """Resume executions that were 'running' but whose worker died (stale heartbeat)."""
    stale = get_settings().stale_execution_seconds if stale_after_seconds is None else stale_after_seconds
    cutoff = now_utc() - timedelta(seconds=stale)
    now = now_utc()
    with session_scope(bypass_rls=True) as db:
        ids = [e.id for e in db.scalars(select(WorkflowExecution).where(WorkflowExecution.status.in_(["running", "queued"])))
               if (utc(e.heartbeat_at or e.queued_at or e.created_at)) <= cutoff
               and not (e.lease_owner and e.lease_expires_at and utc(e.lease_expires_at) > now)]  # a live lease means a healthy worker is on it
    with _inflight_lock:
        ids = [i for i in ids if i not in _inflight]
    for execution_id in ids:
        log.warning("recovering interrupted execution", extra={"execution_id": execution_id})
        dispatch(execution_id)
    return ids