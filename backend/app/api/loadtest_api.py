"""Run a load test from the AgentOps UI (admin only) and keep the result in Traces (project "load-tests").

The test itself is Locust, started as a separate process (so the load generator does not run inside the server), using temporary member API keys that
are revoked when it ends. By default it does NOT start workflows, so no LLM provider is called and nothing is billed. One test runs at a time.
The load generator shares this machine with the server, so numbers are a floor, not a forecast for a real server.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
from datetime import timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..audit import audit
from ..database import get_db, session_scope
from ..models import User, Workflow, now_utc
from ..models_platform import ApiKey, TraceSpan
from ..security import generate_api_key, get_current_user, require

router = APIRouter(prefix="/api/v1", tags=["loadtest"])

LOCUSTFILE = Path(__file__).resolve().parents[3] / "loadtest" / "locustfile.py"
KEYS_FILE = LOCUSTFILE.with_name("keys.json")  # read by locustfile.py when you run Locust yourself
MAX_USERS, MAX_SECONDS, MAX_KEYS = 200, 300, 30
_lock = threading.Lock()
_state: dict = {"status": "idle"}
_proc: subprocess.Popen | None = None


class StartIn(BaseModel):
    users: int = Field(default=50, ge=1, le=MAX_USERS)
    duration_s: int = Field(default=60, ge=10, le=MAX_SECONDS)
    include_workflows: bool = False  # True runs real workflows with whatever models the org has enabled: real providers cost money


def _public(org_id: str | None = None) -> dict:
    if org_id is not None and _state.get("org_id") != org_id:
        return {"status": "idle"}  # another organisation's test is none of your business
    out = {k: v for k, v in _state.items() if k != "org_id"}
    if out.get("status") == "running":
        out["elapsed_s"] = round((now_utc() - _state["started_at"]).total_seconds(), 1)
    return out


def _finish(proc: subprocess.Popen, org_id: str, key_ids: list[str], log_path: Path, workdir: tempfile.TemporaryDirectory) -> None:
    code = proc.wait()
    trace_id, error = None, None
    try:
        with session_scope(org_id) as db:
            for kid in key_ids:
                key = db.get(ApiKey, kid)
                if key:
                    key.revoked = True
            trace_id = db.scalar(select(TraceSpan.trace_id).where(TraceSpan.organization_id == org_id, TraceSpan.project == "load-tests", TraceSpan.parent_id.is_(None))
                                 .order_by(TraceSpan.created_at.desc()).limit(1))
    except Exception as exc:  # noqa: BLE001 - never leave the state stuck on "running"
        error = f"cleanup failed: {type(exc).__name__}"
    stopped = _state.get("status") == "stopping"
    if code not in (0, None) and not stopped:
        try:
            error = (log_path.read_text(errors="replace")[-600:] or f"locust exited with code {code}").strip()
        except OSError:
            error = f"locust exited with code {code}"
    with _lock:
        _state.update(status="stopped" if stopped else ("failed" if error else "finished"), finished_at=now_utc(), trace_id=trace_id if not error or stopped else None, error=error)
    workdir.cleanup()


@router.post("/loadtest/start")
def start(payload: StartIn, request: Request, db=Depends(get_db), user: User = Depends(require("loadtest.run"))) -> dict:
    global _proc
    if importlib.util.find_spec("locust") is None:
        raise HTTPException(status_code=400, detail='Locust is not installed. Run: pip install "locust>=2.29,<3"')
    if not LOCUSTFILE.is_file():
        raise HTTPException(status_code=500, detail="loadtest/locustfile.py is missing")
    with _lock:
        if _state.get("status") in ("running", "stopping"):
            raise HTTPException(status_code=409, detail="A load test is already running")
        workflow_id = None
        if payload.include_workflows:
            wf = db.scalar(select(Workflow).where(Workflow.organization_id == user.organization_id, Workflow.status == "active").order_by(Workflow.created_at))
            if wf is None:
                raise HTTPException(status_code=400, detail="This organisation has no workflow to run")
            workflow_id = wf.id
        keys, key_ids = [], []
        for i in range(min(payload.users, MAX_KEYS)):
            full, prefix, digest = generate_api_key()
            row = ApiKey(organization_id=user.organization_id, name=f"loadtest-tmp-{i + 1}", prefix=prefix, key_hash=digest, role="member", expires_at=now_utc() + timedelta(days=1))
            db.add(row)
            db.flush()
            keys.append(full)
            key_ids.append(row.id)
        audit(db, user, "loadtest.start", "loadtest", None, detail={"users": payload.users, "duration_s": payload.duration_s, "include_workflows": payload.include_workflows})
        db.commit()
        workdir = tempfile.TemporaryDirectory(prefix="agentops-loadtest-")
        cfg = Path(workdir.name) / "config.json"
        cfg.write_text(json.dumps({"keys": keys, "workflow_id": workflow_id}))
        log_path = Path(workdir.name) / "locust.log"
        port = (request.scope.get("server") or ("127.0.0.1", 8000))[1] or 8000
        rate = max(1, min(20, payload.users // 10 or 1))
        cmd = [sys.executable, "-m", "locust", "-f", str(LOCUSTFILE), "--host", f"http://127.0.0.1:{port}", "--headless", "-u", str(payload.users), "-r", str(rate),
               "-t", f"{payload.duration_s}s", "--only-summary"]
        env = {**os.environ, "LOADTEST_CONFIG": str(cfg)}
        with open(log_path, "wb") as log:
            _proc = subprocess.Popen(cmd, env=env, stdout=log, stderr=subprocess.STDOUT, cwd=workdir.name)  # noqa: S603 - fixed command, validated numbers
        _state.clear()
        _state.update(status="running", org_id=user.organization_id, started_at=now_utc(), users=payload.users, duration_s=payload.duration_s, include_workflows=payload.include_workflows, trace_id=None, error=None)
    threading.Thread(target=_finish, args=(_proc, user.organization_id, key_ids, log_path, workdir), daemon=True).start()
    return _public(user.organization_id)


@router.get("/loadtest/status")
def status(user: User = Depends(get_current_user)) -> dict:
    return _public(user.organization_id)


@router.post("/loadtest/stop")
def stop(user: User = Depends(require("loadtest.run"))) -> dict:
    with _lock:
        if _state.get("status") != "running" or _proc is None:
            raise HTTPException(status_code=409, detail="No load test is running")
        _state["status"] = "stopping"
        _proc.terminate()
    return _public(user.organization_id)


@router.post("/loadtest/prepare")
def prepare(db=Depends(get_db), user: User = Depends(require("loadtest.run"))) -> dict:
    """For running Locust yourself from the project folder: writes loadtest/keys.json with fresh keys for THIS organisation (older ones are revoked),
    so no e-mail/password is needed. Results then show on this page. Workflows are not run (no LLM calls)."""
    if not LOCUSTFILE.parent.is_dir():
        raise HTTPException(status_code=500, detail="loadtest folder is missing")
    for old in db.scalars(select(ApiKey).where(ApiKey.organization_id == user.organization_id, ApiKey.name.like("loadtest-cli-%"), ApiKey.revoked.is_(False))):
        old.revoked = True
    keys = []
    for i in range(MAX_KEYS):
        full, prefix, digest = generate_api_key()
        db.add(ApiKey(organization_id=user.organization_id, name=f"loadtest-cli-{i + 1}", prefix=prefix, key_hash=digest, role="member", expires_at=now_utc() + timedelta(days=7)))
        keys.append(full)
    audit(db, user, "loadtest.prepare", "loadtest", None, detail={"keys": len(keys)})
    db.commit()
    KEYS_FILE.write_text(json.dumps({"workflow_id": None, "keys": keys}))
    return {"ok": True, "file": str(KEYS_FILE), "keys": len(keys), "command": "locust -f loadtest/locustfile.py --host http://localhost:8000"}