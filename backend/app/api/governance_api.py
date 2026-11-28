"""Approvals (human-in-the-loop), policies, security events, audit, retention, deletion, lineage, schedules, SLA, workspaces, billing."""
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..audit import audit
from ..config import get_settings
from ..database import get_db, session_scope
from ..governance import compliance, scheduling, stripe_billing
from ..governance.plans import PLANS
from ..models import Organization, User, Workflow, WorkflowExecution, now_utc, utc
from ..models_platform import (
    ApprovalPolicy,
    ApprovalRequest,
    AuditLog,
    DeletionRequest,
    Feedback,
    RetentionPolicy,
    Schedule,
    SecurityEvent,
    SLAPolicy,
    Subscription,
    ToolPolicy,
    UsageRecord,
    Workspace,
)
from ..orchestration import service
from ..orchestration.engine import run_execution
from ..security import ROLE_RANK, get_current_user, require
from ..tools.builtin import REGISTRY
from .deps import get_or_404, ip_of

router = APIRouter(prefix="/api/v1", tags=["governance"])


# ------------------------------------------------------------------ approvals
def _approval(a: ApprovalRequest) -> dict:
    return {"id": a.id, "execution_id": a.execution_id, "step_key": a.step_key, "kind": a.kind, "title": a.title, "risk_level": a.risk_level, "status": a.status, "approver_role": a.approver_role,
            "payload": a.payload, "comment": a.comment, "decided_by": a.decided_by, "decided_at": a.decided_at, "escalated": a.escalated, "created_at": a.created_at}


