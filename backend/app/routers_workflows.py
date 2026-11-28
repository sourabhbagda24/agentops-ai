import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from .api.deps import ip_of
from .audit import audit
from .config import get_settings
from .database import get_db, session_scope
from .governance.seed import build_steps, create_workflow
from .governance.workflow_templates import TEMPLATES
from .intelligence import replay as replay_mod
from .models import User, Workflow, WorkflowExecution
from .models_platform import ApprovalRequest, ExecutionLog, Feedback, WorkflowVersion
from .observability import stats
from .orchestration import service, stream_hub
from .schemas import ExecuteRequest, ExecutionOut, MetricsOut, WorkflowCreate, WorkflowOut
from .security import get_current_user, require
from .tools.builtin import REGISTRY

router = APIRouter(prefix="/api/v1", tags=["workflows"])
_WF = [selectinload(Workflow.steps)]
_EX = [selectinload(WorkflowExecution.events), selectinload(WorkflowExecution.evaluation)]


def _steps_payload(payload: WorkflowCreate) -> list[dict]:
    steps, prev = [], None
    for i, s in enumerate(payload.steps, 1):
        key = s.key or f"s{i}"
        deps = s.depends_on if s.depends_on is not None else ([prev] if prev else [])
        bad = [t for t in s.tools if t not in REGISTRY]
        if bad:
            raise HTTPException(status_code=422, detail=f"unknown tool(s) in step '{key}': {', '.join(bad)}")
        steps.append({**s.model_dump(), "key": key, "depends_on": deps})
        prev = key
    service.validate_steps([{"key": s["key"], "depends_on": s["depends_on"], "condition": s.get("condition")} for s in steps])
    return steps


def _snapshot(db: Session, wf: Workflow, user: User) -> None:
    db.add(WorkflowVersion(organization_id=wf.organization_id, workflow_id=wf.id, version=wf.version, created_by=user.id, stage="production",
                           snapshot={"name": wf.name, "steps": [{"key": s.step_key, "agent_role": s.agent_role, "instructions": s.instructions, "depends_on": s.depends_on, "condition": s.condition, "tools": s.tools} for s in wf.steps]}))


