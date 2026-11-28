"""Cost report: where did the money and the tokens go? Grouped by purpose, model, agent role and execution, plus what the cache saved."""
from collections import defaultdict
from datetime import timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select

from ..database import session_scope
from ..models import User, now_utc
from ..models_platform import LLMCall
from ..security import require

router = APIRouter(prefix="/api/v1", tags=["cost"])


def _bucket() -> dict:
    return {"calls": 0, "cached": 0, "errors": 0, "input_tokens": 0, "output_tokens": 0, "cost": 0.0}


def _add(b: dict, r) -> None:
    b["calls"] += 1
    b["cached"] += 1 if r.cached else 0
    b["errors"] += 1 if r.status == "error" else 0
    b["input_tokens"] += r.input_tokens or 0
    b["output_tokens"] += r.output_tokens or 0
    b["cost"] += r.actual_cost or 0.0


def _rows(groups: dict, key_name: str) -> list[dict]:
    out = [{key_name: k or "-", **v, "cost": round(v["cost"], 6), "tokens": v["input_tokens"] + v["output_tokens"]} for k, v in groups.items()]
    return sorted(out, key=lambda x: (-x["cost"], -x["tokens"]))


@router.get("/cost/report")
def report(days: int = Query(default=7, ge=1, le=90), user: User = Depends(require("workflow.run"))) -> dict:
    org = user.organization_id
    since = now_utc() - timedelta(days=days)
    with session_scope(org) as db:
        calls = list(db.scalars(select(LLMCall).where(LLMCall.organization_id == org, LLMCall.created_at >= since).order_by(LLMCall.created_at.desc()).limit(20000)))
        by_purpose, by_model, by_role, by_exec = (defaultdict(_bucket) for _ in range(4))
        total = _bucket()
        paid_cost, paid_tokens = defaultdict(float), defaultdict(int)  # per model: what one token really cost us
        for r in calls:
            _add(total, r)
            _add(by_purpose[r.purpose], r)
            _add(by_model[f"{r.provider}/{r.model}"], r)
            _add(by_role[r.agent_role], r)
            if r.execution_id:
                _add(by_exec[r.execution_id], r)
            if not r.cached and r.status != "error":
                paid_cost[r.model] += r.actual_cost or 0.0
                paid_tokens[r.model] += (r.input_tokens or 0) + (r.output_tokens or 0)
        # Cache saving = tokens served from cache x the average price we actually paid per token for that model (an estimate, labelled as one).
        saved = sum(((r.input_tokens or 0) + (r.output_tokens or 0)) * (paid_cost[r.model] / paid_tokens[r.model]) for r in calls if r.cached and paid_tokens.get(r.model))
    n = total["calls"] or 1
    return {
        "days": days,
        "total": {**total, "cost": round(total["cost"], 6), "tokens": total["input_tokens"] + total["output_tokens"], "cache_hit_rate": round(total["cached"] / n, 3),
                  "error_rate": round(total["errors"] / n, 3), "cache_saving_estimate": round(saved, 6),
                  "avg_cost_per_call": round(total["cost"] / max(1, total["calls"] - total["cached"]), 6)},
        "by_purpose": _rows(by_purpose, "purpose"), "by_model": _rows(by_model, "model"), "by_role": _rows(by_role, "agent_role"),
        "top_executions": _rows(by_exec, "execution_id")[:8],
        "truncated": len(calls) >= 20000,
    }