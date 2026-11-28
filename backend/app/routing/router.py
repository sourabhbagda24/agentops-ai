"""Model routing: task-aware, quality-weighted, cost/latency-aware, with fallback chain.
The cheapest model is never selected automatically: quality dominates the utility and tier floors apply."""
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import EvaluationResult
from ..models_platform import LLMCall, ModelConfig, RoutingDecision
from ..providers.pricing import estimate_call_cost
from ..providers.registry import provider_available
from ..reliability.circuit_breaker import breaker
from ..reliability.ratelimit import MemoryLimiter
from ..util import estimate_tokens, mean

TIER_ORDER = {"small": 0, "medium": 1, "large": 2}
ASSUMED_QUALITY = {"small": 0.5, "medium": 0.7, "large": 0.85}  # explicit, flagged placeholders used only when no data exists
MIN_SAMPLES = 3
WEIGHTS = {"quality": 0.6, "cost": 0.25, "latency": 0.15}
_HARD = ("reason", "derive", "prove", "multi-step", "trade-off", "tradeoff", "strategy", "architecture", "legal", "diagnos", "optimi")
_SIMPLE = ("classify", "categorize", "categorise", "label", "extract", "yes or no", "true or false")
ROLE_TASK = {"planner": "planning", "researcher": "research", "analyst": "analysis", "data_analyst": "analysis", "writer": "writing", "reviewer": "verification"}

_model_limiter = MemoryLimiter()


def classify_task(role: str, instructions: str, prompt: str) -> tuple[str, str]:
    text = f"{instructions} {prompt}".lower()
    task = "classification" if any(k in text for k in _SIMPLE) and role not in ROLE_TASK else ROLE_TASK.get(role.lower(), "general")
    tokens = estimate_tokens(text)
    if task == "classification" or (tokens < 120 and not any(k in text for k in _HARD)):
        complexity = "low"
    elif tokens > 1500 or any(k in text for k in _HARD):
        complexity = "high"
    else:
        complexity = "medium"
    if task == "verification" and complexity == "low":
        complexity = "medium"
    return task, complexity


@dataclass
class Candidate:
    model: ModelConfig
    quality: float
    quality_source: str  # measured|prior|assumed
    est_cost: float
    priced: bool
    score: float = 0.0
    excluded: str | None = None


@dataclass
class RoutingChoice:
    model: ModelConfig | None
    fallbacks: list[ModelConfig] = field(default_factory=list)
    task_type: str = "general"
    complexity: str = "medium"
    reason: str = ""
    candidates: list[dict] = field(default_factory=list)


def measured_quality(db: Session, org_id: str, model: ModelConfig) -> tuple[float | None, int]:
    rows = db.execute(
        select(EvaluationResult.overall_score).join(LLMCall, LLMCall.execution_id == EvaluationResult.execution_id)
        .where(LLMCall.organization_id == org_id, LLMCall.provider == model.provider, LLMCall.model == model.model_name, LLMCall.purpose == "step")
        .distinct()
    ).all()
    scores = [r[0] for r in rows]
    return (mean(scores), len(scores)) if len(scores) >= MIN_SAMPLES else (None, len(scores))


def _allowed_tiers(task: str, complexity: str) -> list[str]:
    if task == "verification" or complexity == "high":
        return ["large", "medium"] if complexity == "high" else ["large", "medium"]
    if complexity == "medium":
        return ["medium", "large"]
    return ["small", "medium", "large"]