@router.get("/approvals")
def list_approvals(status: str | None = "pending", db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    q = select(ApprovalRequest).where(ApprovalRequest.organization_id == user.organization_id)
    if status:
        q = q.where(ApprovalRequest.status == status)
    return [_approval(a) for a in db.scalars(q.order_by(ApprovalRequest.created_at.desc()).limit(200))]


class DecisionIn(BaseModel):
    approve: bool
    comment: str = Field(default="", max_length=2000)


@router.post("/approvals/{approval_id}/decide")
def decide_approval(approval_id: str, payload: DecisionIn, request: Request, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    a = get_or_404(db, ApprovalRequest, approval_id, user.organization_id, "Approval request")
    if ROLE_RANK.get(user.role, -1) < ROLE_RANK.get(a.approver_role, 3):
        raise HTTPException(status_code=403, detail=f"this request requires the '{a.approver_role}' role")
    if a.status != "pending":
        raise HTTPException(status_code=409, detail=f"request already {a.status}")
    a.status = "approved" if payload.approve else "rejected"
    a.decided_by, a.decided_at, a.comment = user.id, now_utc(), payload.comment
    audit(db, user, "approval.decide", "approval", a.id, {"approved": payload.approve, "comment": payload.comment, "kind": a.kind}, ip=ip_of(request))
    ex = db.get(WorkflowExecution, a.execution_id) if a.execution_id else None
    resumed = None
    if ex and ex.status == "awaiting_approval":
        if not payload.approve:
            ex.status, ex.finished_at = "rejected", now_utc()
        else:
            other_pending = db.scalar(select(func.count(ApprovalRequest.id)).where(ApprovalRequest.execution_id == ex.id, ApprovalRequest.status == "pending", ApprovalRequest.id != a.id))
            if not other_pending:
                ex.status, ex.queued_at = "queued", now_utc()
                resumed = ex.id
    db.commit()
    if resumed:
        if get_settings().execution_mode == "inline":
            run_execution(resumed)
        else:
            service.dispatch(resumed)
    db.expire_all()
    return {**_approval(a), "execution_status": db.get(WorkflowExecution, a.execution_id).status if a.execution_id else None}


@router.post("/approvals/escalate-due")
def escalate_due(db: Session = Depends(get_db), user: User = Depends(require("approval.decide"))) -> dict:
    n = 0
    for a in db.scalars(select(ApprovalRequest).where(ApprovalRequest.organization_id == user.organization_id, ApprovalRequest.status == "pending", ApprovalRequest.escalated.is_(False), ApprovalRequest.escalate_at.is_not(None))):
        if utc(a.escalate_at) <= now_utc() and a.escalate_to_role:
            a.approver_role, a.escalated = a.escalate_to_role, True
            n += 1
    db.commit()
    return {"escalated": n}


class CorrectionIn(BaseModel):
    corrected_output: str = Field(min_length=1, max_length=60000)
    comment: str = ""


@router.post("/executions/{execution_id}/correct")
def correct_output(execution_id: str, payload: CorrectionIn, db: Session = Depends(get_db), user: User = Depends(require("feedback.write"))) -> dict:
    e = get_or_404(db, WorkflowExecution, execution_id, user.organization_id, "Execution")
    db.add(Feedback(organization_id=user.organization_id, execution_id=e.id, user_id=None if getattr(user, "is_api_key", False) else user.id, rating=3, comment=payload.comment or "human correction", corrected_output=payload.corrected_output, tags=["correction"]))
    audit(db, user, "execution.correct", "execution", e.id)
    db.commit()
    return {"execution_id": e.id, "stored": True, "note": "Correction stored as feedback; the original output is preserved."}


# ------------------------------------------------------------------ policies
class ToolPolicyIn(BaseModel):
    agent_role: str | None = None
    tool_name: str
    effect: str = Field(pattern="^(allow|deny|approval)$")
    conditions: dict = Field(default_factory=dict)


@router.get("/policies/tools")
def list_tool_policies(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    return [{"id": p.id, "agent_role": p.agent_role, "tool_name": p.tool_name, "effect": p.effect, "conditions": p.conditions} for p in db.scalars(select(ToolPolicy).where(ToolPolicy.organization_id == user.organization_id))]


@router.post("/policies/tools", status_code=201)
def create_tool_policy(payload: ToolPolicyIn, db: Session = Depends(get_db), user: User = Depends(require("policy.write"))) -> dict:
    if payload.tool_name not in REGISTRY:
        raise HTTPException(status_code=422, detail="unknown tool")
    p = ToolPolicy(organization_id=user.organization_id, **payload.model_dump())
    db.add(p)
    audit(db, user, "policy.tool.create", "tool_policy", detail=payload.model_dump())
    db.commit()
    return {"id": p.id}


@router.delete("/policies/tools/{policy_id}", status_code=204)
def delete_tool_policy(policy_id: str, db: Session = Depends(get_db), user: User = Depends(require("policy.write"))) -> None:
    db.delete(get_or_404(db, ToolPolicy, policy_id, user.organization_id, "Policy"))
    audit(db, user, "policy.tool.delete", "tool_policy", policy_id)
    db.commit()


class ApprovalPolicyIn(BaseModel):
    name: str
    match: dict = Field(default_factory=dict)
    risk_level: str = "medium"
    approver_role: str = "admin"
    escalate_after_minutes: int | None = Field(default=None, ge=1)
    escalate_to_role: str | None = None
    enabled: bool = True


@router.get("/policies/approvals")
def list_approval_policies(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    return [{"id": p.id, "name": p.name, "match": p.match, "risk_level": p.risk_level, "approver_role": p.approver_role, "escalate_after_minutes": p.escalate_after_minutes,
             "escalate_to_role": p.escalate_to_role, "enabled": p.enabled} for p in db.scalars(select(ApprovalPolicy).where(ApprovalPolicy.organization_id == user.organization_id))]


@router.post("/policies/approvals", status_code=201)
def create_approval_policy(payload: ApprovalPolicyIn, db: Session = Depends(get_db), user: User = Depends(require("policy.write"))) -> dict:
    if payload.approver_role not in ROLE_RANK:
        raise HTTPException(status_code=422, detail="unknown approver_role")
    p = ApprovalPolicy(organization_id=user.organization_id, **payload.model_dump())
    db.add(p)
    audit(db, user, "policy.approval.create", "approval_policy", detail=payload.model_dump())
    db.commit()
    return {"id": p.id}


@router.delete("/policies/approvals/{policy_id}", status_code=204)
def delete_approval_policy(policy_id: str, db: Session = Depends(get_db), user: User = Depends(require("policy.write"))) -> None:
    db.delete(get_or_404(db, ApprovalPolicy, policy_id, user.organization_id, "Policy"))
    db.commit()


@router.get("/security/events")
def security_events(kind: str | None = None, limit: int = 100, db: Session = Depends(get_db), user: User = Depends(require("security.read"))) -> list[dict]:
    q = select(SecurityEvent).where(SecurityEvent.organization_id == user.organization_id)
    if kind:
        q = q.where(SecurityEvent.kind == kind)
    return [{"id": e.id, "kind": e.kind, "severity": e.severity, "execution_id": e.execution_id, "step": e.step_key, "blocked": e.blocked, "detail": e.detail, "created_at": e.created_at}
            for e in db.scalars(q.order_by(SecurityEvent.created_at.desc()).limit(min(limit, 500)))]


class ScanIn(BaseModel):
    text: str = Field(max_length=50000)


@router.post("/security/scan")
def scan_text(payload: ScanIn, user: User = Depends(get_current_user)) -> dict:
    from ..guardrails import injection, redaction

    masked, findings = redaction.mask(payload.text)
    inj = injection.scan(payload.text)
    return {"prompt_injection": {"score": inj.score, "flagged": inj.flagged, "matches": inj.matches}, "sensitive": [{"kind": f.kind, "category": f.category} for f in findings], "masked_text": masked}


# ------------------------------------------------------------------ audit & compliance
@router.get("/audit/logs")
def audit_logs(action: str | None = None, limit: int = 100, offset: int = 0, db: Session = Depends(get_db), user: User = Depends(require("audit.read"))) -> list[dict]:
    q = select(AuditLog).where(AuditLog.organization_id == user.organization_id)
    if action:
        q = q.where(AuditLog.action == action)
    return [{"id": a.id, "time": a.created_at, "actor_id": a.actor_id, "actor_type": a.actor_type, "action": a.action, "resource_type": a.resource_type, "resource_id": a.resource_id, "ip": a.ip, "detail": a.detail}
            for a in db.scalars(q.order_by(AuditLog.created_at.desc()).limit(min(limit, 500)).offset(offset))]


@router.get("/audit/export")
def audit_export(fmt: str = "json", db: Session = Depends(get_db), user: User = Depends(require("audit.read"))) -> Response:
    body = compliance.audit_export(db, user.organization_id, fmt)
    return Response(content=body, media_type="text/csv" if fmt == "csv" else "application/json", headers={"Content-Disposition": f"attachment; filename=audit.{fmt}"})


@router.get("/executions/{execution_id}/lineage")
def lineage(execution_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    get_or_404(db, WorkflowExecution, execution_id, user.organization_id, "Execution")
    return compliance.lineage(db, user.organization_id, execution_id)


class RetentionIn(BaseModel):
    data_type: str = Field(pattern="^(executions|llm_calls|spans|logs|audit|documents)$")
    days: int = Field(ge=1, le=3650)
    enabled: bool = True


@router.get("/governance/retention")
def get_retention(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    return [{"data_type": r.data_type, "days": r.days, "enabled": r.enabled} for r in db.scalars(select(RetentionPolicy).where(RetentionPolicy.organization_id == user.organization_id))]


@router.put("/governance/retention")
def put_retention(payload: RetentionIn, db: Session = Depends(get_db), user: User = Depends(require("retention.write"))) -> dict:
    r = db.scalar(select(RetentionPolicy).where(RetentionPolicy.organization_id == user.organization_id, RetentionPolicy.data_type == payload.data_type))
    if r is None:
        r = RetentionPolicy(organization_id=user.organization_id, data_type=payload.data_type, days=payload.days)
        db.add(r)
    r.days, r.enabled = payload.days, payload.enabled
    audit(db, user, "retention.put", "retention_policy", detail=payload.model_dump())
    db.commit()
    return payload.model_dump()


@router.post("/governance/retention/apply")
def apply_retention(db: Session = Depends(get_db), user: User = Depends(require("retention.write"))) -> dict:
    report = compliance.apply_retention(db, user.organization_id)
    audit(db, user, "retention.apply", "retention_policy", detail=report)
    db.commit()
    return report


class DeletionIn(BaseModel):
    subject_type: str = Field(pattern="^(user|execution|document)$")
    subject_id: str


@router.post("/governance/deletions", status_code=201)
def request_deletion(payload: DeletionIn, db: Session = Depends(get_db), user: User = Depends(require("data.delete"))) -> dict:
    org = user.organization_id
    req = DeletionRequest(organization_id=org, subject_type=payload.subject_type, subject_id=payload.subject_id, requested_by=user.id)
    db.add(req)
    if payload.subject_type == "user":
        report = compliance.delete_user_data(db, org, payload.subject_id)
    elif payload.subject_type == "execution":
        report = {"executions_deleted": compliance.delete_executions(db, org, [payload.subject_id])}
    else:
        report = {"documents_deleted": compliance.delete_documents(db, org, [payload.subject_id])}
    req.status, req.executed_at, req.report = "completed", now_utc(), report
    audit(db, user, "data.delete", payload.subject_type, payload.subject_id, report)
    db.commit()
    return {"id": req.id, "status": req.status, "report": report}


@router.get("/governance/settings")
def get_settings_ep(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    org = db.get(Organization, user.organization_id)
    return {"name": org.name, "plan": org.plan, "settings": org.settings_json}


@router.patch("/governance/settings")
def patch_settings(payload: dict, db: Session = Depends(get_db), user: User = Depends(require("governance.write"))) -> dict:
    allowed = {"mask_pii", "injection_action", "privacy_notice"}
    org = db.get(Organization, user.organization_id)
    org.settings_json = {**org.settings_json, **{k: v for k, v in payload.items() if k in allowed}}
    audit(db, user, "governance.settings", "organization", org.id, payload)
    db.commit()
    return org.settings_json


# ------------------------------------------------------------------ schedules, SLA, workspaces, billing
class ScheduleIn(BaseModel):
    workflow_id: str
    name: str
    cron: str | None = None
    interval_minutes: int | None = Field(default=None, ge=1)
    input_text: str = Field(min_length=5, max_length=20000)


@router.post("/schedules", status_code=201)
def create_schedule(payload: ScheduleIn, db: Session = Depends(get_db), user: User = Depends(require("schedule.write"))) -> dict:
    get_or_404(db, Workflow, payload.workflow_id, user.organization_id, "Workflow")
    try:
        nxt = scheduling.next_run(payload.cron, payload.interval_minutes)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    s = Schedule(organization_id=user.organization_id, workflow_id=payload.workflow_id, name=payload.name, cron=payload.cron, interval_minutes=payload.interval_minutes, input_text=payload.input_text, next_run_at=nxt)
    db.add(s)
    audit(db, user, "schedule.create", "schedule", detail=payload.model_dump())
    db.commit()
    return {"id": s.id, "next_run_at": nxt}


@router.get("/schedules")
def list_schedules(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    return [{"id": s.id, "workflow_id": s.workflow_id, "name": s.name, "cron": s.cron, "interval_minutes": s.interval_minutes, "enabled": s.enabled, "next_run_at": s.next_run_at, "last_run_at": s.last_run_at,
             "last_execution_id": s.last_execution_id} for s in db.scalars(select(Schedule).where(Schedule.organization_id == user.organization_id))]


@router.patch("/schedules/{schedule_id}")
def toggle_schedule(schedule_id: str, payload: dict, db: Session = Depends(get_db), user: User = Depends(require("schedule.write"))) -> dict:
    s = get_or_404(db, Schedule, schedule_id, user.organization_id, "Schedule")
    if "enabled" in payload:
        s.enabled = bool(payload["enabled"])
    db.commit()
    return {"id": s.id, "enabled": s.enabled}


@router.post("/schedules/tick")
def tick(user: User = Depends(require("schedule.write"))) -> dict:
    return {"fired": scheduling.tick_schedules()}


class SLAIn(BaseModel):
    workflow_id: str | None = None
    target_seconds: int = Field(ge=1)
    target_percent: float = Field(default=95.0, gt=0, le=100)


@router.post("/sla/policies", status_code=201)
def create_sla(payload: SLAIn, db: Session = Depends(get_db), user: User = Depends(require("governance.write"))) -> dict:
    p = SLAPolicy(organization_id=user.organization_id, **payload.model_dump())
    db.add(p)
    db.commit()
    return {"id": p.id}


class WorkspaceIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    description: str = ""


@router.post("/workspaces", status_code=201)
def create_workspace(payload: WorkspaceIn, db: Session = Depends(get_db), user: User = Depends(require("org.manage"))) -> dict:
    if db.scalar(select(Workspace.id).where(Workspace.organization_id == user.organization_id, Workspace.name == payload.name)):
        raise HTTPException(status_code=409, detail="workspace exists")
    w = Workspace(organization_id=user.organization_id, **payload.model_dump())
    db.add(w)
    db.commit()
    return {"id": w.id, "name": w.name}


@router.get("/workspaces")
def list_workspaces(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    return [{"id": w.id, "name": w.name, "description": w.description} for w in db.scalars(select(Workspace).where(Workspace.organization_id == user.organization_id))]


@router.get("/billing/subscription")
def subscription(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    org = db.get(Organization, user.organization_id)
    limits = service.plan_limits(db, org.id)
    return {"plan": org.plan, "limits": limits, "available_plans": {k: v for k, v in PLANS.items()},
            "usage_this_month": {"executions": service.month_usage(db, org.id, "execution"), "tokens": service.month_usage(db, org.id, "tokens")},
            "billing_provider": "stripe" if stripe_billing.enabled(get_settings()) else "local (no payment processor configured; plans only gate usage limits)"}


class PlanIn(BaseModel):
    plan: str


@router.put("/billing/subscription")
def change_plan(payload: PlanIn, db: Session = Depends(get_db), user: User = Depends(require("billing.manage"))) -> dict:
    if payload.plan not in PLANS:
        raise HTTPException(status_code=422, detail=f"plan must be one of {list(PLANS)}")
    if stripe_billing.enabled(get_settings()) and payload.plan != "free":
        raise HTTPException(status_code=409, detail="Stripe is enabled: upgrade through POST /billing/checkout")
    org = db.get(Organization, user.organization_id)
    org.plan = payload.plan
    sub = db.scalar(select(Subscription).where(Subscription.organization_id == org.id))
    if sub:
        sub.plan = payload.plan
    audit(db, user, "billing.plan", "organization", org.id, {"plan": payload.plan})
    db.commit()
    return {"plan": org.plan, "limits": service.plan_limits(db, org.id)}


@router.get("/billing/usage")
def usage(days: int = 30, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    since = now_utc() - timedelta(days=days)
    rows = db.execute(select(UsageRecord.kind, func.sum(UsageRecord.quantity), func.count()).where(UsageRecord.organization_id == user.organization_id, UsageRecord.created_at >= since).group_by(UsageRecord.kind)).all()
    return {"window_days": days, "usage": {k: {"quantity": q, "records": c} for k, q, c in rows}}


class CheckoutIn(BaseModel):
    plan: str


@router.post("/billing/checkout")
def checkout(payload: CheckoutIn, db: Session = Depends(get_db), user: User = Depends(require("billing.manage"))) -> dict:
    cfg = get_settings()
    if not stripe_billing.enabled(cfg):
        raise HTTPException(status_code=501, detail="Stripe is not configured (set STRIPE_SECRET_KEY and STRIPE_PRICE_TEAM)")
    try:
        out = stripe_billing.create_checkout(cfg, db.get(Organization, user.organization_id), payload.plan, user.email)
    except stripe_billing.BillingError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:  # network failure talking to Stripe
        raise HTTPException(status_code=502, detail="could not reach Stripe") from exc
    audit(db, user, "billing.checkout", "organization", user.organization_id, {"plan": payload.plan})
    db.commit()
    return out


@router.post("/billing/webhook")
async def stripe_webhook(request: Request) -> dict:
    """Unauthenticated by design: authenticity comes only from the Stripe signature."""
    cfg = get_settings()
    if not cfg.stripe_webhook_secret:
        raise HTTPException(status_code=501, detail="webhook secret not configured")
    body = await request.body()
    try:
        event = stripe_billing.verify_signature(body, request.headers.get("stripe-signature", ""), cfg.stripe_webhook_secret)
    except stripe_billing.BillingError as exc:
        raise HTTPException(status_code=400, detail="invalid signature") from exc
    with session_scope(bypass_rls=True) as db:
        return {"result": stripe_billing.handle_event(db, event)}
