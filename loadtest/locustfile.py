"""Locust load test for AgentOps. Mixed, read-heavy traffic like a dashboard plus API clients, with a few real workflow runs.

    python loadtest/seed.py --email load@example.com --password '...' --keys 30
    locust -f loadtest/locustfile.py --host http://localhost:8000            # web UI on http://localhost:8089
    locust -f loadtest/locustfile.py --host http://localhost:8000 --headless -u 50 -r 5 -t 120s --csv loadtest/out/run

Workflow runs use whatever models the organisation has enabled. With only the built-in mock models this measures the PLATFORM (API, database,
queue, threads), not a real LLM provider. Do not point it at a paid LLM provider key unless you mean to spend money.
The run "workflow end-to-end" is a synthetic metric: time from POST execute until the execution reaches a final status.
"""
import json
import os
import time
import urllib.request
import uuid
from datetime import UTC, datetime
from itertools import count
from pathlib import Path

from locust import HttpUser, between, events, task

CFG = json.loads(Path(os.environ.get("LOADTEST_CONFIG") or Path(__file__).with_name("keys.json")).read_text())  # LOADTEST_CONFIG is set when started from the AgentOps UI
KEYS = CFG["keys"]
WORKFLOW_ID = CFG.get("workflow_id")  # None = do not run workflows (no LLM calls, no cost)
_next_key = count()
QUESTIONS = ["How much is the Enterprise plan per user?", "Which plan includes SSO?", "What is the annual discount for Contoso?", "How long is the Northwind trial?"]
FINAL = {"succeeded", "failed", "cancelled", "completed"}


class ApiUser(HttpUser):
    wait_time = between(0.5, 2.0)

    def on_start(self) -> None:
        self.n = 0
        self.client.headers["X-API-Key"] = KEYS[next(_next_key) % len(KEYS)]

    @task(6)
    def dashboard(self) -> None:
        self.client.get("/api/v1/metrics/overview", name="GET /metrics/overview")
        self.client.get("/api/v1/alerts", name="GET /alerts")

    @task(4)
    def list_executions(self) -> None:
        self.client.get("/api/v1/executions?limit=20", name="GET /executions")

    @task(2)
    def list_workflows(self) -> None:
        self.client.get("/api/v1/workflows", name="GET /workflows")

    @task(4)
    def search_documents(self) -> None:
        self.n += 1
        self.client.get("/api/v1/documents/search", params={"q": QUESTIONS[self.n % len(QUESTIONS)], "top_k": 5}, name="GET /documents/search")

    @task(3)
    def ingest_traces(self) -> None:
        self.n += 1
        tid = f"lt-{id(self):x}-{self.n}-{int(time.time() * 1000)}"
        spans = [{"trace_id": tid, "span_id": "root", "name": "answer", "project": "loadtest", "input": "q", "output": "a", "duration_ms": 120}]
        spans += [{"trace_id": tid, "span_id": f"s{i}", "parent_id": "root", "name": f"step{i}", "kind": "llm", "model": "mock-small", "provider": "mock",
                   "input_tokens": 100, "output_tokens": 50, "duration_ms": 30} for i in range(4)]
        self.client.post("/api/v1/traces/ingest", json={"spans": spans}, name="POST /traces/ingest (5 spans)")

    @task(2)
    def list_traces(self) -> None:
        self.client.get("/api/v1/traces", params={"project": "loadtest", "limit": 30}, name="GET /traces")

    @task(1)
    def run_workflow(self) -> None:
        if not WORKFLOW_ID:
            return
        self.n += 1
        started = time.perf_counter()
        with self.client.post(f"/api/v1/workflows/{WORKFLOW_ID}/execute", json={"input_text": QUESTIONS[self.n % len(QUESTIONS)]}, name="POST /workflows/execute", catch_response=True) as r:
            if r.status_code not in (200, 202):
                r.failure(f"HTTP {r.status_code}")
                return
            eid = r.json()["id"]
            status = r.json()["status"]
        deadline = time.time() + 120
        while status not in FINAL and time.time() < deadline:
            time.sleep(1.0)
            with self.client.get(f"/api/v1/executions/{eid}", name="GET /executions/{id} (poll)", catch_response=True) as p:
                if p.status_code != 200:
                    p.failure(f"HTTP {p.status_code}")
                    break
                status = p.json()["status"]
        ok = status == "succeeded"
        events.request.fire(request_type="E2E", name="workflow end-to-end", response_time=(time.perf_counter() - started) * 1000, response_length=0,
                            exception=None if ok else RuntimeError(f"final status {status}"), context={})


