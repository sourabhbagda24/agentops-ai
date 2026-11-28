"""Audit trail helper. Callers commit the session."""
from sqlalchemy.orm import Session

from .guardrails.redaction import redact_obj
from .logging_setup import correlation_id
from .models import User
from .models_platform import AuditLog


def audit(db: Session, user: User | None, action: str, resource_type: str = "", resource_id: str | None = None,
          detail: dict | None = None, org_id: str | None = None, ip: str | None = None, actor_type: str | None = None) -> AuditLog:
    entry = AuditLog(
        organization_id=org_id or (user.organization_id if user else ""),
        actor_id=user.id if user else None,
        actor_type=actor_type or ("api_key" if getattr(user, "is_api_key", False) else "user" if user else "system"),
        action=action, resource_type=resource_type, resource_id=resource_id, ip=ip,
        correlation_id=correlation_id.get(), detail=redact_obj(detail or {}),
    )
    db.add(entry)
    return entry
