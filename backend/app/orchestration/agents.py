"""Resolve the effective agent spec (prompt, tools, model preference) per role, honouring versions and canary routing."""
import hashlib
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Agent
from ..models_platform import AgentVersion, ModelConfig

DEFAULT_TOOLS = {"researcher": ["document_search"], "analyst": ["csv_analyze", "calculator"], "data_analyst": ["csv_analyze", "calculator", "sql_query"]}


@dataclass
class AgentSpec:
    role: str
    system_prompt: str = ""
    tools: list[str] = field(default_factory=list)
    model_override: str | None = None
    version: int = 1
    agent_id: str | None = None
    canary: bool = False


def _pick_version(db: Session, agent: Agent, execution_id: str) -> tuple[int, bool]:
    canary = db.scalar(select(AgentVersion).where(AgentVersion.agent_id == agent.id, AgentVersion.stage == "canary").order_by(AgentVersion.version.desc()))
    if canary and canary.canary_percent > 0:
        bucket = int(hashlib.sha256(execution_id.encode()).hexdigest(), 16) % 100
        if bucket < canary.canary_percent:
            return canary.version, True
    return (agent.production_version or agent.version), False


def resolve_specs(db: Session, org_id: str, execution_id: str) -> dict[str, AgentSpec]:
    specs: dict[str, AgentSpec] = {}
    for agent in db.scalars(select(Agent).where(Agent.organization_id == org_id, Agent.is_active.is_(True), Agent.status != "retired")):
        version, canary = _pick_version(db, agent, execution_id)
        spec_row = db.scalar(select(AgentVersion).where(AgentVersion.agent_id == agent.id, AgentVersion.version == version))
        data = spec_row.spec if spec_row else {}
        model_ref = data.get("model_id", agent.model_id)
        override = None
        if model_ref:
            m = db.get(ModelConfig, model_ref)
            override = m.id if m else None
        specs.setdefault(agent.role.lower(), AgentSpec(
            role=agent.role.lower(), system_prompt=data.get("system_prompt", agent.system_prompt),
            tools=list(data.get("tools", agent.tools_json) or DEFAULT_TOOLS.get(agent.role.lower(), [])), model_override=override,
            version=version, agent_id=agent.id, canary=canary))
    return specs
