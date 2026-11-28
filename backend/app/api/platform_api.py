"""Models & routing, budgets & cost analytics, alerts."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..audit import audit
from ..cost import budget as budget_mod
from ..database import get_db
from ..models import User
from ..models_platform import Alert, Budget, CacheEntry, LLMCall, ModelConfig, RoutingDecision
from ..observability import stats
from ..providers.registry import SUPPORTED, get_provider, provider_available
from ..reliability.circuit_breaker import breaker
from ..routing import router as model_router
from ..security import get_current_user, require
from .deps import get_or_404

router = APIRouter(prefix="/api/v1", tags=["models-cost"])


def _model(m: ModelConfig) -> dict:
    return {"id": m.id, "provider": m.provider, "model_name": m.model_name, "display_name": m.display_name, "tier": m.tier, "is_evaluator": m.is_evaluator, "enabled": m.enabled,
            "price_in_per_1m": m.price_in_per_1m, "price_out_per_1m": m.price_out_per_1m, "priced": m.price_in_per_1m is not None and m.price_out_per_1m is not None, "context_window": m.context_window,
            "rpm_limit": m.rpm_limit, "avg_latency_ms": m.avg_latency_ms, "quality_prior": m.quality_prior, "capabilities": m.capabilities, "circuit": breaker.status(f"{m.provider}/{m.model_name}")}


class ModelIn(BaseModel):
    provider: str
    model_name: str = Field(min_length=1, max_length=120)
    display_name: str = ""
    tier: str = Field(default="medium", pattern="^(small|medium|large)$")
    is_evaluator: bool = False
    enabled: bool = True
    price_in_per_1m: float | None = Field(default=None, ge=0, description="USD per 1M input tokens. Leave empty if unknown: the model is then reported as unpriced.")
    price_out_per_1m: float | None = Field(default=None, ge=0)
    context_window: int | None = None
    rpm_limit: int | None = Field(default=None, ge=1)
    avg_latency_ms: float | None = None
    quality_prior: float | None = Field(default=None, ge=0, le=1)
    capabilities: list[str] = Field(default_factory=lambda: ["text"])


@router.get("/providers")
def providers(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    return [{"provider": p, "configured": provider_available(p, user.organization_id, db)} for p in SUPPORTED]


@router.get("/models")
def list_models(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    return [_model(m) for m in db.scalars(select(ModelConfig).where(ModelConfig.organization_id == user.organization_id).order_by(ModelConfig.tier, ModelConfig.model_name))]


@router.post("/models", status_code=201)
def create_model(payload: ModelIn, db: Session = Depends(get_db), user: User = Depends(require("model.write"))) -> dict:
    if payload.provider not in SUPPORTED:
        raise HTTPException(status_code=422, detail=f"provider must be one of {SUPPORTED}")
    if db.scalar(select(ModelConfig.id).where(ModelConfig.organization_id == user.organization_id, ModelConfig.provider == payload.provider, ModelConfig.model_name == payload.model_name)):
        raise HTTPException(status_code=409, detail="model already registered")
    m = ModelConfig(organization_id=user.organization_id, **payload.model_dump())
    db.add(m)
    audit(db, user, "model.create", "model", detail=payload.model_dump())
    db.commit()
    return _model(m)


@router.patch("/models/{model_id}")
def update_model(model_id: str, payload: dict, db: Session = Depends(get_db), user: User = Depends(require("model.write"))) -> dict:
    m = get_or_404(db, ModelConfig, model_id, user.organization_id, "Model")
    allowed = {"display_name", "tier", "is_evaluator", "enabled", "price_in_per_1m", "price_out_per_1m", "context_window", "rpm_limit", "avg_latency_ms", "quality_prior", "capabilities"}
    for k, v in payload.items():
        if k in allowed:
            setattr(m, k, v)
    audit(db, user, "model.update", "model", m.id, payload)
    db.commit()
    return _model(m)


@router.post("/models/import", status_code=201)
def import_models(payload: dict, db: Session = Depends(get_db), user: User = Depends(require("model.write"))) -> dict:
    """Import a model registry JSON ({"models": [ModelIn...]}) - e.g. config/models.example.json with *your* verified prices."""
    created = updated = 0
    for raw in payload.get("models", []):
        data = ModelIn(**raw)
        m = db.scalar(select(ModelConfig).where(ModelConfig.organization_id == user.organization_id, ModelConfig.provider == data.provider, ModelConfig.model_name == data.model_name))
        if m:
            for k, v in data.model_dump().items():
                setattr(m, k, v)
            updated += 1
        else:
            db.add(ModelConfig(organization_id=user.organization_id, **data.model_dump()))
            created += 1
    audit(db, user, "model.import", "model", detail={"created": created, "updated": updated})
    db.commit()
    return {"created": created, "updated": updated}


@router.post("/models/{model_id}/health")
def model_health(model_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    m = get_or_404(db, ModelConfig, model_id, user.organization_id, "Model")
    ok = provider_available(m.provider, user.organization_id, db) and get_provider(m.provider, user.organization_id, db).health()
    m.health = {"ok": ok, "checked_by": "credential/config presence (no paid call is made)"}
    db.commit()
    return {**m.health, "circuit": breaker.status(f"{m.provider}/{m.model_name}")}


class RoutePreview(BaseModel):
    role: str = "writer"
    instructions: str = ""
    prompt: str
    constraints: dict = Field(default_factory=dict)


@router.post("/routing/preview")
def route_preview(payload: RoutePreview, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    c = model_router.select_model(db, user.organization_id, payload.role, payload.instructions, payload.prompt, payload.constraints)
    return {"chosen": _model(c.model) if c.model else None, "fallbacks": [m.model_name for m in c.fallbacks], "task_type": c.task_type, "complexity": c.complexity, "reason": c.reason, "candidates": c.candidates}


@router.get("/routing/decisions")
def routing_decisions(execution_id: str | None = None, limit: int = 100, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    q = select(RoutingDecision).where(RoutingDecision.organization_id == user.organization_id)
    if execution_id:
        q = q.where(RoutingDecision.execution_id == execution_id)
    return [{"id": r.id, "execution_id": r.execution_id, "step": r.step_key, "task_type": r.task_type, "complexity": r.complexity, "chosen_model_id": r.chosen_model_id, "reason": r.reason,
             "candidates": r.candidates, "created_at": r.created_at} for r in db.scalars(q.order_by(RoutingDecision.created_at.desc()).limit(min(limit, 500)))]


@router.get("/models/comparison")
def model_comparison(days: int = 30, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    out = []
    for m in db.scalars(select(ModelConfig).where(ModelConfig.organization_id == user.organization_id)):
        calls = list(db.scalars(select(LLMCall).where(LLMCall.organization_id == user.organization_id, LLMCall.provider == m.provider, LLMCall.model == m.model_name, LLMCall.purpose == "step")))
        ok = [c for c in calls if c.status in ("ok",)]
        q, n = model_router.measured_quality(db, user.organization_id, m)
        lat = sorted(c.latency_ms for c in ok)
        out.append({"model": f"{m.provider}/{m.model_name}", "tier": m.tier, "calls": len(calls), "error_rate": round(sum(c.status == "error" for c in calls) / len(calls), 4) if calls else None,
                    "latency_p50_ms": lat[len(lat) // 2] if lat else None, "latency_p95_ms": lat[int(len(lat) * 0.95) - 1] if len(lat) >= 2 else (lat[0] if lat else None), "measured_quality": q, "quality_samples": n,
                    "actual_cost_usd": round(sum(c.actual_cost for c in calls), 8), "priced": m.price_in_per_1m is not None})
    return out


# ---------------------------------------------------------------- budgets / cost
class BudgetIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    scope: str = Field(pattern="^(org|user|workflow|agent|execution)$")
    scope_id: str | None = None
    period: str = Field(default="month", pattern="^(execution|day|month)$")
    limit_usd: float = Field(gt=0)
    action: str = Field(default="block", pattern="^(block|pause|downgrade|alert)$")
    alert_threshold: float = Field(default=0.8, gt=0, le=1)
    enabled: bool = True


@router.get("/budgets")
def list_budgets(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    out = []
    for b in db.scalars(select(Budget).where(Budget.organization_id == user.organization_id)):
        used = budget_mod.spent(db, user.organization_id, b, None) if b.period != "execution" else None
        out.append({"id": b.id, "name": b.name, "scope": b.scope, "scope_id": b.scope_id, "period": b.period, "limit_usd": b.limit_usd, "action": b.action, "alert_threshold": b.alert_threshold,
                    "enabled": b.enabled, "spent_usd": used})
    return out


@router.post("/budgets", status_code=201)
def create_budget(payload: BudgetIn, db: Session = Depends(get_db), user: User = Depends(require("budget.write"))) -> dict:
    if payload.scope in ("user", "workflow", "agent") and not payload.scope_id:
        raise HTTPException(status_code=422, detail=f"scope '{payload.scope}' needs scope_id")
    b = Budget(organization_id=user.organization_id, **payload.model_dump())
    db.add(b)
    audit(db, user, "budget.create", "budget", detail=payload.model_dump())
    db.commit()
    return {"id": b.id}


@router.patch("/budgets/{budget_id}")
def update_budget(budget_id: str, payload: dict, db: Session = Depends(get_db), user: User = Depends(require("budget.write"))) -> dict:
    b = get_or_404(db, Budget, budget_id, user.organization_id, "Budget")
    for k in ("limit_usd", "action", "alert_threshold", "enabled", "name"):
        if k in payload:
            setattr(b, k, payload[k])
    audit(db, user, "budget.update", "budget", b.id, payload)
    db.commit()
    return {"id": b.id}


@router.delete("/budgets/{budget_id}", status_code=204)
def delete_budget(budget_id: str, db: Session = Depends(get_db), user: User = Depends(require("budget.write"))) -> None:
    db.delete(get_or_404(db, Budget, budget_id, user.organization_id, "Budget"))
    db.commit()


@router.get("/cost/summary")
def cost_summary(days: int = 30, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    s = stats.summary(db, user.organization_id, days)
    return {"window_days": days, "cost": s["cost"], "tokens": s["tokens"]}


@router.get("/cost/forecast")
def cost_forecast(history_days: int = 30, horizon_days: int = 30, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    return budget_mod.forecast(db, user.organization_id, history_days, horizon_days)


@router.get("/cost/anomalies")
def cost_anomalies(days: int = 30, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    return budget_mod.anomalies(db, user.organization_id, days)


@router.get("/cost/cache")
def cache_stats(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    org = user.organization_id
    entries = db.scalar(select(func.count(CacheEntry.id)).where(CacheEntry.organization_id == org)) or 0
    hits = db.scalar(select(func.coalesce(func.sum(CacheEntry.hits), 0)).where(CacheEntry.organization_id == org)) or 0
    saved_tokens = db.scalar(select(func.coalesce(func.sum(CacheEntry.hits * (CacheEntry.input_tokens + CacheEntry.output_tokens)), 0)).where(CacheEntry.organization_id == org)) or 0
    dup = db.scalar(select(func.count()).select_from(select(LLMCall.prompt_hash).where(LLMCall.organization_id == org, LLMCall.status == "ok", LLMCall.prompt_hash != "").group_by(LLMCall.prompt_hash).having(func.count() > 1).subquery())) or 0
    return {"entries": entries, "hits": hits, "tokens_saved": saved_tokens, "duplicate_prompts_observed": dup}


@router.get("/alerts")
def list_alerts(status: str | None = None, kind: str | None = None, limit: int = 100, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    q = select(Alert).where(Alert.organization_id == user.organization_id)
    if status:
        q = q.where(Alert.status == status)
    if kind:
        q = q.where(Alert.kind == kind)
    return [{"id": a.id, "kind": a.kind, "severity": a.severity, "title": a.title, "status": a.status, "detail": a.detail, "resource_type": a.resource_type, "resource_id": a.resource_id, "created_at": a.created_at}
            for a in db.scalars(q.order_by(Alert.created_at.desc()).limit(min(limit, 500)))]


@router.post("/alerts/{alert_id}/ack")
def ack_alert(alert_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    a = get_or_404(db, Alert, alert_id, user.organization_id, "Alert")
    a.status = "acknowledged"
    db.commit()
    return {"id": a.id, "status": a.status}