@events.test_stop.add_listener
def publish_result_to_agentops(environment, **_kwargs) -> None:
    """When the test stops, send the result to AgentOps as a trace (project "load-tests") so it shows on the Traces page. Never fails the test."""
    try:
        stats = environment.stats
        total = stats.total
        if not total.num_requests:
            return
        users = getattr(environment.runner, "target_user_count", None) or "?"
        trace_id, root_id = f"loadtest-{uuid.uuid4().hex[:12]}", "root"
        started = datetime.fromtimestamp(stats.start_time, UTC).isoformat()
        seconds = max(0.0, (stats.last_request_timestamp or stats.start_time) - stats.start_time)
        fail_pct = 100.0 * total.num_failures / max(1, total.num_requests)
        lines = [f"{'endpoint':34s} {'reqs':>6s} {'fails':>6s} {'median':>8s} {'p95':>8s} {'p99':>8s}"]
        spans = []
        for (name, _method), e in sorted(stats.entries.items()):
            row = f"{name[:34]:34s} {e.num_requests:6d} {e.num_failures:6d} {e.median_response_time:7.0f}ms {e.get_response_time_percentile(0.95):7.0f}ms {e.get_response_time_percentile(0.99):7.0f}ms"
            lines.append(row)
            spans.append({"trace_id": trace_id, "span_id": f"s{len(spans) + 1}", "parent_id": root_id, "project": "load-tests", "name": name, "kind": "tool",
                          "status": "error" if e.num_failures else "ok", "input": f"{e.num_requests} requests, {e.num_failures} failed", "output": row,
                          "duration_ms": float(e.median_response_time or 0), "started_at": started,
                          "metadata": {"requests": e.num_requests, "failures": e.num_failures, "median_ms": e.median_response_time,
                                       "p95_ms": e.get_response_time_percentile(0.95), "p99_ms": e.get_response_time_percentile(0.99)}})
        summary = (f"{users} users, {seconds:.0f}s, {total.num_requests} requests, {total.num_failures} failed ({fail_pct:.1f}%), "
                   f"median {total.median_response_time:.0f} ms, p95 {total.get_response_time_percentile(0.95):.0f} ms, {total.total_rps:.1f} req/s")
        root = {"trace_id": trace_id, "span_id": root_id, "parent_id": None, "project": "load-tests", "name": f"Load test: {users} users", "kind": "chain",
                "status": "error" if fail_pct >= 1 else "ok", "input": f"host {environment.host}", "output": summary + "\n\n" + "\n".join(lines),
                "duration_ms": seconds * 1000, "started_at": started, "tags": ["locust"], "metadata": {"users": str(users), "fail_pct": round(fail_pct, 2)}}
        req = urllib.request.Request(f"{environment.host}/api/v1/traces/ingest", data=json.dumps({"spans": [root, *spans]}).encode(),
                                     headers={"Content-Type": "application/json", "X-API-Key": os.environ.get("AGENTOPS_REPORT_KEY") or KEYS[0]}, method="POST")
        urllib.request.urlopen(req, timeout=20).read()  # noqa: S310 - host is the operator's own server
        print(f"[agentops] load test result saved: Traces page, project 'load-tests' ({summary})")
    except Exception as exc:  # noqa: BLE001 - reporting must never break the test run
        print(f"[agentops] could not save the load test result: {exc}")