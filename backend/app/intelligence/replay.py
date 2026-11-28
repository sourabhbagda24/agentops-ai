"""Replay executions from recorded LLM + tool results (no provider calls, no side effects) and compare runs."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Workflow, WorkflowExecution
from ..models_platform import LLMCall, ToolCall
from ..orchestration import service
from ..util import cosine


def replay(db: Session, org_id: str, user_id: str | None, source_id: str) -> WorkflowExecution:
    src = db.scalar(select(WorkflowExecution).where(WorkflowExecution.id == source_id, WorkflowExecution.organization_id == org_id))
    if not src:
        raise service.ServiceError("execution not found", 404)
    wf = db.get(Workflow, src.workflow_id)
    recorded: dict[str, str] = {}
    for c in db.scalars(select(LLMCall).where(LLMCall.execution_id == src.id, LLMCall.status.in_(["ok", "cached"])).order_by(LLMCall.created_at)):
        if c.response_text:
            recorded[c.prompt_hash] = c.response_text
            recorded[f"{c.step_key}:{c.agent_role}"] = c.response_text
    tools = {f"{t.step_key}:{t.tool_name}": t.result for t in db.scalars(select(ToolCall).where(ToolCall.execution_id == src.id, ToolCall.status == "ok"))}
    ex = service.create_execution(db, org_id=org_id, user_id=user_id, workflow=wf, input_text=src.input_text, mode="replay", synthetic=src.synthetic, parent_execution_id=src.id,
                                  extra_context=src.state_json.get("extra_context", []), recorded_llm=recorded, recorded_tools=tools)
    return ex


def compare(db: Session, org_id: str, a_id: str, b_id: str) -> dict:
    def load(eid):
        e = db.scalar(select(WorkflowExecution).where(WorkflowExecution.id == eid, WorkflowExecution.organization_id == org_id))
        if not e:
            raise service.ServiceError("execution not found", 404)
        return e

    a, b = load(a_id), load(b_id)
    steps_a = {ev.step_key: ev for ev in a.events if ev.event_type.startswith("agent.")}
    steps_b = {ev.step_key: ev for ev in b.events if ev.event_type.startswith("agent.")}
    rows, first = [], None
    for key in dict.fromkeys([*steps_a, *steps_b]):
        ea, eb = steps_a.get(key), steps_b.get(key)
        sim = round(cosine(ea.message, eb.message), 4) if ea and eb else None
        same = bool(ea and eb and ea.event_type == eb.event_type and ea.message == eb.message)
        if not same and first is None:
            first = key
        rows.append({"step": key, "a_status": ea.event_type if ea else None, "b_status": eb.event_type if eb else None, "similarity": sim, "identical": same,
                     "tokens_a": ea.tokens if ea else None, "tokens_b": eb.tokens if eb else None})
    return {"a": {"id": a.id, "status": a.status, "failure_class": a.failure_class}, "b": {"id": b.id, "status": b.status, "failure_class": b.failure_class},
            "first_divergent_step": first, "steps": rows, "output_similarity": round(cosine(a.output_text, b.output_text), 4) if a.output_text and b.output_text else None,
            "status_changed": a.status != b.status}
