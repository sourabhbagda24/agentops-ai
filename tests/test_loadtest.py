"""Load test started from the UI: limits, one-at-a-time, tenant isolation, temporary keys revoked. Locust itself is replaced by a fake process."""
import threading

import pytest
from app.api import loadtest_api


class FakeProc:
    def __init__(self, *_a, **_k):
        self.done = threading.Event()
        self.terminated = False

    def wait(self):
        self.done.wait(10)
        return 0

    def terminate(self):
        self.terminated = True
        self.done.set()


@pytest.fixture()
def fake_locust(monkeypatch):
    procs: list[FakeProc] = []

    def popen(*a, **k):
        p = FakeProc()
        procs.append(p)
        return p

    monkeypatch.setattr(loadtest_api.subprocess, "Popen", popen)
    monkeypatch.setattr(loadtest_api, "_state", {"status": "idle"})
    yield procs
    for p in procs:
        p.done.set()
    for _ in range(50):  # let each background finisher thread end before the next test swaps the state dict
        if loadtest_api._state.get("status") not in ("running", "stopping"):
            break
        threading.Event().wait(0.1)


def test_limits_are_enforced(org, fake_locust):
    for bad in ({"users": 0}, {"users": 201}, {"users": 10, "duration_s": 5}, {"users": 10, "duration_s": 301}):
        assert org.post("/api/v1/loadtest/start", bad).status_code == 422
    assert not fake_locust


def test_start_blocks_a_second_run_and_hides_it_from_other_orgs(make_org, fake_locust):
    a, b = make_org(), make_org()
    r = a.post("/api/v1/loadtest/start", {"users": 5, "duration_s": 10})
    assert r.status_code == 200 and r.json()["status"] == "running" and "org_id" not in r.json()
    assert a.post("/api/v1/loadtest/start", {"users": 5, "duration_s": 10}).status_code == 409
    assert b.post("/api/v1/loadtest/start", {"users": 5, "duration_s": 10}).status_code == 409  # one test at a time on this server
    assert a.get("/api/v1/loadtest/status").json()["status"] == "running"
    assert b.get("/api/v1/loadtest/status").json() == {"status": "idle"}  # another organisation's test is not visible


def test_temporary_keys_are_created_then_revoked_on_stop(org, fake_locust):
    assert org.post("/api/v1/loadtest/start", {"users": 4, "duration_s": 10}).status_code == 200
    keys = [k for k in org.get("/api/v1/api-keys").json() if k["name"].startswith("loadtest-tmp")]
    assert len(keys) == 4 and not any(k["revoked"] for k in keys)
    assert org.post("/api/v1/loadtest/stop", {}).status_code == 200
    assert fake_locust[0].terminated
    for _ in range(50):
        if org.get("/api/v1/loadtest/status").json()["status"] == "stopped":
            break
        threading.Event().wait(0.1)
    assert org.get("/api/v1/loadtest/status").json()["status"] == "stopped"
    keys = [k for k in org.get("/api/v1/api-keys").json() if k["name"].startswith("loadtest-tmp")]
    assert all(k["revoked"] for k in keys)
    assert org.post("/api/v1/loadtest/stop", {}).status_code == 409


def test_missing_locust_gives_a_clear_error(org, monkeypatch):
    monkeypatch.setattr(loadtest_api.importlib.util, "find_spec", lambda _n: None)
    r = org.post("/api/v1/loadtest/start", {"users": 5, "duration_s": 10})
    assert r.status_code == 400 and "pip install" in r.json()["detail"]


def test_prepare_writes_keys_file_for_own_org_and_revokes_old(org, tmp_path, monkeypatch):
    import json

    target = tmp_path / "keys.json"
    monkeypatch.setattr(loadtest_api, "KEYS_FILE", target)
    assert org.post("/api/v1/loadtest/prepare", {}).status_code == 200
    first = json.loads(target.read_text())
    assert first["workflow_id"] is None and len(first["keys"]) == 30
    assert org.post("/api/v1/loadtest/prepare", {}).status_code == 200
    rows = [k for k in org.get("/api/v1/api-keys").json() if k["name"].startswith("loadtest-cli-")]
    assert len(rows) == 60 and sum(not k["revoked"] for k in rows) == 30  # the previous 30 were revoked
    # the new keys really work for ingest, as Locust will use them
    new = json.loads(target.read_text())["keys"][0]
    assert org.client.post("/api/v1/traces/ingest", headers={"X-API-Key": new}, json={"spans": [{"trace_id": "t-prep", "span_id": "s", "name": "x", "project": "load-tests"}]}).status_code == 200