"""Relationship graph built from PostgreSQL records (agents, tools, models, workflows, datasets, executions). Optional Neo4j sync."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Agent, Organization, Workflow, WorkflowExecution
from ..models_platform import EvalDataset, EvalRun, LLMCall


def build(db: Session, org_id: str, recent_executions: int = 20) -> dict:
    nodes: dict[str, dict] = {}
    edges: list[dict] = []

    def node(kind: str, key: str, label: str, **props) -> str:
        nid = f"{kind}:{key}"
        nodes.setdefault(nid, {"id": nid, "type": kind, "label": label, **props})
        return nid

    def edge(a: str, b: str, rel: str) -> None:
        if {"from": a, "to": b, "rel": rel} not in edges:
            edges.append({"from": a, "to": b, "rel": rel})

    org = db.get(Organization, org_id)
    org_n = node("organization", org_id, org.name)
    role_agent = {}
    for a in db.scalars(select(Agent).where(Agent.organization_id == org_id)):
        an = node("agent", a.id, a.name, role=a.role)
        role_agent[a.role.lower()] = an
        edge(org_n, an, "OWNS")
        for t in a.tools_json or []:
            edge(an, node("tool", t, t), "CAN_USE")
    for wf in db.scalars(select(Workflow).where(Workflow.organization_id == org_id)):
        wn = node("workflow", wf.id, wf.name)
        edge(org_n, wn, "OWNS")
        by_key = {s.step_key: s for s in wf.steps}
        for s in wf.steps:
            an = role_agent.get(s.agent_role.lower()) or node("agent", s.agent_role, s.agent_role)
            edge(wn, an, "USES_AGENT")
            for t in s.tools or []:
                edge(an, node("tool", t, t), "CAN_USE")
            for d in (s.depends_on or []):
                prev = by_key.get(d)
                if prev:
                    pa = role_agent.get(prev.agent_role.lower()) or node("agent", prev.agent_role, prev.agent_role)
                    if pa != an:
                        edge(pa, an, "HANDS_OFF_TO")
    for m in db.execute(select(LLMCall.provider, LLMCall.model, LLMCall.agent_role).where(LLMCall.organization_id == org_id).distinct()).all():
        if m.agent_role and m.agent_role.lower() in role_agent:
            edge(role_agent[m.agent_role.lower()], node("model", f"{m.provider}/{m.model}", f"{m.provider}/{m.model}"), "USES_MODEL")
    for d in db.scalars(select(EvalDataset).where(EvalDataset.organization_id == org_id)):
        dn = node("dataset", d.id, d.name)
        for r in db.scalars(select(EvalRun).where(EvalRun.dataset_id == d.id).limit(50)):
            if r.target_type == "workflow":
                edge(dn, node("workflow", r.target_id, r.target_id), "EVALUATES")
    for e in db.scalars(select(WorkflowExecution).where(WorkflowExecution.organization_id == org_id).order_by(WorkflowExecution.created_at.desc()).limit(recent_executions)):
        edge(node("execution", e.id, e.id[:8], status=e.status), node("workflow", e.workflow_id, e.workflow_id), "EXECUTES")
    shared: dict[str, list[str]] = {}
    for ed in edges:
        if ed["rel"] == "CAN_USE":
            shared.setdefault(ed["to"], []).append(ed["from"])
    return {"nodes": list(nodes.values()), "edges": edges, "shared_tools": {t: a for t, a in shared.items() if len(a) > 1},
            "note": "Derived from PostgreSQL records; PostgreSQL remains the system of record. Neo4j sync is optional."}


def sync_to_neo4j(graph: dict) -> dict:
    s = get_settings()
    if not s.neo4j_uri:
        raise RuntimeError("NEO4J_URI is not configured")
    try:
        from neo4j import GraphDatabase  # type: ignore
    except ImportError as exc:
        raise RuntimeError("install the optional neo4j driver: pip install neo4j") from exc
    driver = GraphDatabase.driver(s.neo4j_uri, auth=(s.neo4j_user, s.neo4j_password))
    with driver.session() as session:
        for n in graph["nodes"]:
            session.run("MERGE (n:Entity {id:$id}) SET n.type=$type, n.label=$label", id=n["id"], type=n["type"], label=n["label"])
        for e in graph["edges"]:
            session.run("MATCH (a:Entity {id:$a}),(b:Entity {id:$b}) MERGE (a)-[r:REL {type:$rel}]->(b)", a=e["from"], b=e["to"], rel=e["rel"])
    driver.close()
    return {"nodes": len(graph["nodes"]), "edges": len(graph["edges"])}
