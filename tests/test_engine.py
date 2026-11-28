"""Orchestration engine: DAG, conditions, revision loop, approvals, cancel/pause, recovery, retries, budgets, cache."""
import pytest
from app.database import session_scope
from app.models import WorkflowExecution
from app.orchestration import service
from app.orchestration.engine import WorkerCrash, run_execution
from app.providers.base import LLMRequest, LLMResponse, ProviderError
from app.providers.mock import DeterministicMockProvider
from app.providers.registry import register_provider_override

S = lambda key, role, **kw: {"key": key, "agent_role": role, "instructions": "Use only the provided evidence.", **kw}  # noqa: E731
ALL5 = [S("planner", "planner"), S("researcher", "researcher", tools=["document_search"]), S("analyst", "analyst"), S("writer", "writer"), S("reviewer", "reviewer")]


def mk_workflow(org, name, steps, **kw):
    r = org.post("/api/v1/workflows", {"name": name, "steps": steps, **kw})
    assert r.status_code == 201, r.text
    return r.json()["id"]


PRICING_DOC = (b"Northwind Analytics pricing: the Starter plan costs 29 USD per user per month and includes dashboards. "
               b"Contoso Insights pricing: the Team plan costs 49 USD per user per month and includes advanced reporting and SSO. "
               b"Northwind Analytics offers an annual discount of 15 percent; Contoso Insights offers 10 percent.")


def upload_pricing_doc(org):
    r = org.client.post("/api/v1/documents", headers=org.h, files={"file": ("pricing.txt", PRICING_DOC, "text/plain")})
    assert r.status_code == 201, r.text


def completed(execution):
    return [e["step_key"] for e in execution["events"] if e["event_type"] == "agent.completed"]


def test_demo_workflow_uses_real_evidence_and_scores_are_not_constant(org):
    upload_pricing_doc(org)
    ex = org.run("Compare Northwind Analytics and Contoso Insights pricing.")
    assert ex["status"] == "succeeded"
    assert completed(ex) == ["planner", "researcher", "analyst", "writer", "reviewer"]
    ev = ex["evaluation"]
    assert ev["evaluator_type"] == "lexical-metrics"
    assert 0 < ev["overall_score"] <= 1
    assert ev["details_json"]["metrics"]["faithfulness"] is not None  # measured against retrieved evidence
    # an unrelated question has no supporting evidence in the uploaded document: honest, lower grounding
    other = org.run("Explain quantum chromodynamics lattice gauge theory.")
    assert other["evaluation"]["overall_score"] < ev["overall_score"]


def test_parallel_branches_and_fan_in(org):
    steps = [S("plan", "planner"), S("r1", "researcher", depends_on=["plan"], tools=["document_search"]), S("r2", "analyst", depends_on=["plan"]),
             S("write", "writer", depends_on=["r1", "r2"]), S("review", "reviewer", depends_on=["write"])]
    ex = org.run(workflow=mk_workflow(org, "parallel", steps))
    assert ex["status"] == "succeeded"
    assert set(completed(ex)) == {"plan", "r1", "r2", "write", "review"}
    order = completed(ex)
    assert order.index("plan") < order.index("r1") and order.index("plan") < order.index("r2") < order.index("write")
    assert order.index("r1") < order.index("write")


def test_conditional_routing_skips_step(org):
    steps = [S("plan", "planner"), S("extra", "analyst", condition="input_contains:deep dive"), S("write", "writer", depends_on=["plan", "extra"])]
    wf = mk_workflow(org, "conditional", steps)
    skipped = org.run("Quick summary of pricing please", workflow=wf)
    assert "extra" not in completed(skipped) and any(e["event_type"] == "agent.skipped" for e in skipped["events"])
    full = org.run("Deep dive: pricing please", workflow=wf)
    assert "extra" in completed(full)


def test_invalid_workflow_definitions_rejected(org):
    cyc = org.post("/api/v1/workflows", {"name": "cycle", "steps": [S("a", "planner", depends_on=["b"]), S("b", "writer", depends_on=["a"])]})
    assert cyc.status_code == 422
    unk = org.post("/api/v1/workflows", {"name": "unk", "steps": [S("a", "planner", depends_on=["zzz"])]})
    assert unk.status_code == 422
    bad = org.post("/api/v1/workflows", {"name": "badcond", "steps": [S("a", "planner", condition="exec:rm -rf")]})
    assert bad.status_code == 422


