"""Model cascade: try the cheapest model first, and only pay for a bigger one when the cheap answer fails a quick check.

The check is supplied by the caller (for example "the answer cites a real source"). If no cheaper model exists, or the cheap call
itself fails, the normal routing runs unchanged, so a cascade can only save money, never block a request."""
from typing import Callable

from sqlalchemy import select

from ..database import session_scope
from ..models_platform import ModelConfig
from ..providers.registry import provider_available
from .gateway import CallContext, GatewayResult, call_llm

TIER_RANK = {"small": 0, "medium": 1, "large": 2}


def cheapest_model_ref(org_id: str) -> str | None:
    """provider/model of the smallest-tier enabled model whose provider is usable (None if there is nothing to cascade from)."""
    with session_scope(org_id) as db:
        models = [m for m in db.scalars(select(ModelConfig).where(ModelConfig.organization_id == org_id, ModelConfig.enabled.is_(True))) if not m.is_evaluator and provider_available(m.provider, org_id, db)]
        if len({m.tier for m in models}) < 2:
            return None  # one tier only: nothing cheaper to try first
        best = min(models, key=lambda m: (TIER_RANK.get(m.tier, 1), (m.price_in_per_1m or 0) + (m.price_out_per_1m or 0)))
        return f"{best.provider}/{best.model_name}"


def cascade_call(ctx: CallContext, *, ok: Callable[[str], bool], enabled: bool = True, **kwargs) -> tuple[GatewayResult, dict]:
    info: dict = {"enabled": enabled, "escalated": False, "first_model": None, "extra_cost": 0.0}
    try:
        ref = cheapest_model_ref(ctx.org_id) if enabled else None
    except Exception:  # model table unreadable: fall back to normal routing
        ref = None
    if ref:
        try:
            first = call_llm(ctx, model_override=ref, **kwargs)
            info["first_model"] = getattr(first.model, "model_name", ref)
            if ok(first.response.text or ""):
                return first, info
            info["escalated"], info["extra_cost"] = True, float(getattr(first, "actual_cost", 0) or 0)
        except Exception:  # the cheap attempt must never be what makes a request fail
            info["first_model"] = ref
    return call_llm(ctx, **kwargs), info