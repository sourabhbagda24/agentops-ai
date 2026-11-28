"""External trace ingestion: tenant isolation, redaction, idempotency, cost from org prices, filters, feedback, and the SDK client."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sdk"))
from agentops_sdk import AgentOps  # noqa: E402


def span(trace="t1", sid="s1", parent=None, **kw):
    return {"trace_id": trace, "span_id": sid, "parent_id": parent, "name": kw.pop("name", "root" if parent is None else "child"), "project": "app", **kw}


def test_ingest_list_and_detail_tree(org):
    spans = [
        span("tr-a", "root", None, input="What does Enterprise cost?", output="129 USD", duration_ms=900),
        span("tr-a", "llm1", "root", kind="llm", model="m-priced", provider="mock", input_tokens=1_000_000, output_tokens=500_000, duration_ms=400),
    ]
    org.post("/api/v1/models", {"provider": "mock", "model_name": "m-priced", "tier": "small", "price_in_per_1m": 2.0, "price_out_per_1m": 4.0})
    r = org.post("/api/v1/traces/ingest", {"spans": spans})
    assert r.status_code == 200 and r.json() == {"accepted": 2, "duplicates": 0}
    rows = org.get("/api/v1/traces", params={"project": "app"}).json()
    assert len(rows) == 1 and rows[0]["trace_id"] == "tr-a" and rows[0]["spans"] == 2 and rows[0]["name"] == "root"
    assert rows[0]["status"] == "ok" and rows[0]["tokens"] == 1_500_000 and rows[0]["cost_usd"] == pytest.approx(4.0)  # 1M*2 + 0.5M*4
    detail = org.get("/api/v1/traces/tr-a").json()
    assert detail["cost_usd"] == pytest.approx(4.0) and detail["unpriced_spans"] == 0
    assert {s["span_id"]: s["parent_id"] for s in detail["spans"]} == {"root": None, "llm1": "root"}


def test_ingest_is_idempotent_and_unpriced_stays_null(org):
    body = {"spans": [span("tr-b", "root", None, kind="llm", model="unknown-model", input_tokens=10, output_tokens=5)]}
    assert org.post("/api/v1/traces/ingest", body).json() == {"accepted": 1, "duplicates": 0}
    assert org.post("/api/v1/traces/ingest", body).json() == {"accepted": 0, "duplicates": 1}  # SDK retry is harmless
    detail = org.get("/api/v1/traces/tr-b").json()
    assert detail["cost_usd"] is None and detail["unpriced_spans"] == 1  # never a guessed price


def test_secrets_are_redacted_and_long_text_truncated(org):
    secret = "sk-" + "a1B2c3D4" * 5
    org.post("/api/v1/traces/ingest", {"spans": [span("tr-c", "root", None, input=f"use key {secret} please", output="x" * 50_000, metadata={"api_key": secret})]})
    s = org.get("/api/v1/traces/tr-c").json()["spans"][0]
    assert secret not in s["input"] and secret not in str(s["metadata"])
    assert len(s["output"]) < 20_100 and s["output"].endswith("(truncated)")


def test_error_filter_search_and_validation(org):
    org.post("/api/v1/traces/ingest", {"spans": [
        span("tr-ok", "r", None, input="alpha question"),
        span("tr-bad", "r", None, input="beta question", status="error", error="boom"),
    ]})
    assert {t["trace_id"] for t in org.get("/api/v1/traces", params={"status": "error"}).json()} == {"tr-bad"}
    assert {t["trace_id"] for t in org.get("/api/v1/traces", params={"status": "ok", "project": "app"}).json()} >= {"tr-ok"}
    assert [t["trace_id"] for t in org.get("/api/v1/traces", params={"q": "alpha"}).json()] == ["tr-ok"]
    assert [t["trace_id"] for t in org.get("/api/v1/traces", params={"q": "%"}).json()] == []  # LIKE wildcards are escaped
    assert org.post("/api/v1/traces/ingest", {"spans": []}).status_code == 422
    assert org.post("/api/v1/traces/ingest", {"spans": [span("bad id with spaces", "s")]}).status_code == 422
    assert org.post("/api/v1/traces/ingest", {"spans": [span("t", "s", kind="weird")]}).status_code == 422


def test_tenant_isolation_and_permissions(make_org):
    a, b = make_org(), make_org()
    a.post("/api/v1/traces/ingest", {"spans": [span("shared-id", "root", None, input="org A private")]})
    assert b.get("/api/v1/traces/shared-id").status_code == 404
    assert b.get("/api/v1/traces").json() == []
    assert b.post("/api/v1/traces/shared-id/feedback", {"score": 1}).status_code == 404
    b.post("/api/v1/traces/ingest", {"spans": [span("shared-id", "root", None, input="org B own")]})  # same ids in another org do not collide
    assert a.get("/api/v1/traces/shared-id").json()["spans"][0]["input"] == "org A private"
    assert b.get("/api/v1/traces/shared-id").json()["spans"][0]["input"] == "org B own"


def test_api_key_can_ingest_and_feedback_is_recorded(org):
    key = org.post("/api/v1/api-keys", {"name": "sdk", "role": "member"}).json()["api_key"]
    r = org.client.post("/api/v1/traces/ingest", headers={"X-API-Key": key}, json={"spans": [span("tr-k", "r", None)]})
    assert r.status_code == 200 and r.json()["accepted"] == 1
    assert org.client.post("/api/v1/traces/ingest", json={"spans": [span("tr-k2", "r", None)]}).status_code == 401
    assert org.post("/api/v1/traces/tr-k/feedback", {"score": -1, "comment": "wrong price"}).status_code == 201
    assert org.post("/api/v1/traces/tr-k/feedback", {"score": 5}).status_code == 422
    assert org.get("/api/v1/traces/tr-k").json()["feedback"][0]["score"] == -1
    assert org.get("/api/v1/traces", params={"project": "app"}).json()[0]["feedback"] == -1
    assert any(p["project"] == "app" for p in org.get("/api/v1/traces/projects").json())


# ----------------------------------------------------------------------------- SDK
def make_ops(org=None, **kw):
    sent: list[dict] = []
    ops = AgentOps(project="sdk-test", flush_interval=60, transport=sent.append if org is None else None, **kw)
    return ops, sent


def test_sdk_nested_spans_share_a_trace_and_capture_errors():
    ops, sent = make_ops()

    @ops.trace("inner")
    def inner(x):
        return x * 2

    @ops.trace
    def outer(x):
        with ops.span("llm", kind="llm") as sp:
            sp.set_usage("m", "mock", 3, 4)
            sp.set_output("ok")
        return inner(x)

    assert outer(21) == 42
    with pytest.raises(ValueError):
        with ops.span("failing"):
            raise ValueError("nope")
    ops.flush()
    spans = [s for batch in sent for s in batch["spans"]]
    by_name = {s["name"]: s for s in spans}
    assert {s["trace_id"] for s in spans if s["name"] in ("outer", "inner", "llm")} == {by_name["outer"]["trace_id"]}
    assert by_name["inner"]["parent_id"] == by_name["outer"]["span_id"] and by_name["outer"]["parent_id"] is None
    assert by_name["llm"]["input_tokens"] == 3 and by_name["llm"]["kind"] == "llm"
    assert by_name["failing"]["status"] == "error" and "ValueError: nope" in by_name["failing"]["error"]
    assert ops.sent == len(spans) and ops.dropped == 0
    ops.close()


def test_sdk_never_raises_when_the_server_is_down_and_counts_drops():
    def down(_payload):
        raise ConnectionError("server down")

    ops = AgentOps(project="x", flush_interval=60, max_retries=2, transport=down)
    with ops.span("a"):
        pass
    ops.flush()
    assert ops.dropped == 1 and ops.sent == 0
    ops.close()


def test_sdk_end_to_end_against_the_api(org, monkeypatch):
    key = org.post("/api/v1/api-keys", {"name": "sdk-e2e", "role": "member"}).json()["api_key"]

    def post(payload):
        r = org.client.post("/api/v1/traces/ingest", headers={"X-API-Key": key}, json=payload)
        assert r.status_code == 200, r.text

    ops = AgentOps(project="e2e", flush_interval=60, transport=post)
    with ops.span("pipeline", input="q?") as root:
        with ops.span("retrieve", kind="retriever"):
            pass
        root.set_output("answer")
    ops.flush()
    rows = org.get("/api/v1/traces", params={"project": "e2e"}).json()
    assert len(rows) == 1 and rows[0]["name"] == "pipeline" and rows[0]["spans"] == 2 and rows[0]["output_preview"] == "answer"
    ops.close()