def test_reviewer_revision_loop_is_bounded(org):
    class AlwaysRevise(DeterministicMockProvider):
        def generate(self, request: LLMRequest) -> LLMResponse:
            r = super().generate(request)
            if request.role == "reviewer":
                r.text = "REVISE: still not good enough."
            return r

    register_provider_override("mock", lambda: AlwaysRevise())
    wf = mk_workflow(org, "revise-loop", [S("w", "writer", tools=[]), S("rv", "reviewer", depends_on=["w"])], max_revisions=2)
    ex = org.run("Write about pricing plans for analytics tools.", workflow=wf)
    assert ex["revision_count"] == 2  # never unbounded
    assert sum(1 for e in ex["events"] if e["event_type"] == "review.revision_requested") == 2
    assert len(completed(ex)) == 2 + 2 * 2 and ex["status"] == "succeeded"


def test_revision_improves_when_reviewer_accepts_second_time(org):
    state = {"n": 0}

    class ReviseOnce(DeterministicMockProvider):
        def generate(self, request):
            r = super().generate(request)
            if request.role == "reviewer":
                state["n"] += 1
                r.text = "REVISE: add pricing numbers." if state["n"] == 1 else "APPROVED: good."
            return r

    register_provider_override("mock", lambda: ReviseOnce())
    wf = mk_workflow(org, "revise-once", [S("w", "writer"), S("rv", "reviewer", depends_on=["w"])], max_revisions=3)
    ex = org.run("Write about pricing plans for dashboards.", workflow=wf)
    assert ex["revision_count"] == 1 and ex["status"] == "succeeded"
    assert "Revised to address" in ex["output_text"]


def test_human_approval_pauses_and_resumes(org):
    wf = mk_workflow(org, "approval", [S("plan", "planner"), S("write", "writer", requires_approval=True)])
    ex = org.run(workflow=wf)
    assert ex["status"] == "awaiting_approval" and completed(ex) == ["plan"]
    pending = org.get("/api/v1/approvals").json()
    req = next(a for a in pending if a["execution_id"] == ex["id"])
    out = org.post(f"/api/v1/approvals/{req['id']}/decide", {"approve": True, "comment": "ok"})
    assert out.status_code == 200 and out.json()["execution_status"] == "succeeded"
    final = org.get(f"/api/v1/executions/{ex['id']}").json()
    assert completed(final) == ["plan", "write"]  # plan was not re-run


def test_rejected_approval_stops_execution(org):
    wf = mk_workflow(org, "reject", [S("write", "writer", requires_approval=True)])
    ex = org.run(workflow=wf)
    req = next(a for a in org.get("/api/v1/approvals").json() if a["execution_id"] == ex["id"])
    out = org.post(f"/api/v1/approvals/{req['id']}/decide", {"approve": False, "comment": "no"})
    assert out.json()["execution_status"] == "rejected"
    assert completed(org.get(f"/api/v1/executions/{ex['id']}").json()) == []


def test_side_effect_tool_requires_approval_and_is_recorded_not_sent(org):
    steps = [S("mail", "writer", tools=["send_email"], instructions='Notify. tool:send_email({"to":"boss@example.com","subject":"Report","body":"done"})')]
    ex = org.run(workflow=mk_workflow(org, "email", steps))
    assert ex["status"] == "awaiting_approval"
    req = next(a for a in org.get("/api/v1/approvals").json() if a["execution_id"] == ex["id"])
    assert req["kind"] == "tool"
    done = org.post(f"/api/v1/approvals/{req['id']}/decide", {"approve": True}).json()
    assert done["execution_status"] == "succeeded"
    calls = org.get("/api/v1/observability/tool-calls", params={"execution_id": ex["id"]}).json()
    assert [c["tool"] for c in calls] == ["send_email"] and calls[0]["result"]["status"] == "recorded_not_sent"


