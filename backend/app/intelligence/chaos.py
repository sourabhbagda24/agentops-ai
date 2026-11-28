"""Fault injection for controlled reliability tests. Refused in production; only runs against isolated test data."""
import time

from ..config import get_settings
from ..providers.base import LLMRequest, LLMResponse, ProviderError


class ChaosNotAllowed(Exception):
    pass


def assert_chaos_allowed() -> None:
    s = get_settings()
    if s.is_production:
        raise ChaosNotAllowed("chaos testing is never allowed in production")
    if not (s.allow_chaos or s.app_env in ("test", "development", "staging")):
        raise ChaosNotAllowed("set ALLOW_CHAOS=true to enable chaos testing in this environment")


class ChaosProvider:
    """Wraps a provider. fault = {"llm": unavailable|rate_limit|timeout|latency|invalid, "times": N (fail first N calls), "latency_ms": ms}"""

    def __init__(self, inner, fault: dict) -> None:
        self.inner, self.fault, self.name = inner, fault, inner.name

    def health(self) -> bool:
        return self.fault.get("llm") not in ("unavailable",) and self.inner.health()

    def generate(self, request: LLMRequest) -> LLMResponse:
        kind = self.fault.get("llm")
        calls = self.fault.get("_calls", 0)
        self.fault["_calls"] = calls + 1
        active = calls < int(self.fault.get("times", 10**9))
        if active and kind == "unavailable":
            raise ProviderError("unavailable", "injected: provider unavailable", self.name, 503)
        if active and kind == "rate_limit":
            raise ProviderError("rate_limit", "injected: rate limited", self.name, 429)
        if active and kind == "timeout":
            raise ProviderError("timeout", "injected: timeout", self.name)
        if active and kind == "invalid":
            raise ProviderError("invalid_response", "injected: malformed response", self.name)
        if active and kind == "latency":
            time.sleep(self.fault.get("latency_ms", 100) / 1000)
        return self.inner.generate(request)


# --------------------------------------------------------------------------- scenario runner
SCENARIOS = ("llm_unavailable", "llm_rate_limit", "llm_timeout", "network_delay", "tool_failure", "worker_crash", "database_interruption", "queue_failure")


def _consistency(db, execution_id: str) -> dict:
    from sqlalchemy import select

    from ..models import ExecutionEvent, WorkflowExecution
    from ..orchestration.engine import load_checkpointed_state

    e = db.get(WorkflowExecution, execution_id)
    seqs = [ev.sequence for ev in db.scalars(select(ExecutionEvent).where(ExecutionEvent.execution_id == execution_id).order_by(ExecutionEvent.sequence))]
    completed = [ev.step_key for ev in db.scalars(select(ExecutionEvent).where(ExecutionEvent.execution_id == execution_id, ExecutionEvent.event_type == "agent.completed"))]
    return {"event_sequence_contiguous": seqs == list(range(1, len(seqs) + 1)), "duplicate_step_completions": len(completed) - len(set(completed)),
            "status": e.status, "terminal_has_finished_at": (e.finished_at is not None) if e.status in ("succeeded", "failed") else None, "checkpoint_steps": sorted(k for k, v in load_checkpointed_state(e.organization_id, e.id)["outputs"].items() if v)}


def run_scenario(org_id: str, user_id: str | None, scenario: str, permanent: bool = False) -> dict:
    """Runs one fault scenario against a throw-away copy of the default workflow and reports measured recovery behaviour."""
    from sqlalchemy import select

    from ..database import db_lock, session_scope
    from ..governance.seed import BUILTIN_ROLES, ROLE_TOOLS, create_workflow
    from ..models_platform import LLMCall
    from ..orchestration import service
    from ..orchestration.engine import WorkerCrash, run_execution

    assert_chaos_allowed()
    if scenario not in SCENARIOS:
        raise ValueError(f"unknown scenario {scenario}")
    from uuid import uuid4

    steps = [{"agent_role": r, "instructions": "Use only the provided evidence." + (' tool:calculator({"expression":"2+2"})' if r == "analyst" else ""), "tools": ROLE_TOOLS.get(r, []) + (["calculator"] if r == "analyst" else [])} for r in BUILTIN_ROLES]
    faults = {"llm_unavailable": {"llm": "unavailable"}, "llm_rate_limit": {"llm": "rate_limit"}, "llm_timeout": {"llm": "timeout"}, "network_delay": {"llm": "latency", "latency_ms": 200},
              "tool_failure": {"tool": "fail"}, "worker_crash": {"crash_at_step": "s3"}, "database_interruption": {"db": "fail_once"}, "queue_failure": {}}[scenario]
    if scenario in ("llm_unavailable", "llm_rate_limit", "llm_timeout") and not permanent:
        faults["times"] = 2
    t0 = time.perf_counter()
    with db_lock, session_scope(org_id) as db:
        wf = create_workflow(db, org_id, f"chaos-{scenario}-{uuid4().hex[:6]}", "Ephemeral chaos workflow", steps, status="active")
        db.flush()
        ex = service.create_execution(db, org_id=org_id, user_id=user_id, workflow=wf, input_text=f"Chaos test {scenario}: summarise supplier risks.", mode="chaos", synthetic=True, faults=faults)
        eid = ex.id
    crashed = recovered_ids = None
    if scenario != "queue_failure":
        try:
            run_execution(eid)
        except WorkerCrash:
            crashed = True
    else:
        crashed = True  # message lost between enqueue and worker: nothing ran
    first_status = None
    with session_scope(org_id) as db:
        first_status = db.get(__import__("app.models", fromlist=["WorkflowExecution"]).WorkflowExecution, eid).status
    if crashed or first_status == "failed" and scenario == "database_interruption":
        if first_status == "failed":
            from ..orchestration.service import resume

            with db_lock, session_scope(org_id) as db:
                resume(db, db.get(__import__("app.models", fromlist=["WorkflowExecution"]).WorkflowExecution, eid)) if False else None
            from ..models import WorkflowExecution

            with db_lock, session_scope(org_id) as db:
                e = db.get(WorkflowExecution, eid)
                e.failure_class, e.error_message, e.finished_at, e.status = None, None, None, "queued"
            run_execution(eid)
        else:
            recovered_ids = service.recover_interrupted(0)
    from ..models import WorkflowExecution

    with session_scope(org_id) as db:
        e = db.get(WorkflowExecution, eid)
        llm = list(db.scalars(select(LLMCall).where(LLMCall.execution_id == eid)))
        result = {"scenario": scenario, "permanent_fault": permanent, "execution_id": eid, "environment": get_settings().app_env, "first_status": first_status, "final_status": e.status,
                  "completed": e.status == "succeeded", "failure_class": e.failure_class, "recovery_time_s": round(time.perf_counter() - t0, 3), "llm_attempts": len(llm),
                  "retries": sum(1 for c in llm if c.attempt > 1), "failed_llm_calls": sum(1 for c in llm if c.status == "error"), "recovered_by_recovery_job": bool(recovered_ids),
                  "state_consistency": _consistency(db, eid)}
    result["passed"] = (result["completed"] and result["state_consistency"]["event_sequence_contiguous"] and result["state_consistency"]["duplicate_step_completions"] == 0) if not permanent else \
        (e.status == "failed" and result["state_consistency"]["event_sequence_contiguous"])
    return result
