"""LangGraph workflow engine.

The workflow's steps become graph nodes. Edges follow `depends_on` (sequential by default, parallel fan-out/fan-in when
several steps share dependencies). A terminal reviewer can loop back to its writer a bounded number of times.
Every node: checks cancel/pause flags, evaluates its condition, applies approval + guardrails + tool policy, calls the LLM
through the gateway, persists an event, a checkpoint and a trace span. State is recoverable from delta checkpoints."""
import json
import re
import time
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Annotated, TypedDict

from langgraph.graph import END, START, StateGraph
from sqlalchemy import func, select

from ..config import get_settings
from ..database import db_lock, session_scope
from ..evaluation import live_judge
from ..evaluation import metrics as eval_metrics
from ..guardrails import injection, redaction, validation
from ..logging_setup import get_logger
from ..models import EvaluationResult, ExecutionEvent, Workflow, WorkflowExecution, now_utc, utc
from ..models_platform import Alert, ApprovalPolicy, ApprovalRequest, DeadLetter, ExecutionCheckpoint, ExecutionLog, LineageRecord, LLMCall, SecurityEvent, SLAPolicy, ToolCall, UsageRecord
from ..notifications import notify_execution_finished
from ..observability import metrics
from ..observability.tracer import SpanHandle, Tracer
from ..providers.base import ProviderError
from ..reliability.retry import RetryPolicy
from ..tools.builtin import ToolContext
from ..tools.executor import decide, run_tool
from . import agents as agent_specs
from . import lease, stream_hub
from .lease import LeaseLost
from .conditions import evaluate_condition
from .gateway import BudgetBlocked, BudgetNeedsApproval, CallContext, NoModelAvailable, call_llm

log = get_logger("engine")
_DIRECTIVE = re.compile(r"tool:(\w+)\((\{.*?\})\)")


class WorkerCrash(BaseException):
    """Simulated process death (chaos). BaseException so no node handler can swallow it."""