def select_model(db: Session, org_id: str, role: str, instructions: str, prompt: str, constraints: dict | None = None,
                 exclude: set[str] | None = None, expected_output_tokens: int = 512) -> RoutingChoice:
    constraints = constraints or {}
    exclude = exclude or set()
    task, complexity = classify_task(role, instructions, prompt)
    models = [m for m in db.scalars(select(ModelConfig).where(ModelConfig.organization_id == org_id, ModelConfig.enabled.is_(True))) if not m.is_evaluator or task == "verification"]
    tiers = _allowed_tiers(task, complexity)
    cands: list[Candidate] = []
    for m in models:
        if m.id in exclude or not provider_available(m.provider, org_id, db):
            continue
        q, n = measured_quality(db, org_id, m)
        if q is not None:
            quality, source = q, "measured"
        elif m.quality_prior is not None:
            quality, source = m.quality_prior, "prior"
        else:
            quality, source = ASSUMED_QUALITY.get(m.tier, 0.6), "assumed"
        cost = estimate_call_cost(m, prompt, expected_output_tokens)
        c = Candidate(m, quality, source, cost.amount, cost.priced)
        if m.tier not in tiers and not (m.is_evaluator and task == "verification"):
            c.excluded = f"tier {m.tier} below requirement for {task}/{complexity}"
        elif breaker.status(f"{m.provider}/{m.model_name}") == "open":
            c.excluded = "circuit open"
        elif constraints.get("max_cost") is not None and c.priced and c.est_cost > constraints["max_cost"]:
            c.excluded = "exceeds max_cost"
        elif constraints.get("max_latency_ms") is not None and m.avg_latency_ms and m.avg_latency_ms > constraints["max_latency_ms"]:
            c.excluded = "exceeds max_latency_ms"
        elif constraints.get("min_quality") is not None and quality < constraints["min_quality"]:
            c.excluded = "below min_quality"
        cands.append(c)
    eligible = [c for c in cands if not c.excluded]
    max_cost = max((c.est_cost for c in eligible), default=0.0) or 1.0
    max_lat = max((c.model.avg_latency_ms or 0 for c in eligible), default=0.0) or 1.0
    for c in eligible:
        c.score = (WEIGHTS["quality"] * c.quality - WEIGHTS["cost"] * (c.est_cost / max_cost if max_cost else 0)
                   - WEIGHTS["latency"] * ((c.model.avg_latency_ms or 0) / max_lat))
        if task == "verification" and c.model.is_evaluator:
            c.score += 0.2  # prefer a dedicated evaluator model for verification
    eligible.sort(key=lambda c: (-c.score, TIER_ORDER.get(c.model.tier, 1)))
    summary = [{"model_id": c.model.id, "model": f"{c.model.provider}/{c.model.model_name}", "tier": c.model.tier, "quality": round(c.quality, 3),
                "quality_source": c.quality_source, "est_cost": c.est_cost, "priced": c.priced, "score": round(c.score, 4), "excluded": c.excluded} for c in cands]
    if not eligible:
        return RoutingChoice(None, [], task, complexity, "no eligible model (check enabled models, credentials, constraints)", summary)
    best = eligible[0]
    reason = f"{task}/{complexity}: chose {best.model.provider}/{best.model.model_name} (quality {best.quality:.2f} [{best.quality_source}], score {best.score:.3f})"
    if best.quality_source == "assumed":
        reason += "; no measured quality yet, using tier-based placeholder"
    if not best.priced:
        reason += "; model is unpriced so cost was not considered"
    return RoutingChoice(best.model, [c.model for c in eligible[1:4]], task, complexity, reason, summary)


def cheaper_alternative(db: Session, org_id: str, current: ModelConfig, role: str, instructions: str, prompt: str, min_quality: float = 0.0) -> ModelConfig | None:
    """Cheaper model that still satisfies the task's tier floor and min quality (never just the cheapest)."""
    current_cost = estimate_call_cost(current, prompt).amount
    choice = select_model(db, org_id, role, instructions, prompt, {"min_quality": min_quality}, exclude={current.id})
    viable = [m for m in ([choice.model] if choice.model else []) + choice.fallbacks if m]
    cheaper = [m for m in viable if estimate_call_cost(m, prompt).priced and estimate_call_cost(m, prompt).amount < current_cost]
    return min(cheaper, key=lambda m: estimate_call_cost(m, prompt).amount) if cheaper else None


def within_rate_limit(model: ModelConfig) -> bool:
    if not model.rpm_limit:
        return True
    return _model_limiter.hit(f"model:{model.id}", model.rpm_limit, 60).allowed


def persist_decision(db: Session, org_id: str, execution_id: str | None, step_key: str | None, choice: RoutingChoice, constraints: dict) -> None:
    db.add(RoutingDecision(organization_id=org_id, execution_id=execution_id, step_key=step_key, task_type=choice.task_type, complexity=choice.complexity,
                           chosen_model_id=choice.model.id if choice.model else None, candidates=choice.candidates,
                           fallback_chain=[m.id for m in choice.fallbacks], constraints=constraints, reason=choice.reason))
