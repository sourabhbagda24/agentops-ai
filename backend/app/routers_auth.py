import hashlib
import secrets
from datetime import timedelta

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .api.deps import get_or_404, ip_of
from .audit import audit
from .config import get_settings
from .database import get_db
from .governance.plans import PLANS
from .governance.seed import seed_organization
from .guardrails import crypto
from .models import Organization, User, now_utc, utc
from .models_platform import ApiKey, Invitation, ProviderCredential
from .providers.registry import SUPPORTED
from .reliability.ratelimit import get_limiter
from .schemas import LoginRequest, RegisterRequest, Token, UserOut
from .security import ROLE_RANK, create_access_token, create_refresh_token, decode_token, generate_api_key, get_current_user, hash_password, require, verify_password

router = APIRouter(prefix="/api/v1/auth", tags=["authentication"])
admin_router = APIRouter(prefix="/api/v1", tags=["organization"])


def _tokens(user: User) -> Token:
    return Token(access_token=create_access_token(user), refresh_token=create_refresh_token(user))


@router.post("/register", response_model=Token, status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest, request: Request, db: Session = Depends(get_db)) -> Token:
    email = payload.email.lower()
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(status_code=409, detail="An account with this email already exists")
    organization = Organization(name=payload.organization_name.strip())
    db.add(organization)
    db.flush()
    db.info["org_id"] = organization.id
    user = User(organization_id=organization.id, email=email, password_hash=hash_password(payload.password), role="owner")
    db.add(user)
    seed_organization(db, organization.id)
    audit(db, user, "org.register", "organization", organization.id, ip=ip_of(request), org_id=organization.id)
    db.commit()
    db.refresh(user)
    return _tokens(user)


@router.post("/login", response_model=Token)
def login(payload: LoginRequest, request: Request, db: Session = Depends(get_db)) -> Token:
    s = get_settings()
    rl = get_limiter().hit(f"login:{ip_of(request)}", s.auth_rate_limit_per_minute)
    if not rl.allowed:
        raise HTTPException(status_code=429, detail="Too many login attempts", headers={"Retry-After": str(rl.retry_after)})
    user = db.scalar(select(User).where(User.email == payload.email.lower()))
    if user and user.locked_until and utc(user.locked_until) > now_utc():
        raise HTTPException(status_code=423, detail="Account temporarily locked after repeated failed logins")
    if not user or not user.is_active or not verify_password(payload.password, user.password_hash):
        if user:
            user.failed_logins += 1
            if user.failed_logins >= s.max_failed_logins:
                user.locked_until, user.failed_logins = now_utc() + timedelta(minutes=s.lockout_minutes), 0
                audit(db, user, "auth.locked", "user", user.id, ip=ip_of(request))
            db.commit()
        raise HTTPException(status_code=401, detail="Invalid email or password")
    user.failed_logins, user.last_login_at = 0, now_utc()
    audit(db, user, "auth.login", "user", user.id, ip=ip_of(request))
    db.commit()
    return _tokens(user)


class RefreshRequest(BaseModel):
    refresh_token: str


@router.post("/refresh", response_model=Token)
def refresh(payload: RefreshRequest, db: Session = Depends(get_db)) -> Token:
    try:
        data = decode_token(payload.refresh_token, "refresh")
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=401, detail="Invalid refresh token") from exc
    user = db.get(User, data["sub"])
    if not user or not user.is_active or user.token_version != data.get("tv", 0):
        raise HTTPException(status_code=401, detail="Invalid refresh token")
    return _tokens(user)