class StepHalt(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class StepSpec:
    key: str
    role: str
    instructions: str
    depends_on: list[str]
    condition: str | None = None
    requires_approval: bool = False
    tools: list[str] = field(default_factory=list)
    model_override: str | None = None
    max_retries: int = 2
    timeout_seconds: int = 120


def _merge(a: dict | None, b: dict | None) -> dict:
    out = dict(a or {})
    out.update(b or {})
    return out


def _last(a, b):
    return b if b is not None else a


class WFState(TypedDict, total=False):
    outputs: Annotated[dict, _merge]
    halt: Annotated[str | None, _last]
    error: Annotated[str | None, _last]
    revision_count: Annotated[int, _last]
    feedback: Annotated[str, _last]


def steps_from_workflow(workflow: Workflow) -> list[StepSpec]:
    ordered = sorted(workflow.steps, key=lambda s: s.order_index)
    specs: list[StepSpec] = []
    for i, s in enumerate(ordered):
        key = s.step_key or f"s{s.order_index}"
        deps = s.depends_on if s.depends_on is not None else ([specs[-1].key] if specs else [])
        specs.append(StepSpec(key, s.agent_role.lower(), s.instructions, list(deps), s.condition, s.requires_approval, list(s.tools or []), s.model_override,
                              min(s.max_retries, get_settings().max_retry_cap), s.timeout_seconds))
    return specs


@dataclass
class ExecCtx:
    org_id: str
    execution_id: str
    workflow_id: str
    workflow_name: str
    user_id: str | None
    trace_id: str
    input_text: str
    extra_context: list[str]
    mode: str
    steps: dict[str, StepSpec]
    specs: dict[str, agent_specs.AgentSpec]
    max_revisions: int
    tracer: Tracer
    root: SpanHandle | None = None
    recorded: dict[str, str] | None = None
    recorded_tools: dict[str, dict] | None = None
    faults: dict = field(default_factory=dict)
    mask_pii: bool = False
    org_settings: dict = field(default_factory=dict)
    sla_seconds: int | None = None
    workflow_budget: float | None = None
    model_override_all: str | None = None
    system_override: str | None = None


# ---------------------------------------------------------------------------- persistence helpers
def _event(ctx: ExecCtx, etype: str, role: str, message: str, step_key: str | None = None, tokens: int = 0, duration_ms: int = 0) -> None:
    with db_lock, session_scope(ctx.org_id) as db:
        seq = (db.scalar(select(func.max(ExecutionEvent.sequence)).where(ExecutionEvent.execution_id == ctx.execution_id)) or 0) + 1
        db.add(ExecutionEvent(execution_id=ctx.execution_id, sequence=seq, event_type=etype, step_key=step_key, agent_role=role,
                              message=redaction.redact_secrets(message)[:20000], tokens=tokens, duration_ms=duration_ms))
        execution = db.get(WorkflowExecution, ctx.execution_id)
        execution.heartbeat_at = now_utc()


def _log(ctx: ExecCtx, level: str, message: str, step_key: str | None = None, exc: BaseException | None = None, **fields) -> None:
    getattr(log, level.lower(), log.info)(message, extra={"execution_id": ctx.execution_id, "step_key": step_key, **redaction.redact_obj(fields)})
    with db_lock, session_scope(ctx.org_id) as db:
        db.add(ExecutionLog(organization_id=ctx.org_id, execution_id=ctx.execution_id, step_key=step_key, level=level.upper(), message=redaction.redact_secrets(message)[:2000],
                            fields=redaction.redact_obj(fields), exc_type=type(exc).__name__ if exc else None))


def _security_event(ctx: ExecCtx, kind: str, severity: str, step_key: str | None, blocked: bool, **detail) -> None:
    metrics.SECURITY_EVENTS.labels(kind).inc()
    with db_lock, session_scope(ctx.org_id) as db:
        db.add(SecurityEvent(organization_id=ctx.org_id, kind=kind, severity=severity, execution_id=ctx.execution_id, step_key=step_key, blocked=blocked, detail=detail))


def _checkpoint(ctx: ExecCtx, step_key: str | None, delta: dict) -> None:
    if ctx.faults.get("db") == "fail_once" and _consume_fault_once(ctx, "db_failed"):
        from sqlalchemy.exc import OperationalError

        raise OperationalError("INSERT checkpoint", {}, Exception("injected: database connection lost"))
    with db_lock, session_scope(ctx.org_id) as db:
        seq = (db.scalar(select(func.max(ExecutionCheckpoint.sequence)).where(ExecutionCheckpoint.execution_id == ctx.execution_id)) or 0) + 1
        db.add(ExecutionCheckpoint(organization_id=ctx.org_id, execution_id=ctx.execution_id, sequence=seq, step_key=step_key, state=delta))


def load_checkpointed_state(org_id: str, execution_id: str) -> dict:
    outputs: dict = {}
    revision, feedback = 0, ""
    with session_scope(org_id) as db:
        for cp in db.scalars(select(ExecutionCheckpoint).where(ExecutionCheckpoint.execution_id == execution_id).order_by(ExecutionCheckpoint.sequence)):
            outputs.update(cp.state.get("outputs", {}))
            revision = cp.state.get("revision_count", revision)
            feedback = cp.state.get("feedback", feedback)
    return {"outputs": outputs, "revision_count": revision, "feedback": feedback, "halt": None, "error": None}


def _flags(ctx: ExecCtx) -> tuple[bool, bool]:
    if lease.is_lost(ctx.execution_id):
        raise LeaseLost(ctx.execution_id)  # another worker owns this execution now: stop at this step boundary and leave it alone
    with session_scope(ctx.org_id) as db:
        e = db.get(WorkflowExecution, ctx.execution_id)
        return bool(e.cancel_requested), bool(e.pause_requested)


# ---------------------------------------------------------------------------- approvals
def _approval_state(ctx: ExecCtx, step_key: str, kind: str, ref: str) -> str | None:
    with session_scope(ctx.org_id) as db:
        for r in db.scalars(select(ApprovalRequest).where(ApprovalRequest.execution_id == ctx.execution_id, ApprovalRequest.step_key == step_key, ApprovalRequest.kind == kind)):
            if r.payload.get("ref") == ref:
                return r.status
    return None


def _approval_gate(ctx: ExecCtx, step: StepSpec, kind: str, ref: str, title: str, risk: str, payload: dict) -> None:
    state = _approval_state(ctx, step.key, kind, ref)
    if state == "approved":
        return
    if state == "rejected":
        raise StepHalt("rejected")
    if state is None:
        with db_lock, session_scope(ctx.org_id) as db:
            approver, esc_after, esc_role = "admin", None, None
            for p in db.scalars(select(ApprovalPolicy).where(ApprovalPolicy.organization_id == ctx.org_id, ApprovalPolicy.enabled.is_(True))):
                m = p.match or {}
                if (m.get("tool") in (None, ref)) and (m.get("agent_role") in (None, step.role)) and (m.get("workflow_id") in (None, ctx.workflow_id)):
                    approver, esc_after, esc_role = p.approver_role, p.escalate_after_minutes, p.escalate_to_role
            db.add(ApprovalRequest(organization_id=ctx.org_id, execution_id=ctx.execution_id, step_key=step.key, kind=kind, title=title, risk_level=risk,
                                   payload={**payload, "ref": ref}, approver_role=approver, requested_by=ctx.user_id, escalate_to_role=esc_role,
                                   escalate_at=(now_utc() + timedelta(minutes=esc_after)) if esc_after else None))
        _event(ctx, "approval.requested", step.role, title, step.key)
    raise StepHalt("awaiting_approval")


# ---------------------------------------------------------------------------- step execution
def _build_prompt(ctx: ExecCtx, step: StepSpec, state: WFState, evidence: list[str]) -> str:
    outputs = state.get("outputs") or {}
    previous = "\n".join(f"[{d}] {(outputs.get(d) or {}).get('text', '')}" for d in step.depends_on if (outputs.get(d) or {}).get("text"))
    parts = [f"Task: {ctx.input_text}", f"Instructions: {step.instructions or 'Complete the task for your role.'}"]
    if evidence:
        parts.append("Context:\n" + "\n".join(evidence))
    if previous:
        parts.append("Previous:\n" + previous)
    if state.get("feedback") and step.role == "writer":
        parts.append("Reviewer feedback:\n" + state["feedback"])
    return "\n".join(parts)


def _run_tools(ctx: ExecCtx, step: StepSpec, granted: list[str], parent: SpanHandle) -> tuple[list[str], list[dict]]:
    """Auto-retrieval (document_search) and explicit `tool:name({...})` directives in step instructions."""
    evidence: list[str] = list(ctx.extra_context)
    used: list[dict] = []
    calls: list[tuple[str, dict]] = []
    if "document_search" in granted:
        calls.append(("document_search", {"query": ctx.input_text, "top_k": get_settings().retrieval_top_k}))
    for name, raw in _DIRECTIVE.findall(step.instructions):
        try:
            calls.append((name, json.loads(raw.replace("{{input}}", ctx.input_text.replace('"', "'")))))
        except ValueError:
            _log(ctx, "WARNING", f"unparseable tool directive for {name}", step.key)
    for name, args in calls:
        decision = decide(ctx.org_id, step.role, name, granted)
        if decision.effect == "deny":
            _security_event(ctx, "tool_denied", "medium", step.key, True, tool=name, reason=decision.reason)
            with db_lock, session_scope(ctx.org_id) as db:
                db.add(ToolCall(organization_id=ctx.org_id, execution_id=ctx.execution_id, step_key=step.key, tool_name=name, args=redaction.redact_obj(args), status="denied", error=decision.reason))
            _event(ctx, "tool.denied", step.role, f"{name}: {decision.reason}", step.key)
            continue
        replaying = ctx.recorded_tools is not None
        if replaying and f"{step.key}:{name}" not in ctx.recorded_tools:
            continue  # replay never executes a tool that has no recorded result
        if decision.effect == "approval" and not replaying:
            _approval_gate(ctx, step, "tool", name, f"Approve tool '{name}' for step {step.key}", decision.risk, {"tool": name, "args": redaction.redact_obj(args)})
        tctx = ToolContext(ctx.org_id, ctx.execution_id, ctx.user_id, step.key, allow_confidential=decision.allow_confidential)
        recorded = (ctx.recorded_tools or {}).get(f"{step.key}:{name}") if ctx.recorded_tools is not None else None
        if ctx.faults.get("tool") == "fail" and name != "document_search":
            outcome = {"status": "error", "result": {}, "error": "injected tool failure"}
            with db_lock, session_scope(ctx.org_id) as db:
                db.add(ToolCall(organization_id=ctx.org_id, execution_id=ctx.execution_id, step_key=step.key, tool_name=name, args=args, status="error", error="injected tool failure"))
        else:
            outcome = run_tool(tctx, name, args, ctx.tracer, parent, recorded=recorded)
        used.append({"name": name, "args": args, "status": outcome["status"]})
        if outcome["status"] != "ok":
            _event(ctx, "tool.failed", step.role, f"{name}: {outcome['error']}", step.key)
            continue
        result = outcome["result"]
        pieces = [r["text"] for r in result.get("results", [])] if name == "document_search" else [json.dumps(result, default=str)[:4000]]
        for piece in pieces:
            scan = injection.scan(piece)
            if scan.flagged:  # indirect prompt injection via retrieved content: drop and record
                _security_event(ctx, "prompt_injection", "high", step.key, True, source=f"tool:{name}", matches=scan.matches)
                continue
            evidence.append(piece)
        if name == "document_search":
            with db_lock, session_scope(ctx.org_id) as db:
                for r in result.get("results", []):
                    db.add(LineageRecord(organization_id=ctx.org_id, execution_id=ctx.execution_id, step_key=step.key, source_type="document", source_id=r["document_id"],
                                         target_type="agent_output", target_id=step.key, detail={"chunk_id": r["chunk_id"], "score": r["score"]}))
    return evidence, used


def _execute_step(ctx: ExecCtx, step: StepSpec, state: WFState, span: SpanHandle) -> dict:
    spec = ctx.specs.get(step.role) or agent_specs.AgentSpec(step.role)
    granted = sorted(set(step.tools) | set(spec.tools))
    started = time.perf_counter()
    # approval gate for the step itself (explicit flag or approval policy)
    if step.requires_approval:
        _approval_gate(ctx, step, "step", "step", f"Approve step '{step.key}' ({step.role})", "medium", {"instructions": step.instructions[:500]})
    evidence, used_tools = _run_tools(ctx, step, granted, span)
    prompt = _build_prompt(ctx, step, state, evidence)
    budget_ok = _approval_state(ctx, step.key, "budget", "llm") == "approved"
    call_ctx = CallContext(org_id=ctx.org_id, execution_id=ctx.execution_id, workflow_id=ctx.workflow_id, user_id=ctx.user_id, step_key=step.key, agent_role=step.role,
                           tracer=ctx.tracer, parent=span, retry=RetryPolicy(max_attempts=step.max_retries + 1), mask_pii=ctx.mask_pii, budget_override=budget_ok,
                           use_cache=ctx.mode in ("live", "evaluation") and not ctx.faults, recorded=ctx.recorded, fault=ctx.faults or None,
                           sink=stream_hub.Sink(ctx.execution_id, step.key, step.role) if get_settings().stream_tokens else None)
    try:
        result = call_llm(call_ctx, role=step.role, instructions=step.instructions, prompt=prompt, system=ctx.system_override if ctx.system_override is not None else spec.system_prompt,
                          model_override=ctx.model_override_all or step.model_override or spec.model_override)
    except BudgetNeedsApproval as exc:
        _approval_gate(ctx, step, "budget", "llm", f"Budget limit reached at step '{step.key}'", "high", {"reasons": exc.reasons})
        raise
    text = redaction.redact_secrets(result.response.text)
    problems = validation.validate_output(text)
    if problems.issues:
        _security_event(ctx, "secret_leak", "high", step.key, False, issues=problems.issues)
    duration = int((time.perf_counter() - started) * 1000)
    span.set(model=f"{result.response.provider}/{result.response.model}", tokens=result.response.total_tokens, cached=result.cached)
    metrics.STEP_LATENCY.labels(step.role).observe(duration / 1000)
    _event(ctx, "agent.completed", step.role, text, step.key, result.response.total_tokens, duration)
    with db_lock, session_scope(ctx.org_id) as db:
        db.add(LineageRecord(organization_id=ctx.org_id, execution_id=ctx.execution_id, step_key=step.key, source_type="llm", source_id=f"{result.response.provider}/{result.response.model}",
                             target_type="agent_output", target_id=step.key, detail={"agent_version": spec.version, "canary": spec.canary, "tools": [t["name"] for t in used_tools]}))
    return {"text": text, "tokens": result.response.total_tokens, "evidence": evidence, "tools": used_tools, "model": f"{result.response.provider}/{result.response.model}", "agent_version": spec.version}


def _consume_fault_once(ctx: ExecCtx, flag: str) -> bool:
    """True the first time only; the flag is persisted so a resumed execution does not fault again."""
    with db_lock, session_scope(ctx.org_id) as db:
        e = db.get(WorkflowExecution, ctx.execution_id)
        fs = dict(e.state_json.get("faults", {}))
        if fs.get(flag):
            return False
        fs[flag] = True
        e.state_json = {**e.state_json, "faults": fs}
        return True


def _fault_hook(ctx: ExecCtx, step_key: str) -> None:
    if ctx.faults.get("crash_at_step") == step_key and _consume_fault_once(ctx, "crashed"):
        raise WorkerCrash(f"simulated worker crash at {step_key}")


def _make_node(ctx: ExecCtx, step: StepSpec):
    def run(state: WFState) -> dict:
        outputs = state.get("outputs") or {}
        if outputs.get(step.key) is not None or state.get("halt"):
            return {}
        _fault_hook(ctx, step.key)
        cancel, pause = _flags(ctx)
        if cancel:
            return {"halt": "cancelled"}
        if pause:
            return {"halt": "paused"}
        if any(outputs.get(d) is None for d in step.depends_on):
            return {}
        if not evaluate_condition(step.condition, outputs, ctx.input_text):
            delta = {"outputs": {step.key: {"text": "", "skipped": True, "evidence": [], "tools": []}}}
            _event(ctx, "agent.skipped", step.role, f"condition not met: {step.condition}", step.key)
            _checkpoint(ctx, step.key, delta)
            return delta
        with ctx.tracer.span(f"agent:{step.role}", "agent", ctx.root, step_key=step.key) as span:
            try:
                result = _execute_step(ctx, step, state, span)
            except StepHalt as halt:
                span.set(halted=halt.reason)
                return {"halt": halt.reason}
            except (BudgetBlocked, NoModelAvailable, ProviderError) as exc:
                return _fail(ctx, step, exc, getattr(exc, "kind", "unknown"))
            except Exception as exc:  # noqa: BLE001
                from sqlalchemy.exc import DBAPIError, OperationalError

                kind = "database" if isinstance(exc, (OperationalError, DBAPIError)) else "invalid_state" if isinstance(exc, (KeyError, ValueError)) else "unknown"
                return _fail(ctx, step, exc, kind)
        delta = {"outputs": {step.key: result}}
        _checkpoint(ctx, step.key, delta)
        return delta

    return run


def _fail(ctx: ExecCtx, step: StepSpec, exc: BaseException, kind: str) -> dict:
    message = redaction.redact_secrets(f"{type(exc).__name__}: {exc}")[:1000]
    _event(ctx, "agent.failed", step.role, message, step.key)
    _log(ctx, "ERROR", f"step {step.key} failed: {message}", step.key, exc, failure_class=kind)
    with db_lock, session_scope(ctx.org_id) as db:
        db.add(DeadLetter(organization_id=ctx.org_id, execution_id=ctx.execution_id, step_key=step.key, reason=message, error_kind=kind, retry_count=step.max_retries,
                          payload={"role": step.role, "instructions": step.instructions[:500]}))
    return {"halt": f"failed:{kind}", "error": message}


# ---------------------------------------------------------------------------- revise loop + finalize
def _descendants(steps: dict[str, StepSpec], root: str) -> set[str]:
    found, frontier = {root}, [root]
    while frontier:
        cur = frontier.pop()
        for s in steps.values():
            if cur in s.depends_on and s.key not in found:
                found.add(s.key)
                frontier.append(s.key)
    return found


def _verdict(text: str) -> str:
    return "REVISE" if text.strip().upper().startswith("REVISE") else "APPROVED" if text.strip().upper().startswith("APPROVED") else "UNKNOWN"


def _final_text(ctx: ExecCtx, outputs: dict) -> tuple[str, str | None]:
    ordered = list(ctx.steps)
    writer = next((k for k in reversed(ordered) if ctx.steps[k].role == "writer" and (outputs.get(k) or {}).get("text")), None)
    reviewer = next((k for k in reversed(ordered) if ctx.steps[k].role == "reviewer" and (outputs.get(k) or {}).get("text")), None)
    verdict = _verdict(outputs[reviewer]["text"]) if reviewer else None
    if writer:
        return outputs[writer]["text"], verdict
    if reviewer:
        return outputs[reviewer]["text"], verdict
    last = next((k for k in reversed(ordered) if (outputs.get(k) or {}).get("text")), None)
    return (outputs[last]["text"] if last else ""), verdict


def _graph(ctx: ExecCtx):
    steps = ctx.steps
    g = StateGraph(WFState)
    for step in steps.values():
        g.add_node(step.key, _make_node(ctx, step))
    dependents = {k: [s.key for s in steps.values() if k in s.depends_on] for k in steps}
    terminals = [k for k, d in dependents.items() if not d]
    for step in steps.values():
        if not step.depends_on:
            g.add_edge(START, step.key)
        elif len(step.depends_on) == 1:
            g.add_edge(step.depends_on[0], step.key)
        else:
            g.add_edge(list(step.depends_on), step.key)
    g.add_node("finalize", lambda state: _finalize(ctx, state))
    reviewer = terminals[0] if len(terminals) == 1 and steps[terminals[0]].role == "reviewer" and ctx.max_revisions > 0 else None
    writer_key = next((d for d in (steps[reviewer].depends_on if reviewer else []) if steps[d].role == "writer"), None)
    if reviewer and writer_key:
        def revise(state: WFState) -> dict:
            outputs = state.get("outputs") or {}
            text = (outputs.get(reviewer) or {}).get("text", "")
            invalid = {k: None for k in _descendants(steps, writer_key)}
            delta = {"outputs": invalid, "revision_count": (state.get("revision_count") or 0) + 1, "feedback": text}
            _event(ctx, "review.revision_requested", "reviewer", text, reviewer)
            _checkpoint(ctx, reviewer, delta)
            return delta

        def route(state: WFState) -> str:
            outputs = state.get("outputs") or {}
            if state.get("halt") or (state.get("revision_count") or 0) >= ctx.max_revisions:
                return "done"
            return "revise" if _verdict((outputs.get(reviewer) or {}).get("text", "")) == "REVISE" else "done"

        g.add_node("revise", revise)
        g.add_conditional_edges(reviewer, route, {"revise": "revise", "done": "finalize"})
        g.add_edge("revise", writer_key)
    elif len(terminals) == 1:
        g.add_edge(terminals[0], "finalize")
    else:
        g.add_edge(terminals, "finalize")
    g.add_edge("finalize", END)
    return g.compile()


def _finalize(ctx: ExecCtx, state: WFState) -> dict:
    halt, outputs = state.get("halt"), state.get("outputs") or {}
    status_map = {"awaiting_approval": "awaiting_approval", "paused": "paused", "cancelled": "cancelled", "rejected": "rejected"}
    if halt in status_map:
        _set_status(ctx, status_map[halt])
        return {}
    if halt and halt.startswith("failed"):
        _complete(ctx, "failed", failure_class=halt.split(":", 1)[1] if ":" in halt else "unknown", error=state.get("error"))
        return {}
    missing = [k for k in ctx.steps if outputs.get(k) is None]
    if missing:
        _complete(ctx, "failed", failure_class="invalid_state", error=f"steps did not complete: {', '.join(missing)}")
        return {}
    text, verdict = _final_text(ctx, outputs)
    evidence = [e for s in outputs.values() for e in (s or {}).get("evidence", [])]
    actual_tools = [t for s in outputs.values() for t in (s or {}).get("tools", []) if t["status"] == "ok"]
    events = _events_for(ctx)
    scores = eval_metrics.evaluate_case(question=ctx.input_text, answer=text, contexts=list(dict.fromkeys(evidence)), status="succeeded", events=events, reviewer_verdict=verdict,
                                        revisions=state.get("revision_count") or 0, actual_tools=actual_tools,
                                        grounding_required=any("document_search" in (st.tools or []) for st in ctx.steps.values()))
    evaluator_type, confidence = "lexical-metrics", None
    if live_judge.enabled_for(ctx.execution_id, ctx.mode):
        judge_ctx = CallContext(org_id=ctx.org_id, execution_id=ctx.execution_id, workflow_id=ctx.workflow_id, user_id=ctx.user_id, agent_role="judge", purpose="judge", tracer=ctx.tracer,
                                parent=ctx.root, retry=RetryPolicy(max_attempts=2), use_cache=False, mask_pii=ctx.mask_pii)
        scores, evaluator_type, confidence = live_judge.run(judge_ctx, ctx.input_text, text, list(dict.fromkeys(evidence)), scores)
    _complete(ctx, "succeeded", output=text, evaluation=scores, revisions=state.get("revision_count") or 0, evaluator_type=evaluator_type, confidence=confidence)
    return {}


def _events_for(ctx: ExecCtx) -> list[dict]:
    with session_scope(ctx.org_id) as db:
        return [{"event_type": e.event_type, "step_key": e.step_key} for e in db.scalars(select(ExecutionEvent).where(ExecutionEvent.execution_id == ctx.execution_id))]


def _set_status(ctx: ExecCtx, status: str) -> None:
    with db_lock, session_scope(ctx.org_id) as db:
        e = db.get(WorkflowExecution, ctx.execution_id)
        e.status = status
        if status in ("cancelled", "rejected"):
            e.finished_at = now_utc()
            metrics.EXECUTIONS.labels(status).inc()
    _event(ctx, f"execution.{status}", "system", f"execution {status}")


def _complete(ctx: ExecCtx, status: str, output: str = "", evaluation: dict | None = None, failure_class: str | None = None, error: str | None = None, revisions: int = 0,
              evaluator_type: str = "lexical-metrics", confidence: float | None = None) -> None:
    with db_lock, session_scope(ctx.org_id) as db:
        e = db.get(WorkflowExecution, ctx.execution_id)
        calls = list(db.scalars(select(LLMCall).where(LLMCall.execution_id == ctx.execution_id)))
        e.status, e.finished_at, e.output_text, e.revision_count = status, now_utc(), output, revisions
        e.failure_class, e.error_message = failure_class, (redaction.redact_secrets(error) if error else None)
        e.input_tokens, e.output_tokens = sum(c.input_tokens for c in calls if c.status != "error"), sum(c.output_tokens for c in calls if c.status != "error")
        e.total_tokens = e.input_tokens + e.output_tokens
        e.estimated_cost, e.actual_cost = round(sum(c.estimated_cost for c in calls if c.status != "error"), 8), round(sum(c.actual_cost for c in calls), 8)
        if evaluation:
            m = evaluation["metrics"]
            db.add(EvaluationResult(execution_id=e.id, evaluator_type=evaluator_type, completion_score=m["workflow_outcome"] * m["task_completion"], grounding_score=m["groundedness"],
                                    structure_score=m["instruction_following"], overall_score=evaluation["overall"], confidence=confidence, details_json=evaluation,
                                    notes="Deterministic lexical-proxy metrics; not ground truth. See details_json for per-metric values and unsupported claims."))
        duration = (utc(e.finished_at) - utc(e.started_at)).total_seconds() if e.started_at else 0.0
        if ctx.mode == "live":
            db.add(UsageRecord(organization_id=ctx.org_id, kind="execution", quantity=1, execution_id=e.id))
            db.add(UsageRecord(organization_id=ctx.org_id, kind="tokens", quantity=e.total_tokens, execution_id=e.id))
            sla = ctx.sla_seconds or db.scalar(select(SLAPolicy.target_seconds).where(SLAPolicy.organization_id == ctx.org_id, SLAPolicy.enabled.is_(True), SLAPolicy.workflow_id == ctx.workflow_id))
            if sla and duration > sla:
                db.add(Alert(organization_id=ctx.org_id, kind="sla", severity="medium", title=f"Workflow '{ctx.workflow_name}' exceeded its {sla}s SLA", resource_type="execution", resource_id=e.id,
                             dedupe_key=f"sla:{e.id}", detail={"duration_seconds": round(duration, 3), "target_seconds": sla}))
            if status == "failed":
                db.add(Alert(organization_id=ctx.org_id, kind="failure", severity="medium", title=f"Execution failed ({failure_class})", resource_type="execution", resource_id=e.id,
                             dedupe_key=f"fail:{e.id}", detail={"failure_class": failure_class, "error": (error or "")[:300]}))
        metrics.EXECUTIONS.labels(status).inc()
        metrics.EXEC_LATENCY.observe(duration)
    _event(ctx, f"execution.{status}", "system", error or f"execution {status}")


# ---------------------------------------------------------------------------- entry points
def build_ctx(execution_id: str) -> ExecCtx:
    with session_scope(bypass_rls=True) as db:
        e = db.get(WorkflowExecution, execution_id)
        if e is None:
            raise LookupError(f"execution {execution_id} not found")
        wf = db.get(Workflow, e.workflow_id)
        steps = {s.key: s for s in steps_from_workflow(wf)}
        from ..models import Organization

        org = db.get(Organization, e.organization_id)
        tracer = Tracer(e.organization_id, e.trace_id, e.id)
        st = e.state_json or {}
        specs = agent_specs.resolve_specs(db, e.organization_id, e.id)
        return ExecCtx(org_id=e.organization_id, execution_id=e.id, workflow_id=wf.id, workflow_name=wf.name, user_id=e.user_id, trace_id=e.trace_id, input_text=e.input_text,
                       extra_context=list(st.get("extra_context", [])), mode=e.mode, steps=steps, specs=specs, max_revisions=min(wf.max_revisions, get_settings().max_revisions_cap),
                       tracer=tracer, recorded=st.get("recorded_llm"), recorded_tools=st.get("recorded_tools"), faults=dict(st.get("faults", {})),
                       mask_pii=bool((org.settings_json or {}).get("mask_pii")), org_settings=org.settings_json or {}, sla_seconds=wf.sla_seconds, workflow_budget=wf.budget_usd,
                       model_override_all=st.get("model_override"), system_override=st.get("system_override"))


def run_execution(execution_id: str) -> str:
    """Run (or resume) an execution to a terminal/paused state. Safe to call again after a crash: completed steps are skipped.
    Only one worker runs an execution at a time: it must first win the lease (see lease.py); otherwise this call does nothing."""
    ctx = build_ctx(execution_id)
    owner, ttl = lease.new_owner(), get_settings().lease_seconds
    with db_lock, session_scope(bypass_rls=True) as db:
        won = lease.claim(db, execution_id, owner, ttl)
        current = db.get(WorkflowExecution, execution_id).status
    if not won:
        return current  # finished already, or another worker holds a live lease
    lease.forget(execution_id)
    renewer = lease.Renewer(execution_id, owner, ttl)
    renewer.start()
    crashed = False
    try:
        return _run_leased(ctx, execution_id)
    except WorkerCrash:
        crashed = True
        raise
    except LeaseLost:
        log.warning("lease lost; leaving the execution to its new owner", extra={"execution_id": execution_id})
        with session_scope(ctx.org_id) as db:
            return db.get(WorkflowExecution, execution_id).status
    finally:
        renewer.stop()
        try:
            with db_lock, session_scope(bypass_rls=True) as db:
                lease.release(db, execution_id, owner, expire_now=crashed)  # a crash leaves the lease expired (not free) so recovery can see it
        except Exception:  # noqa: BLE001
            log.warning("could not release lease", extra={"execution_id": execution_id})
        lease.forget(execution_id)
        stream_hub.close(execution_id)


def _run_leased(ctx: ExecCtx, execution_id: str) -> str:
    with db_lock, session_scope(ctx.org_id) as db:
        e = db.get(WorkflowExecution, execution_id)
        if e.status in ("succeeded", "failed", "cancelled", "rejected"):
            return e.status
        first = e.started_at is None
        if e.queued_at and first:
            metrics.QUEUE_TIME.observe((now_utc() - utc(e.queued_at)).total_seconds())
        e.status, e.heartbeat_at, e.pause_requested = "running", now_utc(), False
        e.started_at = e.started_at or now_utc()
        if not first:
            e.attempt += 1
    metrics.IN_FLIGHT.inc()
    try:
        with ctx.tracer.span(f"workflow:{ctx.workflow_name}", "workflow", None, execution_id=execution_id, mode=ctx.mode) as root:
            ctx.root = root
            graph = _graph(ctx)
            state = load_checkpointed_state(ctx.org_id, execution_id)
            _event(ctx, "execution.started", "system", f"execution started (attempt {len(state['outputs'])} steps already complete)")
            graph.invoke(state, config={"recursion_limit": 6 * len(ctx.steps) + 12 + 6 * ctx.max_revisions})
    except (WorkerCrash, LeaseLost):
        raise  # crash: left 'running' with an expired lease, recovery resumes it. LeaseLost: another worker owns it now
    except Exception as exc:  # noqa: BLE001
        _log(ctx, "ERROR", f"engine error: {exc}", exc=exc)
        _complete(ctx, "failed", failure_class="invalid_state", error=f"engine error: {type(exc).__name__}: {exc}")
    finally:
        metrics.IN_FLIGHT.dec()
    with session_scope(ctx.org_id) as db:
        final = db.get(WorkflowExecution, execution_id).status
    if final in ("succeeded", "failed"):
        notify_execution_finished(ctx.org_id, execution_id)  # best-effort, never raises; the early return above makes it once per run
    return final