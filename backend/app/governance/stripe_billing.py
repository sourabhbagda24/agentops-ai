"""Stripe billing over plain HTTPS (no SDK). Optional: active only when STRIPE_SECRET_KEY is set.

Flow: POST /billing/checkout -> Stripe Checkout URL -> customer pays -> Stripe calls POST /billing/webhook (signature verified)
-> the organisation's plan changes. The plan is NEVER changed from a client-side redirect, only from a verified webhook.
Verified here only by unit tests (signature + event handling); no live Stripe call has been made.
"""
import hashlib
import hmac
import json
import time

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit import audit
from ..config import Settings
from ..models import Organization
from ..models_platform import AuditLog, Subscription
from .plans import PLANS

HANDLED = {"checkout.session.completed", "customer.subscription.deleted", "customer.subscription.updated"}


class BillingError(Exception):
    pass


def enabled(s: Settings) -> bool:
    return bool(s.stripe_secret_key)


def price_for(s: Settings, plan: str) -> str:
    price = {"team": s.stripe_price_team, "enterprise": s.stripe_price_enterprise}.get(plan)
    if not price:
        raise BillingError(f"no Stripe price configured for plan '{plan}' (set STRIPE_PRICE_{plan.upper()})")
    return price


def verify_signature(payload: bytes, header: str, secret: str, tolerance: int = 300, now: float | None = None) -> dict:
    """Stripe scheme: header `t=<ts>,v1=<hex>[,v1=...]`, HMAC-SHA256 of f"{t}.{payload}". Constant-time compare + replay window."""
    try:
        parts = [p.split("=", 1) for p in header.split(",")]
        ts = next(int(v) for k, v in parts if k == "t")
        sigs = [v for k, v in parts if k == "v1"]
    except (ValueError, StopIteration) as exc:
        raise BillingError("malformed signature header") from exc
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, sig) for sig in sigs):
        raise BillingError("signature mismatch")
    if abs((now if now is not None else time.time()) - ts) > tolerance:
        raise BillingError("timestamp outside tolerance")
    return json.loads(payload)


def create_checkout(s: Settings, org: Organization, plan: str, customer_email: str | None = None) -> dict:
    if plan not in PLANS or plan == "free":
        raise BillingError("choose a paid plan: team or enterprise")
    data = {"mode": "subscription", "line_items[0][price]": price_for(s, plan), "line_items[0][quantity]": "1",
            "client_reference_id": org.id, "metadata[org_id]": org.id, "metadata[plan]": plan,
            "subscription_data[metadata][org_id]": org.id, "subscription_data[metadata][plan]": plan,
            "success_url": f"{s.app_base_url.rstrip('/')}/#/business?checkout=success", "cancel_url": f"{s.app_base_url.rstrip('/')}/#/business?checkout=cancelled"}
    if customer_email:
        data["customer_email"] = customer_email
    r = httpx.post(f"{s.stripe_api_base.rstrip('/')}/v1/checkout/sessions", data=data, auth=(s.stripe_secret_key or "", ""), timeout=20)
    if r.status_code >= 400:
        raise BillingError(f"Stripe rejected the request ({r.status_code})")
    body = r.json()
    return {"checkout_url": body["url"], "session_id": body["id"]}


def handle_event(db: Session, event: dict) -> str:
    """Apply a verified event. Idempotent: an already-processed event id is acknowledged and ignored."""
    etype, eid, obj = event.get("type", ""), str(event.get("id", "")), (event.get("data") or {}).get("object") or {}
    if etype not in HANDLED or not eid:
        return "ignored"
    meta = obj.get("metadata") or {}
    org_id = meta.get("org_id") or obj.get("client_reference_id")
    org = db.get(Organization, org_id) if org_id else None
    if org is None:
        return "ignored"
    if db.scalar(select(AuditLog.id).where(AuditLog.organization_id == org.id, AuditLog.action == "stripe.event", AuditLog.resource_id == eid[:36])):
        return "duplicate"
    if etype == "checkout.session.completed":
        plan = meta.get("plan")
        if plan not in PLANS or plan == "free":
            return "ignored"
        if obj.get("payment_status") not in (None, "paid", "no_payment_required"):
            return "ignored"
        _set_plan(db, org, plan, obj.get("subscription") or obj.get("customer"))
    elif etype == "customer.subscription.deleted":
        _set_plan(db, org, "free", None)
    elif etype == "customer.subscription.updated" and obj.get("status") in ("canceled", "unpaid", "incomplete_expired"):
        _set_plan(db, org, "free", None)
    audit(db, None, "stripe.event", "organization", eid[:36], {"type": etype, "plan": org.plan}, org_id=org.id, actor_type="system")
    db.commit()
    return "applied"


def _set_plan(db: Session, org: Organization, plan: str, ref: str | None) -> None:
    org.plan = plan
    sub = db.scalar(select(Subscription).where(Subscription.organization_id == org.id))
    if sub is None:
        sub = Subscription(organization_id=org.id, plan=plan, status="active")
        db.add(sub)
    sub.plan, sub.external_ref = plan, ref
