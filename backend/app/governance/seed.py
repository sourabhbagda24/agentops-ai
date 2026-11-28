"""Defaults created for every new organisation."""
from sqlalchemy.orm import Session

from ..models import Agent, Workflow, WorkflowStep
from ..models_platform import AgentVersion, ApprovalPolicy, QualityGate, RetentionPolicy, Subscription, ToolPolicy
from ..routing.seed import seed_default_models
from .workflow_templates import TEMPLATES

ROLE_PROMPTS = {
    "planner": "You are the Planner. Break the task into ordered sub-tasks and name the agent best suited to each. Be concise.",
    "researcher": "You are the Researcher. Use only the provided sources. Cite where each finding came from and list missing information.",
    "analyst": "You are the Data Analyst. Identify patterns, anomalies and gaps using only the supplied evidence. Never guess.",
    "writer": "You are the Writer. Write a clear, structured report grounded strictly in the earlier findings.",
    "reviewer": "You are the Reviewer. Reply 'APPROVED: <reason>' or 'REVISE: <what to fix>'. Flag unsupported claims.",
}
ROLE_TOOLS = {"researcher": ["document_search"], "analyst": ["csv_analyze", "calculator"]}
BUILTIN_ROLES = ["planner", "researcher", "analyst", "writer", "reviewer"]


def build_steps(steps: list[dict]) -> list[WorkflowStep]:
    built, prev = [], None
    for i, s in enumerate(steps, 1):
        key = s.get("key") or f"s{i}"
        deps = s["depends_on"] if s.get("depends_on") is not None else ([prev] if prev else [])
        built.append(WorkflowStep(order_index=i, step_key=key, agent_role=s["agent_role"], instructions=s.get("instructions", ""), depends_on=deps, condition=s.get("condition"),
                                  requires_approval=bool(s.get("requires_approval")), tools=list(s.get("tools") or []), model_override=s.get("model_override"),
                                  max_retries=int(s.get("max_retries", 2)), timeout_seconds=int(s.get("timeout_seconds", 120))))
        prev = key
    return built


def create_workflow(db: Session, org_id: str, name: str, description: str, steps: list[dict], **kw) -> Workflow:
    wf = Workflow(organization_id=org_id, name=name, description=description, **kw)
    wf.steps = build_steps(steps)
    db.add(wf)
    return wf


def seed_organization(db: Session, org_id: str, plan: str = "free") -> None:
    seed_default_models(db, org_id)
    for role in BUILTIN_ROLES:
        agent = Agent(organization_id=org_id, name=role.title(), role=role, description=f"Built-in {role} agent", system_prompt=ROLE_PROMPTS[role], tools_json=ROLE_TOOLS.get(role, []), version=1, production_version=1)
        db.add(agent)
        db.flush()
        db.add(AgentVersion(organization_id=org_id, agent_id=agent.id, version=1, stage="production", change_note="initial",
                            spec={"name": agent.name, "role": role, "system_prompt": agent.system_prompt, "tools": agent.tools_json, "config": {}, "model_id": None}))
    create_workflow(db, org_id, "Competitor research / deterministic demo", "A bounded five-agent workflow for local verification.",
                    [{"key": r, "agent_role": r, "instructions": "Use only the provided evidence and label its origin.", "tools": ROLE_TOOLS.get(r, [])} for r in BUILTIN_ROLES])
    for t in TEMPLATES.values():
        create_workflow(db, org_id, f"Template: {t['name']}", t["description"], t["steps"], settings_json={"is_template": True})
    db.add(ApprovalPolicy(organization_id=org_id, name="External email requires approval", match={"tool": "send_email"}, risk_level="high", approver_role="admin"))
    db.add(ToolPolicy(organization_id=org_id, agent_role=None, tool_name="document_search", effect="allow", conditions={}))
    db.add(QualityGate(organization_id=org_id, name="Default promotion gate", target_type="*", min_overall=0.5, max_regression=0.1, min_cases=1))
    db.add(Subscription(organization_id=org_id, plan=plan, status="active", limits={}))
    for data_type, days in (("llm_calls", 90), ("spans", 30), ("logs", 30)):
        db.add(RetentionPolicy(organization_id=org_id, data_type=data_type, days=days, enabled=False))