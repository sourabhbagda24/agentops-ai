import hashlib
import hmac
import json
import time

import httpx
import pytest
from app.config import get_settings
from app.governance import stripe_billing as sb

SECRET = "whsec_test_secret"


def signed(payload: dict, secret=SECRET, ts=None):
    body = json.dumps(payload).encode()
    ts = int(ts or time.time())
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return body, f"t={ts},v1={sig}"


def test_signature_accepts_valid_and_rejects_tampered_wrong_secret_and_stale():
    body, hdr = signed({"id": "evt_1"})
    assert sb.verify_signature(body, hdr, SECRET)["id"] == "evt_1"
    for bad in (sb.verify_signature, ):
        with pytest.raises(sb.BillingError):
            bad(body + b" ", hdr, SECRET)
        with pytest.raises(sb.BillingError):
            bad(body, hdr, "other")
        with pytest.raises(sb.BillingError):
            bad(body, "garbage", SECRET)
    old_body, old_hdr = signed({"id": "evt_2"}, ts=time.time() - 3600)
    with pytest.raises(sb.BillingError):
        sb.verify_signature(old_body, old_hdr, SECRET)


@pytest.fixture()
def stripe_on(monkeypatch):
    s = get_settings()
    for k, v in {"stripe_secret_key": "sk_test_x", "stripe_webhook_secret": SECRET, "stripe_price_team": "price_team"}.items():
        monkeypatch.setattr(s, k, v)
    return s


def org_id(org):
    return org.get("/api/v1/auth/me").json()["organization"]["id"]


def event(eid, oid, plan="team", etype="checkout.session.completed"):
    return {"id": eid, "type": etype, "data": {"object": {"client_reference_id": oid, "metadata": {"org_id": oid, "plan": plan}, "payment_status": "paid", "subscription": "sub_1"}}}


def test_webhook_upgrades_plan_once_and_is_idempotent(org, stripe_on):
    oid = org_id(org)
    body, hdr = signed(event("evt_up1", oid))
    r = org.client.post("/api/v1/billing/webhook", content=body, headers={"stripe-signature": hdr})
    assert r.status_code == 200 and r.json()["result"] == "applied"
    assert org.get("/api/v1/billing/subscription").json()["plan"] == "team"
    again = org.client.post("/api/v1/billing/webhook", content=body, headers={"stripe-signature": hdr})
    assert again.json()["result"] == "duplicate"
    body, hdr = signed(event("evt_del1", oid, etype="customer.subscription.deleted"))
    org.client.post("/api/v1/billing/webhook", content=body, headers={"stripe-signature": hdr})
    assert org.get("/api/v1/billing/subscription").json()["plan"] == "free"


def test_webhook_rejects_bad_signature_and_does_not_change_plan(org, stripe_on):
    body, _ = signed(event("evt_x", org_id(org)))
    r = org.client.post("/api/v1/billing/webhook", content=body, headers={"stripe-signature": "t=1,v1=00"})
    assert r.status_code == 400
    assert org.get("/api/v1/billing/subscription").json()["plan"] == "free"


def test_unpaid_checkout_session_does_not_upgrade(org, stripe_on):
    ev = event("evt_unpaid", org_id(org))
    ev["data"]["object"]["payment_status"] = "unpaid"
    body, hdr = signed(ev)
    assert org.client.post("/api/v1/billing/webhook", content=body, headers={"stripe-signature": hdr}).json()["result"] == "ignored"
    assert org.get("/api/v1/billing/subscription").json()["plan"] == "free"


def test_manual_upgrade_is_blocked_when_stripe_enabled(org, stripe_on):
    assert org.put("/api/v1/billing/subscription", {"plan": "team"}).status_code == 409
    assert org.put("/api/v1/billing/subscription", {"plan": "free"}).status_code == 200


def test_checkout_builds_stripe_request_and_returns_url(org, stripe_on, monkeypatch):
    seen = {}

    def fake_post(url, data=None, auth=None, timeout=None):
        seen.update(url=url, data=data, auth=auth)
        return httpx.Response(200, json={"id": "cs_1", "url": "https://checkout.stripe.test/cs_1"}, request=httpx.Request("POST", url))
    monkeypatch.setattr(sb.httpx, "post", fake_post)
    r = org.post("/api/v1/billing/checkout", {"plan": "team"})
    assert r.status_code == 200 and r.json()["checkout_url"].startswith("https://checkout.stripe.test")
    assert seen["url"].endswith("/v1/checkout/sessions") and seen["data"]["metadata[org_id]"] == org_id(org) and seen["auth"][0] == "sk_test_x"
    assert org.post("/api/v1/billing/checkout", {"plan": "enterprise"}).status_code == 422  # no enterprise price configured
    assert org.post("/api/v1/billing/checkout", {"plan": "free"}).status_code == 422


def test_checkout_and_webhook_report_not_configured_by_default(org):
    assert org.post("/api/v1/billing/checkout", {"plan": "team"}).status_code == 501
    assert org.client.post("/api/v1/billing/webhook", content=b"{}").status_code == 501
