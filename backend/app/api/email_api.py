"""Send a finished run by e-mail on demand: status, error (if any), the result and what each step did.

POST /api/v1/executions/{id}/email   {"to": ["a@b.com"], "include_steps": true}   (to defaults to the signed-in user)
Goes through the same sender as alert mails (HTTPS e-mail API or SMTP). Secrets in the text are redacted before it leaves the platform."""
import re

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..config import get_settings
from ..database import get_db
from ..guardrails import redaction
from ..models import User, Workflow, WorkflowExecution
from ..notifications import _send, smtp_configured
from ..security import get_current_user

router = APIRouter(prefix="/api/v1", tags=["email"])
_EMAIL = re.compile(r"^[^@\s,;<>]{1,64}@[^@\s,;<>]{1,255}\.[A-Za-z]{2,}$")
MAX_RECIPIENTS, OUTPUT_CHARS, STEP_CHARS, MAX_STEPS = 5, 6000, 400, 40


class EmailRunIn(BaseModel):
    to: list[str] | None = Field(default=None, max_length=MAX_RECIPIENTS)
    include_steps: bool = True


def build_run_message(*, to: list[str], workflow_name: str, ex: WorkflowExecution, link: str, include_steps: bool):
    from email.message import EmailMessage

    msg = EmailMessage()
    msg["Subject"] = f"[AgentOps] Run {ex.status}: {workflow_name}"[:200].replace("\n", " ")
    msg["From"] = get_settings().smtp_from
    msg["To"] = ", ".join(to)
    red = redaction.redact_secrets
    lines = [f"Workflow: {workflow_name}", f"Status: {ex.status}", f"Input: {red(ex.input_text or '')[:500]}",
             f"Tokens: {ex.total_tokens}   Actual cost: ${ex.actual_cost:.4f}", f"Open the run: {link}", ""]
    if ex.status == "failed" or ex.error_message:
        lines += [f"Error: {ex.failure_class or 'error'}: {red(ex.error_message or '')[:600]}", ""]
    if include_steps:
        steps = [e for e in ex.events if e.event_type not in ("heartbeat",)][:MAX_STEPS]
        if steps:
            lines.append("What each step did:")
            lines += [f"- [{e.agent_role}] {e.event_type}: {red(' '.join((e.message or '').split()))[:STEP_CHARS]}" for e in steps]
            lines.append("")
    out = red(ex.output_text or "")
    lines += ["Result:", (out[:OUTPUT_CHARS] + ("\n...(truncated, open the run for the full text)" if len(out) > OUTPUT_CHARS else "")) if out else "(no output yet)"]
    msg.set_content("\n".join(lines))
    return msg


@router.post("/executions/{execution_id}/email")
def email_run(execution_id: str, body: EmailRunIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    if not smtp_configured():
        raise HTTPException(status_code=503, detail="e-mail is not configured (set EMAIL_API_PROVIDER + EMAIL_API_KEY + SMTP_FROM, or SMTP_HOST + SMTP_FROM)")
    ex = db.get(WorkflowExecution, execution_id)
    if ex is None or ex.organization_id != user.organization_id:
        raise HTTPException(status_code=404, detail="execution not found")
    to = [x.strip() for x in (body.to or [user.email]) if x and x.strip()]
    bad = [x for x in to if not _EMAIL.match(x)]
    if bad or not to:
        raise HTTPException(status_code=422, detail=f"invalid e-mail address: {', '.join(bad) or '(none given)'}")
    wf = db.get(Workflow, ex.workflow_id)
    link = f"{get_settings().app_base_url.rstrip('/')}/#/executions/{ex.id}"
    msg = build_run_message(to=to, workflow_name=wf.name if wf else "workflow", ex=ex, link=link, include_steps=body.include_steps)
    try:
        _send(msg)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"could not send: {type(exc).__name__}: {str(exc)[:200]}") from exc
    return {"sent_to": to}