@router.get("/workflows", response_model=list[WorkflowOut])
def list_workflows(include_templates: bool = True, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[Workflow]:
    rows = list(db.scalars(select(Workflow).options(*_WF).where(Workflow.organization_id == user.organization_id).order_by(Workflow.created_at.desc())))
    return rows if include_templates else [w for w in rows if not (w.settings_json or {}).get("is_template")]


@router.post("/workflows", response_model=WorkflowOut, status_code=status.HTTP_201_CREATED)
def create_workflow_ep(payload: WorkflowCreate, request: Request, db: Session = Depends(get_db), user: User = Depends(require("workflow.write"))) -> Workflow:
    if db.scalar(select(Workflow).where(Workflow.organization_id == user.organization_id, Workflow.name == payload.name)):
        raise HTTPException(status_code=409, detail="A workflow with this name already exists")
    wf = create_workflow(db, user.organization_id, payload.name, payload.description, _steps_payload(payload), max_revisions=payload.max_revisions, budget_usd=payload.budget_usd, sla_seconds=payload.sla_seconds)
    _set_notify(wf, payload.notify_email)
    db.flush()
    _snapshot(db, wf, user)
    audit(db, user, "workflow.create", "workflow", wf.id, {"name": wf.name}, ip=ip_of(request))
    db.commit()
    return db.scalar(select(Workflow).options(*_WF).where(Workflow.id == wf.id))


def _set_notify(wf: Workflow, email: str | None) -> None:
    cfg = dict(wf.settings_json or {})
    if email:
        cfg["notify_email"] = str(email)
    else:
        cfg.pop("notify_email", None)
    wf.settings_json = cfg  # reassign so SQLAlchemy sees the JSON change


@router.get("/workflows/{workflow_id}", response_model=WorkflowOut)
def get_workflow(workflow_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> Workflow:
    wf = db.scalar(select(Workflow).options(*_WF).where(Workflow.id == workflow_id, Workflow.organization_id == user.organization_id))
    if not wf:
        raise HTTPException(status_code=404, detail="Workflow not found")
    return wf


@router.put("/workflows/{workflow_id}", response_model=WorkflowOut)
def replace_workflow(workflow_id: str, payload: WorkflowCreate, db: Session = Depends(get_db), user: User = Depends(require("workflow.write"))) -> Workflow:
    wf = db.scalar(select(Workflow).options(*_WF).where(Workflow.id == workflow_id, Workflow.organization_id == user.organization_id))
    if not wf:
        raise HTTPException(status_code=404, detail="Workflow not found")
    steps = _steps_payload(payload)
    wf.steps.clear()
    db.flush()
    wf.steps.extend(build_steps(steps))
    wf.name, wf.description, wf.max_revisions, wf.budget_usd, wf.sla_seconds, wf.version = payload.name, payload.description, payload.max_revisions, payload.budget_usd, payload.sla_seconds, wf.version + 1
    _set_notify(wf, payload.notify_email)
    db.flush()
    _snapshot(db, wf, user)
    audit(db, user, "workflow.update", "workflow", wf.id)
    db.commit()
    return db.scalar(select(Workflow).options(*_WF).where(Workflow.id == wf.id))


@router.get("/workflow-templates")
def workflow_templates(user: User = Depends(get_current_user)) -> list[dict]:
    return [{"slug": k, "name": v["name"], "description": v["description"], "steps": v["steps"]} for k, v in TEMPLATES.items()]


@router.post("/workflow-templates/{slug}/instantiate", response_model=WorkflowOut, status_code=201)
def instantiate_template(slug: str, name: str | None = None, db: Session = Depends(get_db), user: User = Depends(require("workflow.write"))) -> Workflow:
    t = TEMPLATES.get(slug)
    if not t:
        raise HTTPException(status_code=404, detail="Template not found")
    wf_name = name or t["name"]
    if db.scalar(select(Workflow).where(Workflow.organization_id == user.organization_id, Workflow.name == wf_name)):
        raise HTTPException(status_code=409, detail="A workflow with this name already exists")
    wf = create_workflow(db, user.organization_id, wf_name, t["description"], t["steps"])
    db.flush()
    _snapshot(db, wf, user)
    db.commit()
    return db.scalar(select(Workflow).options(*_WF).where(Workflow.id == wf.id))


# ------------------------------------------------------------------ executions
@router.post("/workflows/{workflow_id}/execute", response_model=ExecutionOut)
def execute_workflow(workflow_id: str, payload: ExecuteRequest, request: Request, wait: bool | None = None, db: Session = Depends(get_db), user: User = Depends(require("workflow.run"))):
    wf = db.scalar(select(Workflow).options(*_WF).where(Workflow.id == workflow_id, Workflow.organization_id == user.organization_id, Workflow.status == "active"))
    if not wf:
        raise HTTPException(status_code=404, detail="Workflow not found")
    key = payload.idempotency_key or request.headers.get("Idempotency-Key")
    execution = service.create_execution(db, org_id=user.organization_id, user_id=user.id, workflow=wf, input_text=payload.input_text, idempotency_key=key)
    audit(db, user, "execution.start", "execution", execution.id, {"workflow": wf.name}, ip=ip_of(request))
    db.commit()
    if execution.status == "queued":
        inline = get_settings().execution_mode == "inline" or bool(wait)
        if inline:
            from .orchestration.engine import run_execution

            run_execution(execution.id)
        else:
            service.dispatch(execution.id)
            from fastapi.responses import JSONResponse

            fresh = db.scalar(select(WorkflowExecution).options(*_EX).where(WorkflowExecution.id == execution.id))
            return JSONResponse(status_code=202, content=json.loads(ExecutionOut.model_validate(fresh).model_dump_json()))
    db.expire_all()
    return db.scalar(select(WorkflowExecution).options(*_EX).where(WorkflowExecution.id == execution.id))


def _get_exec(db: Session, org_id: str, execution_id: str) -> WorkflowExecution:
    e = db.scalar(select(WorkflowExecution).options(*_EX).where(WorkflowExecution.id == execution_id, WorkflowExecution.organization_id == org_id))
    if not e:
        raise HTTPException(status_code=404, detail="Execution not found")
    return e


@router.get("/executions", response_model=list[ExecutionOut])
def list_executions(status_filter: str | None = Query(default=None, alias="status"), workflow_id: str | None = None, mode: str | None = None, limit: int = 50, offset: int = 0,
                    db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[WorkflowExecution]:
    stmt = select(WorkflowExecution).options(*_EX).where(WorkflowExecution.organization_id == user.organization_id)
    if status_filter:
        stmt = stmt.where(WorkflowExecution.status == status_filter)
    if workflow_id:
        stmt = stmt.where(WorkflowExecution.workflow_id == workflow_id)
    if mode:
        stmt = stmt.where(WorkflowExecution.mode == mode)
    return list(db.scalars(stmt.order_by(WorkflowExecution.created_at.desc()).limit(min(max(limit, 1), 200)).offset(max(offset, 0))))


@router.get("/executions/{execution_id}", response_model=ExecutionOut)
def get_execution(execution_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> WorkflowExecution:
    return _get_exec(db, user.organization_id, execution_id)


@router.get("/executions/{execution_id}/trace")
def execution_trace(execution_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    _get_exec(db, user.organization_id, execution_id)
    return stats.trace_waterfall(db, user.organization_id, execution_id)


@router.get("/executions/{execution_id}/logs")
def execution_logs(execution_id: str, level: str | None = None, limit: int = 200, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    _get_exec(db, user.organization_id, execution_id)
    q = select(ExecutionLog).where(ExecutionLog.execution_id == execution_id, ExecutionLog.organization_id == user.organization_id)
    if level:
        q = q.where(ExecutionLog.level == level.upper())
    return [{"time": r.created_at, "level": r.level, "step": r.step_key, "message": r.message, "fields": r.fields, "exc_type": r.exc_type} for r in db.scalars(q.order_by(ExecutionLog.created_at).limit(min(limit, 1000)))]


@router.get("/executions/{execution_id}/stream")
async def stream_execution(execution_id: str, request: Request, user: User = Depends(get_current_user)):
    org = user.organization_id

    def snapshot(after: int):
        with session_scope(org) as s:
            e = s.scalar(select(WorkflowExecution).options(selectinload(WorkflowExecution.events)).where(WorkflowExecution.id == execution_id, WorkflowExecution.organization_id == org))
            if not e:
                return None
            return e.status, [{"sequence": ev.sequence, "event_type": ev.event_type, "step_key": ev.step_key, "agent_role": ev.agent_role, "message": ev.message[:500], "tokens": ev.tokens} for ev in e.events if ev.sequence > after]

    first = snapshot(0)
    if first is None:
        raise HTTPException(status_code=404, detail="Execution not found")

    async def gen():
        last, last_tok, idle = 0, 0, 0
        while True:
            snap = snapshot(last)
            status_now, events = snap
            terminal = status_now in ("succeeded", "failed", "cancelled", "rejected", "paused", "awaiting_approval")
            # token events (STREAM_TOKENS=true, same process only). Read AFTER the status: everything published before a terminal status is complete by then.
            for tok in stream_hub.read(execution_id, last_tok):
                last_tok = tok["seq"]
                yield f"event: {tok['type']}\ndata: {json.dumps({k: v for k, v in tok.items() if k not in ('seq', 'type')})}\n\n"
            for ev in events:
                last = ev["sequence"]
                yield f"event: step\ndata: {json.dumps(ev)}\n\n"
            if terminal or await request.is_disconnected():
                yield f"event: status\ndata: {json.dumps({'status': status_now})}\n\n"
                return
            idle += 1
            if idle > 600:
                return
            await asyncio.sleep(0.25)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


@router.post("/executions/{execution_id}/cancel", response_model=ExecutionOut)
def cancel_execution(execution_id: str, db: Session = Depends(get_db), user: User = Depends(require("workflow.run"))):
    e = _get_exec(db, user.organization_id, execution_id)
    service.request_cancel(db, e)
    audit(db, user, "execution.cancel", "execution", e.id)
    db.commit()
    return _get_exec(db, user.organization_id, execution_id)


@router.post("/executions/{execution_id}/pause", response_model=ExecutionOut)
def pause_execution(execution_id: str, db: Session = Depends(get_db), user: User = Depends(require("workflow.run"))):
    e = _get_exec(db, user.organization_id, execution_id)
    service.request_pause(db, e)
    return _get_exec(db, user.organization_id, execution_id)


@router.post("/executions/{execution_id}/resume", response_model=ExecutionOut)
def resume_execution(execution_id: str, db: Session = Depends(get_db), user: User = Depends(require("workflow.run"))):
    e = _get_exec(db, user.organization_id, execution_id)
    pending = db.scalar(select(ApprovalRequest.id).where(ApprovalRequest.execution_id == e.id, ApprovalRequest.status == "pending"))
    if pending:
        raise HTTPException(status_code=409, detail="execution is waiting for an approval decision")
    service.resume(db, e)
    audit(db, user, "execution.resume", "execution", e.id)
    db.commit()
    db.expire_all()
    return _get_exec(db, user.organization_id, execution_id)


@router.post("/executions/{execution_id}/replay", response_model=ExecutionOut, status_code=201)
def replay_execution(execution_id: str, db: Session = Depends(get_db), user: User = Depends(require("replay.run"))):
    _get_exec(db, user.organization_id, execution_id)
    ex = replay_mod.replay(db, user.organization_id, user.id, execution_id)
    from .orchestration.engine import run_execution

    run_execution(ex.id)
    audit(db, user, "execution.replay", "execution", ex.id, {"source": execution_id})
    db.commit()
    db.expire_all()
    return _get_exec(db, user.organization_id, ex.id)


@router.get("/executions/{execution_id}/compare/{other_id}")
def compare_executions(execution_id: str, other_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    return replay_mod.compare(db, user.organization_id, execution_id, other_id)


class FeedbackIn(BaseModel):
    rating: int = Field(ge=1, le=5)
    comment: str = Field(default="", max_length=5000)
    corrected_output: str | None = Field(default=None, max_length=60000)
    tags: list[str] = Field(default_factory=list)


@router.post("/executions/{execution_id}/feedback", status_code=201)
def add_feedback(execution_id: str, payload: FeedbackIn, db: Session = Depends(get_db), user: User = Depends(require("feedback.write"))) -> dict:
    _get_exec(db, user.organization_id, execution_id)
    fb = Feedback(organization_id=user.organization_id, execution_id=execution_id, user_id=None if getattr(user, "is_api_key", False) else user.id, rating=payload.rating, comment=payload.comment,
                  corrected_output=payload.corrected_output, tags=payload.tags)
    db.add(fb)
    db.commit()
    return {"id": fb.id}


@router.get("/feedback")
def list_feedback(execution_id: str | None = None, limit: int = 100, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    q = select(Feedback).where(Feedback.organization_id == user.organization_id)
    if execution_id:
        q = q.where(Feedback.execution_id == execution_id)
    return [{"id": f.id, "execution_id": f.execution_id, "rating": f.rating, "comment": f.comment, "corrected_output": f.corrected_output, "tags": f.tags, "created_at": f.created_at}
            for f in db.scalars(q.order_by(Feedback.created_at.desc()).limit(min(limit, 500)))]


@router.get("/metrics/overview", response_model=MetricsOut)
def overview_metrics(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> MetricsOut:
    from .observability import stats

    return MetricsOut(**stats.overview(db, user.organization_id))