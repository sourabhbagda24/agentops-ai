"""Aggregations computed from persisted records (no synthetic numbers)."""
from collections import defaultdict
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import WorkflowExecution, now_utc, utc
from ..models_platform import LLMCall, Span, ToolCall
from ..util import latency_summary, percentile


def _since(days: int):
    return now_utc() - timedelta(days=days)


def summary(db: Session, org_id: str, days: int = 7, include_synthetic: bool = False) -> dict:
    since = _since(days)
    execs = list(db.scalars(select(WorkflowExecution).where(WorkflowExecution.organization_id == org_id, WorkflowExecution.created_at >= since)))
    if not include_synthetic:
        execs = [e for e in execs if not e.synthetic]
    done = [e for e in execs if e.finished_at and e.started_at]
    durations = [(utc(e.finished_at) - utc(e.started_at)).total_seconds() * 1000 for e in done]
    queue = [(utc(e.started_at) - utc(e.queued_at)).total_seconds() * 1000 for e in execs if e.queued_at and e.started_at]
    exec_ids = {e.id for e in execs}
    calls = [c for c in db.scalars(select(LLMCall).where(LLMCall.organization_id == org_id, LLMCall.created_at >= since)) if c.execution_id in exec_ids or c.execution_id is None]
    tools = [t for t in db.scalars(select(ToolCall).where(ToolCall.organization_id == org_id, ToolCall.created_at >= since)) if t.execution_id in exec_ids]
    spans = list(db.scalars(select(Span).where(Span.organization_id == org_id, Span.created_at >= since, Span.kind.in_(["agent", "tool"]))))
    total, ok = len(execs), sum(1 for e in execs if e.status == "succeeded")
    failed = sum(1 for e in execs if e.status == "failed")
    by_model, by_agent, by_workflow = (defaultdict(lambda: {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cost": 0.0, "unpriced_calls": 0}) for _ in range(3))
    for c in calls:
        for bucket in (by_model[f"{c.provider}/{c.model}"], by_agent[c.agent_role or "n/a"], by_workflow[c.workflow_id or "n/a"]):
            bucket["calls"] += 1
            bucket["input_tokens"] += c.input_tokens
            bucket["output_tokens"] += c.output_tokens
            bucket["cost"] = round(bucket["cost"] + c.actual_cost, 8)
            bucket["unpriced_calls"] += 0 if c.priced else 1
    agent_lat: dict[str, list[float]] = defaultdict(list)
    for s in spans:
        if s.kind == "agent":
            agent_lat[s.name.removeprefix("agent:")].append(s.duration_ms)
    llm_ok = [c for c in calls if c.status in ("ok", "cached")]
    return {
        "window_days": days,
        "executions": {"total": total, "succeeded": ok, "failed": failed, "success_rate": round(ok / total, 4) if total else None,
                       "failure_rate": round(failed / total, 4) if total else None},
        "workflow_latency_ms": latency_summary(durations),
        "llm_latency_ms": latency_summary([c.latency_ms for c in llm_ok if not c.cached]),
        "agent_latency_ms": {k: latency_summary(v) for k, v in agent_lat.items()},
        "queue_time_ms": latency_summary(queue),
        "tokens": {"input": sum(c.input_tokens for c in calls), "output": sum(c.output_tokens for c in calls),
                   "total": sum(c.input_tokens + c.output_tokens for c in calls), "by_model": dict(by_model), "by_agent": dict(by_agent), "by_workflow": dict(by_workflow)},
        "cost": {"actual_usd": round(sum(c.actual_cost for c in calls), 8), "estimated_usd": round(sum(c.estimated_cost for c in calls), 8),
                 "unpriced_calls": sum(1 for c in calls if not c.priced),
                 "per_successful_task": round(sum(e.actual_cost for e in execs) / ok, 8) if ok else None,
                 "note": "Calls to models without configured prices contribute 0 and are counted in unpriced_calls."},
        "reliability": {"llm_calls": len(calls), "llm_errors": sum(1 for c in calls if c.status == "error"),
                        "agent_error_rate": round(sum(1 for c in calls if c.status == "error") / len(calls), 4) if calls else None,
                        "timeouts": sum(1 for c in calls if c.error_kind == "timeout"), "api_failures": sum(1 for c in calls if c.status == "error" and c.error_kind in {"unavailable", "rate_limit", "auth"}),
                        "retries": sum(1 for c in calls if c.attempt > 1), "cache_hits": sum(1 for c in calls if c.cached),
                        "tool_calls": len(tools), "tool_success_rate": round(sum(1 for t in tools if t.status == "ok") / len(tools), 4) if tools else None},
    }


def trace_waterfall(db: Session, org_id: str, execution_id: str) -> dict:
    spans = list(db.scalars(select(Span).where(Span.organization_id == org_id, Span.execution_id == execution_id).order_by(Span.start_time)))
    if not spans:
        return {"spans": [], "total_ms": 0}
    t0 = min(utc(s.start_time) for s in spans)
    nodes = {s.id: {"id": s.id, "parent_id": s.parent_id, "name": s.name, "kind": s.kind, "status": s.status,
                    "offset_ms": round((utc(s.start_time) - t0).total_seconds() * 1000, 3), "duration_ms": s.duration_ms,
                    "attributes": s.attributes, "children": []} for s in spans}
    roots = []
    for node in nodes.values():
        parent = nodes.get(node["parent_id"])
        (parent["children"] if parent else roots).append(node)
    total = max(n["offset_ms"] + n["duration_ms"] for n in nodes.values())
    flat = sorted(nodes.values(), key=lambda n: (n["offset_ms"], n["name"]))
    return {"trace_id": spans[0].trace_id, "total_ms": round(total, 3), "tree": roots, "spans": [{k: v for k, v in n.items() if k != "children"} for n in flat]}


LATENCY_WINDOW = 5000  # latency percentiles and the quality trend use the newest N runs; counts, sums and averages use every run


def overview(db: Session, org_id: str) -> dict:
    """Dashboard numbers in a fixed, small number of SQL statements (grouped aggregates), however many runs exist.

    The earlier version loaded every execution as an ORM object and touched a lazy relationship per run (hundreds of queries per call,
    growing with history), and returned empty trend/usage lists. Do not reintroduce per-row loops here: tests/test_api.py counts statements.
    """
    from sqlalchemy import case, func

    from ..models import Agent, EvaluationResult, Workflow
    from ..models_platform import Alert, ApprovalRequest

    E = WorkflowExecution
    real = (E.organization_id == org_id, E.synthetic.is_(False))
    by_status = db.execute(select(E.status, func.count(), func.coalesce(func.sum(E.total_tokens), 0), func.coalesce(func.sum(E.estimated_cost), 0.0), func.coalesce(func.sum(E.actual_cost), 0.0)).where(*real).group_by(E.status)).all()
    total = sum(r[1] for r in by_status)
    succeeded = sum(r[1] for r in by_status if r[0] == "succeeded")
    failed = sum(r[1] for r in by_status if r[0] == "failed")
    durations = [(utc(f) - utc(st)).total_seconds() * 1000 for st, f in db.execute(
        select(E.started_at, E.finished_at).where(*real, E.started_at.is_not(None), E.finished_at.is_not(None)).order_by(E.created_at.desc()).limit(LATENCY_WINDOW))]
    avg_score = db.scalar(select(func.avg(EvaluationResult.overall_score)).join(E, E.id == EvaluationResult.execution_id).where(*real))
    daily: dict[str, list[float]] = defaultdict(list)
    for ts, score in db.execute(select(EvaluationResult.created_at, EvaluationResult.overall_score).join(E, E.id == EvaluationResult.execution_id).where(*real).order_by(EvaluationResult.created_at.desc()).limit(LATENCY_WINDOW)):
        daily[utc(ts).date().isoformat()].append(score)
    L = LLMCall
    step = (L.organization_id == org_id, L.purpose == "step")
    models = db.execute(select(L.provider, L.model, func.count(), func.coalesce(func.sum(L.input_tokens + L.output_tokens), 0), func.coalesce(func.sum(L.actual_cost), 0.0)).where(*step).group_by(L.provider, L.model)).all()
    roles = db.execute(select(L.agent_role, func.count(), func.coalesce(func.sum(case((L.status == "error", 1), else_=0)), 0), func.avg(case((L.status == "ok", L.latency_ms)))).where(*step).group_by(L.agent_role)).all()
    alerts = list(db.scalars(select(Alert).where(Alert.organization_id == org_id).order_by(Alert.created_at.desc()).limit(10)))
    latest_trace = db.scalar(select(E.trace_id).where(*real).order_by(E.created_at.desc()).limit(1))
    agents_total, agents_active = db.execute(select(func.count(Agent.id), func.coalesce(func.sum(case(((Agent.is_active.is_(True)) & (Agent.status == "active"), 1), else_=0)), 0)).where(Agent.organization_id == org_id)).one()
    return {
        "executions_total": total, "executions_succeeded": succeeded, "executions_failed": failed, "success_rate": round(succeeded / total, 3) if total else 0.0,
        "agents_total": agents_total or 0, "agents_active": int(agents_active or 0),
        "workflows_total": db.scalar(select(func.count(Workflow.id)).where(Workflow.organization_id == org_id)) or 0,
        "total_tokens": int(sum(r[2] for r in by_status)), "estimated_cost": round(float(sum(r[3] for r in by_status)), 6), "actual_cost": round(float(sum(r[4] for r in by_status)), 6),
        "avg_latency_ms": round(sum(durations) / len(durations), 2) if durations else None, "p95_latency_ms": round(percentile(durations, 95), 2) if durations else None,
        "avg_evaluation_score": round(float(avg_score), 4) if avg_score is not None else None,
        "open_alerts": db.scalar(select(func.count(Alert.id)).where(Alert.organization_id == org_id, Alert.status == "open")) or 0,
        "pending_approvals": db.scalar(select(func.count(ApprovalRequest.id)).where(ApprovalRequest.organization_id == org_id, ApprovalRequest.status == "pending")) or 0,
        "latest_trace_id": latest_trace,
        "quality_trend": [{"day": d, "avg_score": round(sum(v) / len(v), 4), "n": len(v)} for d, v in sorted(daily.items())[-14:]],
        "model_usage": [{"model": f"{p}/{m}", "calls": n, "tokens": int(tok), "cost": round(float(cost), 8)} for p, m, n, tok, cost in sorted(models, key=lambda r: -r[2])],
        "agent_performance": [{"agent": role or "n/a", "calls": n, "error_rate": round(errs / n, 4), "avg_latency_ms": round(float(lat), 2) if lat is not None else None} for role, n, errs, lat in sorted(roles, key=lambda r: -r[1])],
        "recent_incidents": [{"id": a.id, "kind": a.kind, "severity": a.severity, "title": a.title, "status": a.status, "created_at": a.created_at.isoformat()} for a in alerts],
    }