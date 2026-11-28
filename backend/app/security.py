"""Authentication (JWT access/refresh + API keys), password hashing and RBAC."""
import base64
import hashlib
import hmac
import os
import secrets
from datetime import UTC, datetime, timedelta

import jwt
from fastapi import Depends, Header, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .database import get_db, scope_to_org
from .models import User, now_utc, utc
from .models_platform import ApiKey

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login", auto_error=False)

ROLE_RANK = {"viewer": 0, "member": 1, "developer": 2, "admin": 3, "owner": 4}
# permission -> minimum role. Deny by default for unknown permissions.
PERMISSIONS: dict[str, str] = {
    "read": "viewer",
    "feedback.write": "member", "trace.ingest": "member", "workflow.run": "member", "document.write": "member",
    "agent.write": "developer", "workflow.write": "developer", "dataset.write": "developer", "eval.run": "developer",
    "experiment.run": "developer", "benchmark.run": "developer", "simulation.run": "developer", "prompt.write": "developer",
    "template.publish": "developer", "release.promote": "developer", "replay.run": "developer", "schedule.write": "developer",
    "approval.decide": "admin", "model.write": "admin", "budget.write": "admin", "policy.write": "admin", "user.manage": "admin",
    "apikey.manage": "admin", "billing.manage": "admin", "audit.read": "admin", "retention.write": "admin", "security.read": "admin",
    "credential.write": "admin", "chaos.run": "admin", "remediation.run": "admin", "template.approve": "admin",
    "governance.write": "admin", "loadtest.run": "admin", "org.manage": "owner", "data.delete": "owner",
}


def has_permission(role: str, permission: str) -> bool:
    needed = PERMISSIONS.get(permission)
    return needed is not None and ROLE_RANK.get(role, -1) >= ROLE_RANK[needed]


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1)
    return "scrypt$" + base64.urlsafe_b64encode(salt).decode() + "$" + base64.urlsafe_b64encode(digest).decode()


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, salt_text, digest_text = encoded.split("$", 2)
        if algorithm != "scrypt":
            return False
        salt = base64.urlsafe_b64decode(salt_text.encode())
        expected = base64.urlsafe_b64decode(digest_text.encode())
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1)
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def _encode(user: User, typ: str, ttl: timedelta) -> str:
    payload = {"sub": user.id, "org": user.organization_id, "role": user.role, "typ": typ, "tv": user.token_version,
               "exp": datetime.now(UTC) + ttl, "jti": secrets.token_hex(8)}
    return jwt.encode(payload, get_settings().secret_key, algorithm="HS256")


def create_access_token(user: User) -> str:
    return _encode(user, "access", timedelta(minutes=get_settings().access_token_expire_minutes))


def create_refresh_token(user: User) -> str:
    return _encode(user, "refresh", timedelta(days=get_settings().refresh_token_expire_days))


def decode_token(token: str, expected_type: str) -> dict:
    payload = jwt.decode(token, get_settings().secret_key, algorithms=["HS256"])
    if payload.get("typ") != expected_type:
        raise jwt.InvalidTokenError("wrong token type")
    return payload


# ------------------------------------------------------------------ API keys
def generate_api_key() -> tuple[str, str, str]:
    prefix = secrets.token_hex(4)
    secret = secrets.token_urlsafe(32)
    full = f"aop_{prefix}_{secret}"
    return full, prefix, hashlib.sha256(secret.encode()).hexdigest()


def _unauthorized(detail: str = "Could not validate authentication credentials") -> HTTPException:
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=detail, headers={"WWW-Authenticate": "Bearer"})


def _user_from_api_key(raw: str, db: Session) -> User:
    try:
        _, prefix, secret = raw.split("_", 2)
    except ValueError as exc:
        raise _unauthorized("Invalid API key") from exc
    digest = hashlib.sha256(secret.encode()).hexdigest()
    for key in db.scalars(select(ApiKey).where(ApiKey.prefix == prefix, ApiKey.revoked.is_(False))):
        if hmac.compare_digest(key.key_hash, digest):
            if key.expires_at and utc(key.expires_at) < now_utc():
                raise _unauthorized("API key expired")
            key.last_used_at = now_utc()
            db.commit()
            # Transient principal; never persisted. id = key id so audit/FK-less columns stay unique.
            principal = User(id=key.id, organization_id=key.organization_id, email=f"apikey:{key.name}", full_name=key.name,
                             password_hash="", role=key.role, is_active=True, token_version=0)
            principal.is_api_key = True  # type: ignore[attr-defined]
            return principal
    raise _unauthorized("Invalid API key")


def get_current_user(token: str | None = Depends(oauth2_scheme), x_api_key: str | None = Header(default=None),
                     db: Session = Depends(get_db)) -> User:
    if x_api_key:
        user = _user_from_api_key(x_api_key, db)
        scope_to_org(db, user.organization_id)
        return user
    if not token:
        raise _unauthorized()
    try:
        payload = decode_token(token, "access")
    except jwt.PyJWTError as exc:
        raise _unauthorized() from exc
    user = db.get(User, payload.get("sub"))
    if not user or not user.is_active or user.token_version != payload.get("tv", 0):
        raise _unauthorized()
    scope_to_org(db, user.organization_id)
    return user


def require(permission: str):
    """FastAPI dependency factory enforcing RBAC for a named permission."""
    if permission not in PERMISSIONS:
        raise ValueError(f"unknown permission {permission}")

    def dependency(user: User = Depends(get_current_user)) -> User:
        if not has_permission(user.role, permission):
            raise HTTPException(status_code=403, detail=f"Role '{user.role}' lacks permission '{permission}'")
        return user

    return dependency