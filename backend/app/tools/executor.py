"""Tool execution with least-privilege policy, approval gating, tracing and persistence."""
import time
from dataclasses import dataclass

from sqlalchemy import select

from ..database import db_lock, session_scope
from ..guardrails.redaction import redact_obj
from ..models_platform import ApprovalPolicy, ToolCall, ToolPolicy
from ..observability import metrics
from ..observability.tracer import SpanHandle, Tracer
from .builtin import REGISTRY, ToolContext, ToolError


@dataclass
class ToolDecision:
    effect: str  # allow | deny | approval
    reason: str
    allow_confidential: bool = False
    risk: str = "low"


def decide(org_id: str, agent_role: str, tool_name: str, granted_tools: list[str]) -> ToolDecision:
    spec = REGISTRY.get(tool_name)
    if spec is None:
        return ToolDecision("deny", f"unknown tool '{tool_name}'")
    if tool_name not in granted_tools:
        return ToolDecision("deny", f"tool '{tool_name}' is not granted to this agent/step (least privilege)", risk=spec.risk)
    effect, allow_conf, reason = ("approval", False, "side-effect tools require approval by default") if spec.side_effect else ("allow", False, "granted")
    with session_scope(org_id) as db:
        policies = [p for p in db.scalars(select(ToolPolicy).where(ToolPolicy.organization_id == org_id, ToolPolicy.tool_name == tool_name))
                    if p.agent_role in (None, "", agent_role)]
        for p in policies:
            allow_conf = allow_conf or bool(p.conditions.get("allow_confidential"))
        if any(p.effect == "deny" for p in policies):
            return ToolDecision("deny", "denied by tool policy", risk=spec.risk)
        if any(p.effect == "approval" for p in policies):
            effect, reason = "approval", "approval required by tool policy"
        elif any(p.effect == "allow" for p in policies):
            effect, reason = "allow", "explicitly allowed by tool policy"
        # Org approval policies can also require approval for a tool.
        for ap in db.scalars(select(ApprovalPolicy).where(ApprovalPolicy.organization_id == org_id, ApprovalPolicy.enabled.is_(True))):
            if ap.match.get("tool") == tool_name and ap.match.get("agent_role", agent_role) == agent_role:
                effect, reason = "approval", f"approval policy '{ap.name}'"
    return ToolDecision(effect, reason, allow_conf, spec.risk)


def run_tool(ctx: ToolContext, tool_name: str, args: dict, tracer: Tracer | None = None, parent: SpanHandle | None = None,
             recorded: dict | None = None) -> dict:
    """Execute a permitted tool. `recorded` (replay mode) returns a previously stored result and never executes side effects."""
    spec = REGISTRY[tool_name]
    started = time.perf_counter()
    span_cm = tracer.span(f"tool:{tool_name}", "tool", parent, tool=tool_name) if tracer else None
    span = span_cm.__enter__() if span_cm else None
    status, result, error = "ok", {}, None
    try:
        missing = [k for k in spec.required if k not in args]
        if missing:
            raise ToolError(f"missing required argument(s): {', '.join(missing)}")
        if recorded is not None:
            result = {**recorded, "_replayed": True}
        else:
            result = spec.fn(ctx, args)
    except ToolError as exc:
        status, error = "error", str(exc)
    except Exception as exc:  # noqa: BLE001 - tool failures must never crash the workflow
        status, error = "error", f"{type(exc).__name__}: {exc}"
    duration = int((time.perf_counter() - started) * 1000)
    if span:
        span.set(status=status)
        if error:
            span.fail(error)
        span_cm.__exit__(None, None, None)
    metrics.TOOL_CALLS.labels(tool_name, status).inc()
    with db_lock, session_scope(ctx.org_id) as db:
        db.add(ToolCall(organization_id=ctx.org_id, execution_id=ctx.execution_id, step_key=ctx.step_key, tool_name=tool_name,
                        args=redact_obj(args), result=redact_obj(result), status=status, side_effect=spec.side_effect,
                        duration_ms=duration, error=error, span_id=span.id if span else None))
    return {"status": status, "result": result, "error": error}
