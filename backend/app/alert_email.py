"""E-mail for platform alerts (budget threshold/exceeded, SLA, failure, drift, ...).

Off by default: set ALERT_EMAIL_ENABLED=true and the SMTP_* variables (same ones the run-finished mail uses; Gmail works with an app password).
Recipients: every active owner/admin of the organisation, plus ALERT_EMAIL_TO. Only alerts at or above ALERT_EMAIL_MIN_SEVERITY are sent.
Alerts are already de-duplicated when they are created, so one incident is one mail. Sending happens on a background thread after the
alert has been committed and never raises: a mail problem is logged and cannot affect the run or the request."""
import threading
from email.message import EmailMessage

from sqlalchemy import event, select
from sqlalchemy.orm import Session

from .config import get_settings
from .database import session_scope
from .logging_setup import get_logger
from .models import User
from .models_platform import Alert
from .notifications import _send, smtp_configured

log = get_logger("alert_email")
SEVERITY = {"low": 0, "medium": 1, "high": 2, "critical": 3}
_PENDING = "_alert_email_pending"


def wanted(severity: str) -> bool:
    s = get_settings()
    return s.alert_email_enabled and smtp_configured() and SEVERITY.get(severity, 1) >= SEVERITY.get(s.alert_email_min_severity, 1)


def recipients(org_id: str) -> list[str]:
    extra = [x.strip() for x in get_settings().alert_email_to.split(",") if x.strip()]
    with session_scope(bypass_rls=True) as db:
        admins = list(db.scalars(select(User.email).where(User.organization_id == org_id, User.is_active.is_(True), User.role.in_(["owner", "admin"]))))
    return sorted({*admins, *extra})


def build(to: list[str], alert: dict) -> EmailMessage:
    s = get_settings()
    msg = EmailMessage()  # raises ValueError on header injection instead of sending
    msg["Subject"] = f"[AgentOps] {alert['severity'].upper()} alert: {alert['title']}"[:200].replace("\n", " ")
    msg["From"] = s.smtp_from
    msg["To"] = ", ".join(to)
    msg.set_content("\n".join([f"{alert['title']}", f"Kind: {alert['kind']}   Severity: {alert['severity']}", "",
                               f"Open the dashboard: {s.app_base_url.rstrip('/')}/", "(Alerts show under Overview > Alerts & incidents; acknowledge them there.)"]))
    return msg


def _deliver(org_id: str, alert: dict) -> None:
    try:
        to = recipients(org_id)
        if not to:
            return
        _send(build(to, alert))
        log.info("alert e-mail sent", extra={"kind": alert["kind"]})
    except Exception as exc:  # noqa: BLE001 - notification must never affect anything else
        log.warning(f"alert e-mail failed: {type(exc).__name__}: {str(exc)[:150]}")


@event.listens_for(Alert, "after_insert")
def _collect(_mapper, connection, target: Alert) -> None:
    if wanted(target.severity):
        session = Session.object_session(target)
        if session is not None:
            session.info.setdefault(_PENDING, []).append((target.organization_id, {"kind": target.kind, "severity": target.severity, "title": target.title}))


@event.listens_for(Session, "after_commit")
def _send_after_commit(session: Session) -> None:
    for org_id, alert in session.info.pop(_PENDING, []):  # only alerts whose transaction really committed
        threading.Thread(target=_deliver, args=(org_id, alert), daemon=True).start()


@event.listens_for(Session, "after_rollback")
def _drop_on_rollback(session: Session) -> None:
    session.info.pop(_PENDING, None)