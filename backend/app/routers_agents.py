import json

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .api.deps import get_or_404, ip_of
from .audit import audit
from .database import get_db
from .evaluation import datasets, runner
from .governance import versions
from .models import Agent, User
from .models_platform import AgentVersion, EvalRun
from .schemas import AgentCreate, AgentOut, AgentUpdate
from .security import get_current_user, require
from .tools.builtin import REGISTRY

router = APIRouter(prefix="/api/v1/agents", tags=["agents"])


def to_schema(agent: Agent) -> AgentOut:
    return AgentOut.model_validate({"id": agent.id, "name": agent.name, "role": agent.role, "description": agent.description, "config": json.loads(agent.config_json or "{}"),
                                    "is_active": agent.is_active, "created_at": agent.created_at, "updated_at": agent.updated_at})


def _detail(agent: Agent) -> dict:
    d = to_schema(agent).model_dump(mode="json")
    d.update(system_prompt=agent.system_prompt, tools=agent.tools_json, model_id=agent.model_id, model_tier=agent.model_tier, status=agent.status, version=agent.version,
             production_version=agent.production_version, regression_dataset_id=agent.regression_dataset_id, template_id=agent.template_id)
    return d


def _check_tools(tools: list[str]) -> None:
    unknown = [t for t in tools if t not in REGISTRY]
    if unknown:
        raise HTTPException(status_code=422, detail=f"unknown tool(s): {', '.join(unknown)}")


@router.get("", response_model=list[AgentOut])
def list_agents(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[AgentOut]:
    return [to_schema(a) for a in db.scalars(select(Agent).where(Agent.organization_id == user.organization_id).order_by(Agent.created_at))]


class AgentCreateFull(AgentCreate):
    system_prompt: str = Field(default="", max_length=20000)
    tools: list[str] = Field(default_factory=list)
    model_id: str | None = None
    model_tier: str | None = None


@router.post("", response_model=AgentOut, status_code=status.HTTP_201_CREATED)
def create_agent(payload: AgentCreateFull, request: Request, db: Session = Depends(get_db), user: User = Depends(require("agent.write"))) -> AgentOut:
    if db.scalar(select(Agent).where(Agent.organization_id == user.organization_id, Agent.name == payload.name)):
        raise HTTPException(status_code=409, detail="An agent with this name already exists")
    _check_tools(payload.tools)
    agent = Agent(organization_id=user.organization_id, name=payload.name, role=payload.role, description=payload.description, config_json=json.dumps(payload.config), system_prompt=payload.system_prompt,
                  tools_json=payload.tools, model_id=payload.model_id, model_tier=payload.model_tier, version=0)
    db.add(agent)
    db.flush()
    versions.snapshot_agent(db, agent, user.id, "created")
    audit(db, user, "agent.create", "agent", agent.id, {"name": agent.name}, ip=ip_of(request))
    db.commit()
    db.refresh(agent)
    return to_schema(agent)


@router.get("/{agent_id}")
def get_agent(agent_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    return _detail(get_or_404(db, Agent, agent_id, user.organization_id, "Agent"))


class AgentUpdateFull(AgentUpdate):
    system_prompt: str | None = Field(default=None, max_length=20000)
    tools: list[str] | None = None
    model_id: str | None = None
    model_tier: str | None = None
    regression_dataset_id: str | None = None
    status: str | None = None
    change_note: str = ""


@router.patch("/{agent_id}")
def update_agent(agent_id: str, payload: AgentUpdateFull, request: Request, db: Session = Depends(get_db), user: User = Depends(require("agent.write"))) -> dict:
    agent = get_or_404(db, Agent, agent_id, user.organization_id, "Agent")
    before = versions.agent_spec(agent)
    if payload.description is not None:
        agent.description = payload.description
    if payload.config is not None:
        agent.config_json = json.dumps(payload.config)
    if payload.system_prompt is not None:
        agent.system_prompt = payload.system_prompt
    if payload.tools is not None:
        _check_tools(payload.tools)
        agent.tools_json = payload.tools
    if payload.model_id is not None:
        agent.model_id = payload.model_id or None
    if payload.model_tier is not None:
        agent.model_tier = payload.model_tier or None
    if payload.is_active is not None:
        agent.is_active = payload.is_active
    if payload.status is not None:
        if payload.status not in ("draft", "active", "retired"):
            raise HTTPException(status_code=422, detail="status must be draft, active or retired")
        agent.status = payload.status
    if payload.regression_dataset_id is not None:
        if payload.regression_dataset_id:
            datasets.get_version(db, user.organization_id, payload.regression_dataset_id)
        agent.regression_dataset_id = payload.regression_dataset_id or None
    new_version = None
    if versions.agent_spec(agent) != before:
        new_version = versions.snapshot_agent(db, agent, user.id, payload.change_note or "updated")
    audit(db, user, "agent.update", "agent", agent.id, payload.model_dump(exclude_none=True), ip=ip_of(request))
    db.commit()
    result = _detail(agent)
    if new_version is not None and new_version.stage == "draft" and agent.regression_dataset_id:
        ds, ver = datasets.get_version(db, user.organization_id, agent.regression_dataset_id)
        run = EvalRun(organization_id=user.organization_id, dataset_id=ds.id, dataset_version=ver.version, target_type="agent", target_id=agent.id, target_version=new_version.version, evaluator="lexical",
                      config={}, status="pending", created_by=user.id)
        db.add(run)
        db.commit()
        runner.execute_run(run.id, user.organization_id, user.id)
        db.refresh(run)
        result["regression_run"] = {"id": run.id, "gate": run.gate, "summary": run.summary}
    return result


@router.get("/{agent_id}/versions")
def agent_versions(agent_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    get_or_404(db, Agent, agent_id, user.organization_id, "Agent")
    return [{"version": v.version, "stage": v.stage, "canary_percent": v.canary_percent, "change_note": v.change_note, "spec": v.spec, "created_at": v.created_at}
            for v in db.scalars(select(AgentVersion).where(AgentVersion.agent_id == agent_id).order_by(AgentVersion.version.desc()))]


class PromoteRequest(BaseModel):
    version: int
    stage: str = "production"
    canary_percent: int = 10
    note: str = ""


@router.post("/{agent_id}/promote")
def promote_agent(agent_id: str, payload: PromoteRequest, db: Session = Depends(get_db), user: User = Depends(require("release.promote"))) -> dict:
    get_or_404(db, Agent, agent_id, user.organization_id, "Agent")
    try:
        rel = versions.promote(db, user.organization_id, user.id, "agent", agent_id, payload.version, payload.stage, payload.canary_percent, payload.note)
    except versions.PromotionBlocked as exc:
        raise HTTPException(status_code=409, detail={"message": str(exc), "gate": exc.gate}) from exc
    audit(db, user, "agent.promote", "agent", agent_id, payload.model_dump())
    db.commit()
    return {"release_id": rel.id, "stage": rel.stage, "version": rel.version, "canary_percent": rel.canary_percent, "gate": rel.gate_result}


@router.get("/{agent_id}/memory")
def get_memory(agent_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    return get_or_404(db, Agent, agent_id, user.organization_id, "Agent").memory_json


@router.put("/{agent_id}/memory")
def put_memory(agent_id: str, memory: dict, db: Session = Depends(get_db), user: User = Depends(require("agent.write"))) -> dict:
    agent = get_or_404(db, Agent, agent_id, user.organization_id, "Agent")
    if len(json.dumps(memory)) > 50_000:
        raise HTTPException(status_code=413, detail="agent memory limited to 50KB")
    agent.memory_json = memory
    db.commit()
    return agent.memory_json
