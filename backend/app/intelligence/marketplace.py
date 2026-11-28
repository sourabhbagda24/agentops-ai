"""Agent template marketplace: built-in + organisation templates with versioning, validation and approval."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Agent
from ..models_platform import AgentTemplate, EvalRun, TemplateVersion
from ..tools.builtin import REGISTRY

HIGH_RISK_TOOLS = {"python_sandbox", "send_email"}
BUILTIN = [
    ("research-agent", "Research Agent", "research", "researcher", "You research strictly from provided sources, cite each finding and list what is missing.", ["document_search"]),
    ("data-analyst-agent", "Data Analyst Agent", "analytics", "data_analyst", "You analyse tabular data, report statistics and flag anomalies. Never invent numbers.", ["csv_analyze", "calculator"]),
    ("sql-agent", "SQL Agent", "analytics", "data_analyst", "You answer questions by writing a single read-only SELECT query and explaining the result.", ["sql_query"]),
    ("customer-support-agent", "Customer Support Agent", "support", "writer", "You draft polite replies grounded in company policy documents. Escalate refunds to a human.", ["document_search"]),
    ("report-generator-agent", "Report Generator Agent", "writing", "writer", "You turn findings into a structured executive report with headings and a summary.", []),
    ("code-review-agent", "Code Review Agent", "engineering", "reviewer", "You review code changes for bugs, security issues and clarity. Be specific and concise.", ["calculator"]),
    ("document-processing-agent", "Document Processing Agent", "documents", "researcher", "You extract and summarise key passages from uploaded documents with citations.", ["document_search"]),
]


class TemplateError(Exception):
    pass


def validate_spec(spec: dict) -> list[str]:
    problems = []
    for k in ("name", "role", "system_prompt"):
        if not str(spec.get(k, "")).strip():
            problems.append(f"missing '{k}'")
    for t in spec.get("tools", []):
        if t not in REGISTRY:
            problems.append(f"unknown tool '{t}'")
    return problems


def seed_builtin(db: Session) -> None:
    for slug, name, cat, role, prompt, tools in BUILTIN:
        if db.scalar(select(AgentTemplate.id).where(AgentTemplate.slug == slug, AgentTemplate.organization_id.is_(None))):
            continue
        t = AgentTemplate(slug=slug, name=name, description=name, category=cat, visibility="public", status="approved", builtin=True)
        db.add(t)
        db.flush()
        db.add(TemplateVersion(template_id=t.id, version=1, spec={"name": name, "role": role, "system_prompt": prompt, "tools": tools, "config": {}}, changelog="built-in"))
    db.commit()


def publish(db: Session, org_id: str, user_id: str | None, slug: str, spec: dict, description: str = "", category: str = "general", visibility: str = "org", changelog: str = "") -> AgentTemplate:
    problems = validate_spec(spec)
    if problems:
        raise TemplateError("; ".join(problems))
    t = db.scalar(select(AgentTemplate).where(AgentTemplate.organization_id == org_id, AgentTemplate.slug == slug))
    if t is None:
        t = AgentTemplate(organization_id=org_id, slug=slug, name=spec["name"], description=description, category=category, visibility=visibility, status="pending", created_by=user_id)
        db.add(t)
        db.flush()
        version = 1
    else:
        version = t.current_version + 1
        t.current_version, t.status = version, "pending"  # new version needs re-approval
    db.add(TemplateVersion(template_id=t.id, version=version, spec=spec, changelog=changelog))
    db.commit()
    return t


def import_template(db: Session, org_id: str, user_id: str | None, template_id: str, user_role: str, name: str | None = None) -> Agent:
    t = db.get(AgentTemplate, template_id)
    if not t or (t.organization_id not in (None, org_id) and t.visibility != "public"):
        raise TemplateError("template not found")
    if t.status != "approved":
        raise TemplateError("template is not approved")
    spec = db.scalar(select(TemplateVersion).where(TemplateVersion.template_id == t.id, TemplateVersion.version == t.current_version)).spec
    risky = HIGH_RISK_TOOLS & set(spec.get("tools", []))
    if risky and user_role not in ("admin", "owner"):
        raise TemplateError(f"template requests high-risk tools ({', '.join(sorted(risky))}); an admin must import it")
    agent_name = name or spec["name"]
    if db.scalar(select(Agent.id).where(Agent.organization_id == org_id, Agent.name == agent_name)):
        raise TemplateError("an agent with this name already exists")
    from ..governance.versions import snapshot_agent

    agent = Agent(organization_id=org_id, name=agent_name, role=spec["role"], description=t.description, system_prompt=spec["system_prompt"], tools_json=list(spec.get("tools", [])), template_id=t.id)
    db.add(agent)
    db.flush()
    snapshot_agent(db, agent, user_id, f"imported from template {t.slug} v{t.current_version}")
    t.imports += 1
    db.commit()
    return agent


def performance(db: Session, template_id: str) -> dict:
    agent_ids = [a.id for a in db.scalars(select(Agent).where(Agent.template_id == template_id))]
    runs = list(db.scalars(select(EvalRun).where(EvalRun.target_type == "agent", EvalRun.target_id.in_(agent_ids), EvalRun.status == "completed"))) if agent_ids else []
    scores = [r.summary.get("overall") for r in runs if r.summary.get("overall") is not None]
    return {"template_id": template_id, "imported_agents": len(agent_ids), "evaluation_runs": len(runs), "mean_overall_score": round(sum(scores) / len(scores), 4) if scores else None,
            "note": "Computed from evaluation runs of agents imported from this template; None until such runs exist."}
