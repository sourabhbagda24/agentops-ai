"""Original Phase-1 tests, kept and adapted to the fixtures: they must keep passing on the full platform."""


def test_health_and_authentication(client, org):
    assert client.get("/healthz").json()["status"] == "ok"
    response = org.get("/api/v1/auth/me")
    assert response.status_code == 200
    assert response.json()["organization"]["name"].startswith("Test Org")
    assert response.json()["role"] == "owner"


def test_workflow_execution_persists_trace_evaluation_and_metrics(org):
    workflow = org.post("/api/v1/workflows", {
        "name": "Five agent verification", "description": "Deterministic local run",
        "steps": [{"agent_role": role, "instructions": "Stay bounded and cite evidence."} for role in ["planner", "researcher", "analyst", "writer", "reviewer"]],
    })
    assert workflow.status_code == 201, workflow.text
    execution = org.post(f"/api/v1/workflows/{workflow.json()['id']}/execute", {"input_text": "Compare five competitors."})
    assert execution.status_code == 200, execution.text
    payload = execution.json()
    assert payload["status"] == "succeeded"
    assert payload["trace_id"]
    assert len([e for e in payload["events"] if e["event_type"] == "agent.completed"]) >= 5
    assert payload["evaluation"]["evaluator_type"] == "lexical-metrics"
    metrics = org.get("/api/v1/metrics/overview")
    assert metrics.status_code == 200
    assert metrics.json()["executions_succeeded"] == 1
    assert metrics.json()["total_tokens"] > 0


def test_tenant_isolation(make_org):
    first, second = make_org("First"), make_org("Second")
    a, b = first.get("/api/v1/agents"), second.get("/api/v1/agents")
    assert a.status_code == b.status_code == 200
    assert {x["id"] for x in a.json()}.isdisjoint({x["id"] for x in b.json()})
