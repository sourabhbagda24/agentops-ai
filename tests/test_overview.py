"""Dashboard overview: the lists the Overview cards need are filled, numbers match the runs, and the query count does NOT grow with history."""
import pytest
from app.database import engine
from sqlalchemy import event


@pytest.fixture
def count_sql():
    seen: list[str] = []

    def hook(conn, cursor, statement, parameters, context, executemany):
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", hook)
    yield seen
    event.remove(engine, "before_cursor_execute", hook)


def overview(org, seen=None):
    if seen is not None:
        seen.clear()
    r = org.get("/api/v1/metrics/overview")
    assert r.status_code == 200, r.text
    return r.json()


def test_overview_fills_trend_usage_and_agent_performance_from_real_runs(org):
    assert overview(org)["executions_total"] == 0  # empty org: zeros and empty lists, no crash
    for _ in range(3):
        org.run()
    d = overview(org)
    assert d["executions_total"] == 3 and d["executions_succeeded"] == 3 and d["success_rate"] == 1.0
    assert d["total_tokens"] > 0 and d["avg_latency_ms"] is not None and d["avg_evaluation_score"] is not None and d["latest_trace_id"]
    assert d["quality_trend"] and sum(p["n"] for p in d["quality_trend"]) == 3
    assert d["model_usage"] and all({"model", "calls", "tokens", "cost"} <= set(m) for m in d["model_usage"])
    roles = {a["agent"]: a for a in d["agent_performance"]}
    assert {"planner", "researcher", "writer"} <= set(roles) and all(isinstance(a["calls"], int) and a["error_rate"] == 0.0 for a in roles.values())
    assert all(isinstance(a["avg_latency_ms"], (int, float, type(None))) for a in roles.values())  # numbers, never strings
    assert d["agents_total"] >= 5 and d["agents_active"] >= 1 and d["workflows_total"] >= 1


def test_overview_query_count_is_flat_as_history_grows(org, count_sql):
    org.run()
    overview(org)  # warm up (lazy imports, auth lookups)
    few = len(count_sql) and (overview(org, count_sql), len(count_sql))[1]
    for _ in range(6):
        org.run()
    many = (overview(org, count_sql), len(count_sql))[1]
    assert many == few, f"query count grew with history: {few} -> {many}"  # the old version issued one query per execution
    assert many <= 25


def test_overview_is_scoped_to_the_callers_organisation(make_org):
    a, b = make_org(), make_org()
    a.run()
    assert overview(a)["executions_total"] == 1
    d = overview(b)
    assert d["executions_total"] == 0 and d["model_usage"] == [] and d["quality_trend"] == []