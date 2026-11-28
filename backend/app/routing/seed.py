"""Default model registry for a new organisation. Only free local mock models are seeded: real model prices
must be supplied by the operator (see config/models.example.json) and are never guessed."""
from sqlalchemy.orm import Session

from ..models_platform import ModelConfig

DEFAULT_MODELS = [
    ("mock-small", "small", False), ("mock-medium", "medium", False), ("mock-large", "large", False), ("mock-judge", "large", True),
]


def seed_default_models(db: Session, org_id: str) -> None:
    for name, tier, is_eval in DEFAULT_MODELS:
        db.add(ModelConfig(organization_id=org_id, provider="mock", model_name=name, display_name=f"Mock {name.split('-')[1]}", tier=tier,
                           is_evaluator=is_eval, price_in_per_1m=0.0, price_out_per_1m=0.0, context_window=32000, avg_latency_ms=1.0,
                           capabilities=["text", "json"] if is_eval else ["text"]))
