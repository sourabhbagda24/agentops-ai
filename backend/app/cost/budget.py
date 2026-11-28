"""Budget enforcement, alerts, forecasting and anomaly detection. Actual spend is tracked separately from estimates."""
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import now_utc, utc
from ..models_platform import Alert, Budget, LLMCall
from ..util import mean, stdev


@dataclass
class BudgetDecision:
    action: str = "allow"  # allow | downgrade | pause | block
    reasons: list[str] = field(default_factory=list)
    budget_ids: list[str] = field(default_factory=list)


def _window_start(period: str) -> datetime | None:
    now = datetime.now(UTC)
    if period == "day":
        return now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "month":
        return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return None


def spent(db: Session, org_id: str, budget: Budget, execution_id: str | None) -> float:
    stmt = select(func.coalesce(func.sum(LLMCall.actual_cost), 0.0)).where(LLMCall.organization_id == org_id)
    start = _window_start(budget.period)
    if start is not None:
        stmt = stmt.where(LLMCall.created_at >= start)
    elif budget.period == "execution":
        stmt = stmt.where(LLMCall.execution_id == execution_id)
    scope_filters = {"user": LLMCall.user_id, "workflow": LLMCall.workflow_id, "agent": LLMCall.agent_role}
    if budget.scope in scope_filters:
        stmt = stmt.where(scope_filters[budget.scope] == budget.scope_id)
    elif budget.scope == "execution":
        stmt = stmt.where(LLMCall.execution_id == (budget.scope_id or execution_id))
    return float(db.scalar(stmt) or 0.0)


def _applies(b: Budget, user_id: str | None, workflow_id: str | None, agent_role: str | None, execution_id: str | None) -> bool:
    return {"org": True, "user": b.scope_id == user_id, "workflow": b.scope_id == workflow_id, "agent": b.scope_id == agent_role,
            "execution": b.scope_id in (None, execution_id)}.get(b.scope, False)


def _alert(db: Session, org_id: str, b: Budget, kind: str, spent_now: float, est: float) -> None:
    key = f"budget:{b.id}:{kind}:{(_window_start(b.period) or now_utc()).date()}"
    if db.scalar(select(Alert.id).where(Alert.organization_id == org_id, Alert.dedupe_key == key)):
        return
    db.add(Alert(organization_id=org_id, kind="budget", severity="high" if kind == "exceeded" else "medium", dedupe_key=key,
                 title=f"Budget '{b.name}' {'exceeded' if kind == 'exceeded' else 'near limit'}", resource_type="budget", resource_id=b.id,
                 detail={"limit_usd": b.limit_usd, "spent_usd": round(spent_now, 8), "estimated_next_call_usd": est, "scope": b.scope, "period": b.period}))


def check(db: Session, org_id: str, *, user_id: str | None, workflow_id: str | None, agent_role: str | None, execution_id: str | None,
          est_cost: float) -> BudgetDecision:
    decision = BudgetDecision()
    rank = {"allow": 0, "downgrade": 1, "pause": 2, "block": 3}
    for b in db.scalars(select(Budget).where(Budget.organization_id == org_id, Budget.enabled.is_(True))):
        if not _applies(b, user_id, workflow_id, agent_role, execution_id):
            continue
        used = spent(db, org_id, b, execution_id)
        projected = used + est_cost
        if projected > b.limit_usd:
            _alert(db, org_id, b, "exceeded", used, est_cost)
            action = {"alert": "allow"}.get(b.action, b.action)
            decision.reasons.append(f"budget '{b.name}': projected ${projected:.6f} > limit ${b.limit_usd:.6f}")
            decision.budget_ids.append(b.id)
            if rank[action] > rank[decision.action]:
                decision.action = action
        elif projected >= b.limit_usd * b.alert_threshold:
            _alert(db, org_id, b, "threshold", used, est_cost)
    return decision


def daily_costs(db: Session, org_id: str, days: int = 30) -> list[tuple[str, float]]:
    since = now_utc() - timedelta(days=days)
    totals: dict[str, float] = defaultdict(float)
    for call in db.scalars(select(LLMCall).where(LLMCall.organization_id == org_id, LLMCall.created_at >= since)):
        totals[utc(call.created_at).date().isoformat()] += call.actual_cost
    return sorted(totals.items())


def forecast(db: Session, org_id: str, history_days: int = 30, horizon_days: int = 30) -> dict:
    series = daily_costs(db, org_id, history_days)
    values = [v for _, v in series]
    base = {"method": "ordinary least squares over daily actual spend", "history_days_with_data": len(values), "horizon_days": horizon_days,
            "assumptions": "Trend extrapolation of past priced spend; unpriced models contribute 0. This is an estimate, not a bill."}
    if len(values) < 3:
        return {**base, "available": False, "reason": "need at least 3 days of spend data"}
    n = len(values)
    xs = list(range(n))
    mx, my = mean(xs), mean(values)
    sxx = sum((x - mx) ** 2 for x in xs)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, values)) / sxx if sxx else 0.0
    intercept = my - slope * mx
    ss_tot = sum((y - my) ** 2 for y in values)
    ss_res = sum((y - (intercept + slope * x)) ** 2 for x, y in zip(xs, values))
    projected = [max(0.0, intercept + slope * (n + i)) for i in range(horizon_days)]
    return {**base, "available": True, "daily_slope_usd": round(slope, 8), "r_squared": round(1 - ss_res / ss_tot, 4) if ss_tot else None,
            "projected_total_usd": round(sum(projected), 6), "projected_monthly_usd": round(sum(projected[:30]), 6), "history": series}


def anomalies(db: Session, org_id: str, days: int = 30, z_threshold: float = 3.0) -> dict:
    series = daily_costs(db, org_id, days)
    values = [v for _, v in series]
    if len(values) < 7:
        return {"available": False, "reason": "need at least 7 days of spend data", "anomalies": []}
    found = []
    for i, (day, v) in enumerate(series):
        prior = values[:i] if i >= 6 else values[:i] + values[i + 1:]
        if len(prior) < 5:
            continue
        m, s = mean(prior), stdev(prior)
        if s > 0 and (v - m) / s >= z_threshold:
            found.append({"day": day, "cost_usd": round(v, 8), "z": round((v - m) / s, 2), "baseline_mean": round(m, 8)})
    return {"available": True, "method": f"z-score vs other days (threshold {z_threshold})", "anomalies": found}
