"""Agent / prompt versioning, release promotion with quality gates, and canary rollout."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Agent
from ..models_platform import AgentVersion, EvalRun, PromptVersion, Release


class PromotionBlocked(Exception):
    def __init__(self, message: str, gate: dict | None = None) -> None:
        super().__init__(message)
        self.gate = gate


def agent_spec(agent: Agent) -> dict:
    return {"name": agent.name, "role": agent.role, "system_prompt": agent.system_prompt, "tools": agent.tools_json, "config": __import__("json").loads(agent.config_json or "{}"),
            "model_id": agent.model_id, "model_tier": agent.model_tier}


def snapshot_agent(db: Session, agent: Agent, user_id: str | None, note: str = "") -> AgentVersion:
    """Create a new version from the agent's current fields. Without a regression dataset it goes straight to production."""
    agent.version = (db.scalar(select(AgentVersion.version).where(AgentVersion.agent_id == agent.id).order_by(AgentVersion.version.desc())) or 0) + 1
    gated = bool(agent.regression_dataset_id)
    stage = "draft" if gated else "production"
    db.add(ver := AgentVersion(organization_id=agent.organization_id, agent_id=agent.id, version=agent.version, spec=agent_spec(agent), stage=stage, change_note=note, created_by=user_id))
    if not gated:
        _archive_previous(db, agent.id, "production", agent.version)
        agent.production_version = agent.version
    return ver


def _archive_previous(db: Session, agent_id: str, stage: str, keep_version: int) -> None:
    for v in db.scalars(select(AgentVersion).where(AgentVersion.agent_id == agent_id, AgentVersion.stage == stage, AgentVersion.version != keep_version)):
        v.stage = "archived"


def latest_gate(db: Session, org_id: str, target_type: str, target_id: str, version: int) -> EvalRun | None:
    return db.scalar(select(EvalRun).where(EvalRun.organization_id == org_id, EvalRun.target_type == target_type, EvalRun.target_id == target_id, EvalRun.target_version == version,
                                           EvalRun.status == "completed").order_by(EvalRun.created_at.desc()))


def promote(db: Session, org_id: str, user_id: str | None, target_type: str, target_id: str, version: int, stage: str, canary_percent: int = 0, note: str = "") -> Release:
    if stage not in ("canary", "production"):
        raise PromotionBlocked("stage must be canary or production")
    if target_type == "agent":
        row = db.scalar(select(AgentVersion).where(AgentVersion.agent_id == target_id, AgentVersion.version == version, AgentVersion.organization_id == org_id))
    else:
        row = db.scalar(select(PromptVersion).where(PromptVersion.id == target_id, PromptVersion.organization_id == org_id))
    if row is None:
        raise PromotionBlocked(f"{target_type} version not found")
    agent = db.get(Agent, target_id) if target_type == "agent" else None
    run = latest_gate(db, org_id, target_type, target_id, version)
    from ..models_platform import QualityGate

    gate_defined = db.scalar(select(QualityGate.id).where(QualityGate.organization_id == org_id, QualityGate.target_type.in_([target_type, "*"]),
                                                          (QualityGate.target_id.is_(None)) | (QualityGate.target_id == target_id)).limit(1)) is not None
    needs_gate = bool(agent and agent.regression_dataset_id) or target_type != "agent" or gate_defined
    if needs_gate:
        if run is None:
            raise PromotionBlocked("promotion blocked: no completed evaluation run exists for this version")
        if not run.gate.get("passed", False):
            raise PromotionBlocked("promotion blocked: quality gate failed", run.gate)
    row.stage = stage
    if target_type == "agent":
        if stage == "production":
            _archive_previous(db, target_id, "production", version)
            agent.production_version = version
        else:
            row.canary_percent = max(1, min(100, canary_percent or 10))
    rel = Release(organization_id=org_id, target_type=target_type, target_id=target_id, version=version, stage=stage, canary_percent=row.canary_percent if hasattr(row, "canary_percent") else 0,
                  eval_run_id=run.id if run else None, gate_result=run.gate if run else {}, promoted_by=user_id, note=note)
    db.add(rel)
    db.commit()
    return rel