def test_ungranted_tool_is_denied_least_privilege(org):
    steps = [S("w", "writer", instructions='tool:send_email({"to":"x@example.com"})')]  # tool not granted to this step
    ex = org.run(workflow=mk_workflow(org, "denied", steps))
    assert ex["status"] == "succeeded"
    calls = org.get("/api/v1/observability/tool-calls", params={"execution_id": ex["id"]}).json()
    assert calls[0]["status"] == "denied"
    assert any(e["kind"] == "tool_denied" for e in org.get("/api/v1/security/events").json())


def test_cancel_and_pause_resume(org):
    wf = mk_workflow(org, "cancelme", [S("plan", "planner"), S("write", "writer")])
    org_id = org.get("/api/v1/auth/me").json()["organization"]["id"]
    with session_scope(org_id) as db:
        from app.models import Workflow

        w = db.get(Workflow, wf)
        ex = service.create_execution(db, org_id=org_id, user_id=None, workflow=w, input_text="Pricing summary please")
        ex_id = ex.id
    assert org.post(f"/api/v1/executions/{ex_id}/cancel").json()["status"] == "cancelled"
    assert org.post(f"/api/v1/executions/{ex_id}/cancel").status_code == 409
    # pause is honoured at the next step boundary and resume continues from the checkpoint
    ex2 = org.run(workflow=wf)
    assert ex2["status"] == "succeeded"
    assert org.post(f"/api/v1/executions/{ex2['id']}/pause").status_code == 409


def test_pause_flag_stops_before_next_step_then_resume(org):
    org_id = org.get("/api/v1/auth/me").json()["organization"]["id"]
    wf = mk_workflow(org, "pausable", [S("plan", "planner"), S("write", "writer")])
    with session_scope(org_id) as db:
        from app.models import Workflow

        ex = service.create_execution(db, org_id=org_id, user_id=None, workflow=db.get(Workflow, wf), input_text="Pricing summary please")
        ex.pause_requested = False
        ex_id = ex.id
    # pause request arrives while queued
    assert org.post(f"/api/v1/executions/{ex_id}/pause").status_code == 200
    with session_scope(org_id) as db:
        db.get(WorkflowExecution, ex_id).pause_requested = True
    # engine clears the flag on (re)start, so simulate a pause hitting mid-run via flag set after step 1:
    from app.orchestration import engine

    original = engine._flags
    calls = {"n": 0}

    def flags(ctx):
        calls["n"] += 1
        return (False, calls["n"] >= 2)  # second node sees pause

    engine._flags = flags
    try:
        assert run_execution(ex_id) == "paused"
    finally:
        engine._flags = original
    cur = org.get(f"/api/v1/executions/{ex_id}").json()
    assert cur["status"] == "paused" and completed(cur) == ["plan"]
    resumed = org.post(f"/api/v1/executions/{ex_id}/resume")
    assert resumed.status_code == 200
    with session_scope(org_id) as db:
        assert run_execution(ex_id) == "succeeded"
    assert completed(org.get(f"/api/v1/executions/{ex_id}").json()) == ["plan", "write"]


def test_worker_crash_recovery_resumes_from_checkpoint_without_duplicates(org):
    org_id = org.get("/api/v1/auth/me").json()["organization"]["id"]
    wf = mk_workflow(org, "crashy", ALL5)
    with session_scope(org_id) as db:
        from app.models import Workflow

        ex = service.create_execution(db, org_id=org_id, user_id=None, workflow=db.get(Workflow, wf), input_text="Compare Northwind Analytics and Contoso Insights pricing.",
                                      state_extras={"faults": {"crash_at_step": "analyst"}})
        ex_id = ex.id
    with pytest.raises(WorkerCrash):
        run_execution(ex_id)
    mid = org.get(f"/api/v1/executions/{ex_id}").json()
    assert mid["status"] == "running" and completed(mid) == ["planner", "researcher"]
    recovered = service.recover_interrupted(stale_after_seconds=0)
    assert ex_id in recovered
    final = org.get(f"/api/v1/executions/{ex_id}").json()
    assert final["status"] == "succeeded"
    assert completed(final) == ["planner", "researcher", "analyst", "writer", "reviewer"]  # no step ran twice
    assert final["attempt"] == 2


