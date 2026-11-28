"""Optional e-mail notification when an execution reaches a terminal state.

Configured with SMTP_* env vars (Gmail works with an app password). Best-effort by design: a mail problem is
logged and never changes the execution result. The recipient comes from the workflow's `settings_json["notify_email"]`.
"""
import smtplib
import ssl
from email.message import EmailMessage

import httpx
from sqlalchemy import select

from .config import get_settings
from .database import session_scope
from .guardrails import redaction
from .logging_setup import get_logger
from .models import Workflow, WorkflowExecution

log = get_logger("notifications")
MAX_OUTPUT_CHARS = 4000


_transport: httpx.BaseTransport | None = None  # tests inject a mock transport


def api_configured() -> bool:
    s = get_settings()
    return bool(s.email_api_provider in ("resend", "brevo") and s.email_api_key and s.smtp_from)


def smtp_configured() -> bool:
    """True when e-mail can be sent at all: an HTTPS e-mail API (EMAIL_API_PROVIDER + EMAIL_API_KEY) or SMTP (SMTP_HOST), both with SMTP_FROM."""
    s = get_settings()
    return api_configured() or bool(s.smtp_host and s.smtp_from)


def _send_api(msg: EmailMessage) -> None:
    """One request per recipient: a provider that refuses one address (e.g. Resend's free plan only allows your own) must not stop the others.
    Raises only when every recipient failed."""
    s = get_settings()
    to = [x.strip() for x in str(msg["To"]).split(",") if x.strip()]
    subject, text = str(msg["Subject"]), msg.get_content()
    errors: list[str] = []
    with httpx.Client(transport=_transport, timeout=s.smtp_timeout_seconds) as client:
        for rcpt in to:
            if s.email_api_provider == "resend":
                url, headers = "https://api.resend.com/emails", {"Authorization": f"Bearer {s.email_api_key}"}
                payload = {"from": s.smtp_from, "to": [rcpt], "subject": subject, "text": text}
            else:
                url, headers = "https://api.brevo.com/v3/smtp/email", {"api-key": s.email_api_key or "", "accept": "application/json"}
                payload = {"sender": {"email": s.smtp_from}, "to": [{"email": rcpt}], "subject": subject, "textContent": text}
            r = client.post(url, headers=headers, json=payload)
            if r.status_code >= 300:
                errors.append(f"{rcpt}: {s.email_api_provider} HTTP {r.status_code}: {r.text[:120]}")
    if errors and len(errors) == len(to):
        raise RuntimeError("; ".join(errors))
    for e in errors:
        log.warning(f"e-mail not delivered to one recipient: {e}")


def build_message(*, to: str, workflow_name: str, execution: WorkflowExecution, link: str) -> EmailMessage:
    ok = execution.status == "succeeded"
    msg = EmailMessage()  # raises ValueError on header injection (newlines) instead of sending
    msg["Subject"] = f"[AgentOps] {'Done' if ok else 'Failed'}: {workflow_name}"[:200].replace("\n", " ")
    msg["From"] = get_settings().smtp_from
    msg["To"] = to
    body = [
        f"Workflow: {workflow_name}",
        f"Status: {execution.status}",
        f"Tokens: {execution.total_tokens}   Actual cost: ${execution.actual_cost:.4f}",
        f"Open run: {link}",
        "",
    ]
    if ok:
        out = redaction.redact_secrets(execution.output_text or "")
        body += ["Result:", out[:MAX_OUTPUT_CHARS] + ("\n...(truncated, open the run for the full text)" if len(out) > MAX_OUTPUT_CHARS else "")]
    else:
        body += [f"Failure: {execution.failure_class or 'error'}: {redaction.redact_secrets(execution.error_message or '')[:500]}"]
    msg.set_content("\n".join(body))
    return msg


def _send(msg: EmailMessage) -> None:
    if api_configured():
        return _send_api(msg)
    s = get_settings()
    if s.smtp_ssl:
        client: smtplib.SMTP = smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, timeout=s.smtp_timeout_seconds, context=ssl.create_default_context())
    else:
        client = smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=s.smtp_timeout_seconds)
    with client:
        if not s.smtp_ssl and s.smtp_starttls:
            client.starttls(context=ssl.create_default_context())
        if s.smtp_user and s.smtp_password:
            client.login(s.smtp_user, s.smtp_password)
        client.send_message(msg)


def notify_execution_finished(org_id: str, execution_id: str) -> bool:
    """Send the completion mail if the workflow asks for one. Returns True when a mail was sent. Never raises."""
    try:
        if not smtp_configured():
            return False
        with session_scope(org_id) as db:
            e = db.get(WorkflowExecution, execution_id)
            if not e or e.status not in ("succeeded", "failed"):
                return False
            wf = db.scalar(select(Workflow).where(Workflow.id == e.workflow_id))
            to = ((wf.settings_json or {}).get("notify_email") if wf else None) or None
            if not to:
                return False
            link = f"{get_settings().app_base_url.rstrip('/')}/#/executions/{e.id}"
            msg = build_message(to=to, workflow_name=wf.name, execution=e, link=link)
        _send(msg)
        log.info("completion e-mail sent", extra={"execution_id": execution_id})
        return True
    except Exception as exc:  # noqa: BLE001 - notification must never affect the run
        log.warning(f"completion e-mail failed: {type(exc).__name__}")
        return False