@router.post("/logout", status_code=204)
def logout(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> None:
    """Revokes every access/refresh token issued so far for this user."""
    if getattr(user, "is_api_key", False):
        raise HTTPException(status_code=400, detail="API keys cannot log out; revoke the key instead")
    db_user = db.get(User, user.id)
    db_user.token_version += 1
    audit(db, user, "auth.logout", "user", user.id)
    db.commit()


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return db.get(User, user.id) if not getattr(user, "is_api_key", False) else UserOut.model_validate({"id": user.id, "email": "api-key@local.invalid", "role": user.role, "organization": db.get(Organization, user.organization_id)})


# ----------------------------------------------------------------- users & invitations
class InviteRequest(BaseModel):
    email: EmailStr
    role: str = "member"


class AcceptRequest(BaseModel):
    token: str
    password: str = Field(min_length=8, max_length=128)
    full_name: str = ""


@admin_router.post("/users/invitations", status_code=201)
def invite(payload: InviteRequest, request: Request, user: User = Depends(require("user.manage")), db: Session = Depends(get_db)) -> dict:
    if payload.role not in ROLE_RANK or payload.role == "owner" or ROLE_RANK[payload.role] > ROLE_RANK[user.role]:
        raise HTTPException(status_code=403, detail="cannot grant that role")
    limit = PLANS.get(db.get(Organization, user.organization_id).plan, PLANS["free"]).get("users")
    count = db.scalar(select(func.count(User.id)).where(User.organization_id == user.organization_id, User.is_active.is_(True)))
    if limit is not None and count >= limit:
        raise HTTPException(status_code=402, detail="user limit for the current plan reached")
    raw = secrets.token_urlsafe(32)
    db.add(Invitation(organization_id=user.organization_id, email=payload.email.lower(), role=payload.role, token_hash=hashlib.sha256(raw.encode()).hexdigest(), invited_by=user.id, expires_at=now_utc() + timedelta(days=7)))
    audit(db, user, "user.invite", "invitation", detail={"email": payload.email, "role": payload.role}, ip=ip_of(request))
    db.commit()
    return {"invitation_token": raw, "expires_in_days": 7, "note": "Deliver this token to the invitee out of band; it is shown once."}


@router.post("/invitations/accept", response_model=Token, status_code=201)
def accept(payload: AcceptRequest, db: Session = Depends(get_db)) -> Token:
    inv = db.scalar(select(Invitation).where(Invitation.token_hash == hashlib.sha256(payload.token.encode()).hexdigest()))
    if not inv or inv.accepted_at or utc(inv.expires_at) < now_utc():
        raise HTTPException(status_code=400, detail="Invalid or expired invitation")
    if db.scalar(select(User).where(User.email == inv.email)):
        raise HTTPException(status_code=409, detail="An account with this email already exists")
    user = User(organization_id=inv.organization_id, email=inv.email, full_name=payload.full_name, password_hash=hash_password(payload.password), role=inv.role)
    inv.accepted_at = now_utc()
    db.add(user)
    db.flush()
    audit(db, user, "user.join", "user", user.id, org_id=inv.organization_id)
    db.commit()
    return _tokens(user)


@admin_router.get("/users")
def list_users(user: User = Depends(require("user.manage")), db: Session = Depends(get_db)) -> list[dict]:
    return [{"id": u.id, "email": u.email, "role": u.role, "is_active": u.is_active, "last_login_at": u.last_login_at} for u in db.scalars(select(User).where(User.organization_id == user.organization_id))]


class RoleUpdate(BaseModel):
    role: str | None = None
    is_active: bool | None = None


@admin_router.patch("/users/{user_id}")
def update_user(user_id: str, payload: RoleUpdate, user: User = Depends(require("user.manage")), db: Session = Depends(get_db)) -> dict:
    target = get_or_404(db, User, user_id, user.organization_id, "user")
    if payload.role is not None:
        if payload.role not in ROLE_RANK or ROLE_RANK[payload.role] > ROLE_RANK[user.role] or ROLE_RANK[target.role] > ROLE_RANK[user.role]:
            raise HTTPException(status_code=403, detail="cannot assign or modify that role")
        target.role = payload.role
        target.token_version += 1
    if payload.is_active is not None:
        target.is_active = payload.is_active
        target.token_version += 1
    audit(db, user, "user.update", "user", target.id, detail=payload.model_dump(exclude_none=True))
    db.commit()
    return {"id": target.id, "role": target.role, "is_active": target.is_active}


# ----------------------------------------------------------------- API keys
class ApiKeyCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    role: str = "developer"
    expires_in_days: int | None = Field(default=90, ge=1, le=730)


@admin_router.post("/api-keys", status_code=201)
def create_api_key(payload: ApiKeyCreate, user: User = Depends(require("apikey.manage")), db: Session = Depends(get_db)) -> dict:
    if payload.role not in ROLE_RANK or ROLE_RANK[payload.role] > ROLE_RANK[user.role]:
        raise HTTPException(status_code=403, detail="cannot create a key with a higher role than your own")
    full, prefix, digest = generate_api_key()
    key = ApiKey(organization_id=user.organization_id, name=payload.name, prefix=prefix, key_hash=digest, role=payload.role, user_id=None if getattr(user, "is_api_key", False) else user.id,
                 expires_at=now_utc() + timedelta(days=payload.expires_in_days) if payload.expires_in_days else None)
    db.add(key)
    db.flush()
    audit(db, user, "apikey.create", "api_key", key.id, detail={"name": payload.name, "role": payload.role})
    db.commit()
    return {"id": key.id, "api_key": full, "note": "Store this key now; it cannot be shown again."}


@admin_router.get("/api-keys")
def list_api_keys(user: User = Depends(require("apikey.manage")), db: Session = Depends(get_db)) -> list[dict]:
    return [{"id": k.id, "name": k.name, "prefix": k.prefix, "role": k.role, "revoked": k.revoked, "expires_at": k.expires_at, "last_used_at": k.last_used_at} for k in db.scalars(select(ApiKey).where(ApiKey.organization_id == user.organization_id))]


@admin_router.delete("/api-keys/{key_id}", status_code=204)
def revoke_api_key(key_id: str, user: User = Depends(require("apikey.manage")), db: Session = Depends(get_db)) -> None:
    key = get_or_404(db, ApiKey, key_id, user.organization_id, "API key")
    key.revoked = True
    audit(db, user, "apikey.revoke", "api_key", key.id)
    db.commit()


# ----------------------------------------------------------------- tenant provider credentials (encrypted, write-only)
class CredentialPut(BaseModel):
    provider: str
    api_key: str = Field(min_length=8, max_length=500)
    label: str = ""


@admin_router.put("/provider-credentials")
def put_credential(payload: CredentialPut, user: User = Depends(require("credential.write")), db: Session = Depends(get_db)) -> dict:
    if payload.provider not in SUPPORTED or payload.provider == "mock":
        raise HTTPException(status_code=422, detail=f"provider must be one of {[p for p in SUPPORTED if p != 'mock']}")
    cred = db.scalar(select(ProviderCredential).where(ProviderCredential.organization_id == user.organization_id, ProviderCredential.provider == payload.provider))
    if cred is None:
        cred = ProviderCredential(organization_id=user.organization_id, provider=payload.provider, encrypted_key="")
        db.add(cred)
    cred.encrypted_key, cred.last4, cred.label = crypto.encrypt(payload.api_key), payload.api_key[-4:], payload.label
    audit(db, user, "credential.put", "provider_credential", detail={"provider": payload.provider})
    db.commit()
    return {"provider": payload.provider, "last4": cred.last4, "label": cred.label}


@admin_router.get("/provider-credentials")
def list_credentials(user: User = Depends(require("credential.write")), db: Session = Depends(get_db)) -> list[dict]:
    return [{"provider": c.provider, "last4": c.last4, "label": c.label} for c in db.scalars(select(ProviderCredential).where(ProviderCredential.organization_id == user.organization_id))]


@admin_router.delete("/provider-credentials/{provider}", status_code=204)
def delete_credential(provider: str, user: User = Depends(require("credential.write")), db: Session = Depends(get_db)) -> None:
    cred = db.scalar(select(ProviderCredential).where(ProviderCredential.organization_id == user.organization_id, ProviderCredential.provider == provider))
    if cred:
        db.delete(cred)
        audit(db, user, "credential.delete", "provider_credential", detail={"provider": provider})
        db.commit()