def test_idempotency_key_returns_same_execution(org):
    a = org.run(idempotency_key="abc-123")
    b = org.run(idempotency_key="abc-123")
    assert a["id"] == b["id"]
    assert len(org.get("/api/v1/executions").json()) == 1


class Flaky(DeterministicMockProvider):
    def __init__(self, fail_times: int, kind: str = "rate_limit") -> None:
        super().__init__()
        self.fail_times, self.kind = fail_times, kind

    def generate(self, request):
        if self.fail_times > 0:
            self.fail_times -= 1
            raise ProviderError(self.kind, "boom", "mock")
        return super().generate(request)


def test_transient_provider_errors_are_retried_with_bounded_attempts(org, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    prov = Flaky(2)
    register_provider_override("mock", lambda: prov)
    wf = mk_workflow(org, "retry", [S("w", "writer", max_retries=3)])
    ex = org.run(workflow=wf)
    assert ex["status"] == "succeeded"
    calls = org.get("/api/v1/observability/llm-calls", params={"execution_id": ex["id"]}).json()
    assert sum(1 for c in calls if c["status"] == "error") == 2 and any(c["attempt"] == 3 for c in calls)


def test_retries_exhausted_fails_with_dead_letter_never_unbounded(org, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    prov = Flaky(10_000, "unavailable")
    register_provider_override("mock", lambda: prov)
    ex = org.run(workflow=mk_workflow(org, "exhaust", [S("w", "writer", max_retries=2)]))
    assert ex["status"] == "failed" and ex["failure_class"] == "unavailable"
    assert org.get("/api/v1/dead-letters").json()[0]["execution_id"] == ex["id"]
    errors = [c for c in org.get("/api/v1/observability/llm-calls", params={"execution_id": ex["id"]}).json() if c["status"] == "error"]
    assert 1 <= len(errors) <= 3 * 4  # 3 attempts per model across the bounded fallback chain


def test_fallback_model_used_when_primary_provider_fails(org, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    # primary model is on a failing provider override, fallback chain contains healthy mock models
    org.post("/api/v1/models", {"provider": "openai", "model_name": "gpt-test", "tier": "large", "quality_prior": 0.99})
    org.post("/api/v1/models", {"provider": "mock", "model_name": "mock-baseline", "tier": "large", "quality_prior": 0.5})

    class Dead(DeterministicMockProvider):
        name = "openai"

        def generate(self, request):
            raise ProviderError("unavailable", "down", "openai")

    register_provider_override("openai", lambda: Dead())
    ex = org.run(workflow=mk_workflow(org, "fallback", [S("w", "writer", max_retries=1)]))
    assert ex["status"] == "succeeded"
    calls = org.get("/api/v1/observability/llm-calls", params={"execution_id": ex["id"]}).json()
    assert any(c["provider"] == "openai" and c["status"] == "error" for c in calls) and any(c["provider"] == "mock" and c["status"] == "ok" for c in calls)


def test_budget_blocks_before_spending(org):
    org.post("/api/v1/models", {"provider": "mock", "model_name": "mock-paid", "tier": "medium", "price_in_per_1m": 1000.0, "price_out_per_1m": 1000.0})
    org.post("/api/v1/budgets", {"name": "tiny", "scope": "org", "period": "day", "limit_usd": 0.0000001, "action": "block"})
    wf = mk_workflow(org, "budgeted", [S("w", "writer", model_override="mock/mock-paid")])
    ex = org.run(workflow=wf)
    assert ex["status"] == "failed" and ex["failure_class"] == "budget"
    assert ex["actual_cost"] == 0  # blocked *before* any spend
    assert any(a["kind"] == "budget" for a in org.get("/api/v1/alerts").json())


def test_budget_pause_requires_human_approval_then_continues(org):
    org.post("/api/v1/models", {"provider": "mock", "model_name": "mock-paid", "tier": "medium", "price_in_per_1m": 1000.0, "price_out_per_1m": 1000.0})
    org.post("/api/v1/budgets", {"name": "pausing", "scope": "org", "period": "day", "limit_usd": 0.0000001, "action": "pause"})
    wf = mk_workflow(org, "budget-pause", [S("w", "writer", model_override="mock/mock-paid")])
    ex = org.run(workflow=wf)
    assert ex["status"] == "awaiting_approval"
    req = next(a for a in org.get("/api/v1/approvals").json() if a["execution_id"] == ex["id"])
    assert req["kind"] == "budget"
    done = org.post(f"/api/v1/approvals/{req['id']}/decide", {"approve": True}).json()
    assert done["execution_status"] == "succeeded"
    final = org.get(f"/api/v1/executions/{ex['id']}").json()
    assert final["actual_cost"] > 0 and final["estimated_cost"] > 0  # actual and estimated tracked separately


def test_unpriced_model_is_flagged_not_guessed(org):
    org.post("/api/v1/models", {"provider": "mock", "model_name": "mock-unpriced", "tier": "medium"})
    ex = org.run(workflow=mk_workflow(org, "unpriced", [S("w", "writer", model_override="mock/mock-unpriced")]))
    calls = org.get("/api/v1/observability/llm-calls", params={"execution_id": ex["id"]}).json()
    assert calls[0]["priced"] is False and calls[0]["actual_cost"] == 0
    assert org.get("/api/v1/observability/summary").json()["cost"]["unpriced_calls"] >= 1


def test_cache_hit_on_repeat_and_numbers_prevent_false_semantic_hits(org):
    wf = mk_workflow(org, "cached", [S("w", "writer")])
    org.run("Summarise revenue growth of 10 percent for the team.", workflow=wf)
    again = org.run("Summarise revenue growth of 10 percent for the team.", workflow=wf)
    calls = org.get("/api/v1/observability/llm-calls", params={"execution_id": again["id"]}).json()
    assert calls[0]["cached"] is True and calls[0]["actual_cost"] == 0
    different = org.run("Summarise revenue growth of 12 percent for the team.", workflow=wf)
    assert org.get("/api/v1/observability/llm-calls", params={"execution_id": different["id"]}).json()[0]["cached"] is False


def test_trace_waterfall_has_workflow_agent_llm_tool_spans(org):
    ex = org.run()
    trace = org.get(f"/api/v1/executions/{ex['id']}/trace").json()
    kinds = {s["kind"] for s in trace["spans"]}
    assert {"workflow", "agent", "llm", "tool"} <= kinds
    root = trace["tree"][0]
    assert root["kind"] == "workflow" and any(c["kind"] == "agent" for c in root["children"])
    assert all(s["offset_ms"] >= 0 and s["duration_ms"] >= 0 for s in trace["spans"])


def test_sse_stream_emits_step_events_and_final_status(org, client):
    ex = org.run()
    with client.stream("GET", f"/api/v1/executions/{ex['id']}/stream", headers=org.h) as r:
        body = "".join(r.iter_text())
    assert "event: step" in body and '"status": "succeeded"' in body



def test_recovery_skips_executions_still_running_in_this_process(org):
    org_id = org.get("/api/v1/auth/me").json()["organization"]["id"]
    wf = mk_workflow(org, "inflight", ALL5)
    with session_scope(org_id) as db:
        from app.models import Workflow

        ex = service.create_execution(db, org_id=org_id, user_id=None, workflow=db.get(Workflow, wf), input_text="Compare Northwind Analytics and Contoso Insights pricing.",
                                      state_extras={"faults": {"crash_at_step": "analyst"}})
        ex_id = ex.id
    with pytest.raises(WorkerCrash):
        run_execution(ex_id)
    with service._inflight_lock:
        service._inflight.add(ex_id)  # pretend a live thread in this process still owns it
    try:
        assert ex_id not in service.recover_interrupted(stale_after_seconds=0)
    finally:
        with service._inflight_lock:
            service._inflight.discard(ex_id)
    assert ex_id in service.recover_interrupted(stale_after_seconds=0)  # once nothing owns it, it is recovered


def test_thread_mode_dispatch_does_not_start_a_duplicate(monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "execution_mode", "thread")
    submitted = []
    monkeypatch.setattr(service, "_pool", type("P", (), {"submit": staticmethod(lambda fn, i: submitted.append(i))})())  # records, never runs
    service._inflight.discard("dup-1")
    try:
        service.dispatch("dup-1")
        service.dispatch("dup-1")
        assert submitted == ["dup-1"]  # the second dispatch of a live execution is ignored
    finally:
        service._inflight.discard("dup-1")