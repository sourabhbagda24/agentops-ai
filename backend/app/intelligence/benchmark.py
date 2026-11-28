"""Benchmark lab: controlled workloads with *measured* results (never claimed capacities)."""
import time
from concurrent.futures import ThreadPoolExecutor

from ..config import get_settings
from ..database import db_lock, session_scope
from ..evaluation import datasets
from ..models import Workflow, WorkflowExecution, now_utc
from ..models_platform import BenchmarkRun
from ..orchestration import service
from ..orchestration.engine import run_execution
from ..util import latency_summary
from .simulation import gen_tasks

MAX_TASKS = 2000
DISCLAIMER = "Measured on this deployment, with the listed provider/configuration and a synthetic workload. This is not a production capacity claim."


def _inputs(org_id: str, cfg: dict, n: int) -> list[str]:
    if cfg.get("dataset_id"):
        with session_scope(org_id) as db:
            _, ver = datasets.get_version(db, org_id, cfg["dataset_id"])
            texts = [c.input_text for c in datasets.cases_of(db, ver.id)]
        if texts:
            return [texts[i % len(texts)] for i in range(n)]
    return gen_tasks(n, int(cfg.get("seed", 11)))


def _task(org_id: str, user_id: str | None, wf_id: str, text: str, extras: dict) -> dict:
    t0 = time.perf_counter()
    try:
        with db_lock, session_scope(org_id) as db:
            ex = service.create_execution(db, org_id=org_id, user_id=user_id, workflow=db.get(Workflow, wf_id), input_text=text, mode="benchmark", synthetic=True, state_extras=extras)
            eid = ex.id
        run_execution(eid)
        with session_scope(org_id) as db:
            e = db.get(WorkflowExecution, eid)
            return {"ok": e.status == "succeeded", "status": e.status, "latency_ms": (time.perf_counter() - t0) * 1000, "tokens": e.total_tokens, "cost": e.actual_cost, "score": e.evaluation.overall_score if e.evaluation else None}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": "error", "error": type(exc).__name__, "latency_ms": (time.perf_counter() - t0) * 1000, "tokens": 0, "cost": 0.0, "score": None}


def run_benchmark(run_id: str, org_id: str, user_id: str | None) -> None:
    with db_lock, session_scope(org_id) as db:
        run = db.get(BenchmarkRun, run_id)
        run.status, run.started_at = "running", now_utc()
        cfg = dict(run.config)
    n = max(1, min(int(cfg.get("total_tasks", 20)), MAX_TASKS))
    conc = max(1, min(int(cfg.get("concurrency", 4)), 64))
    variants = cfg.get("variants") or [{"name": "default"}]
    inputs = _inputs(org_id, cfg, n)
    report = {}
    for v in variants:
        extras = {k: v[k] for k in ("model_override", "system_override") if v.get(k)}
        if v.get("model"):
            extras["model_override"] = v["model"]
        if v.get("system_prompt") is not None:
            extras["system_override"] = v["system_prompt"]
        t0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=conc) as pool:
            rows = list(pool.map(lambda text: _task(org_id, user_id, cfg["workflow_id"], text, extras), inputs))
        wall = time.perf_counter() - t0
        ok = [r for r in rows if r["ok"]]
        scores = [r["score"] for r in rows if r["score"] is not None]
        report[v.get("name", "default")] = {
            "tasks": n, "concurrency": conc, "wall_time_s": round(wall, 3), "throughput_per_s": round(n / wall, 3) if wall else None,
            "success_rate": round(len(ok) / n, 4), "error_rate": round(1 - len(ok) / n, 4), "latency_ms": latency_summary([r["latency_ms"] for r in rows]),
            "quality_mean": round(sum(scores) / len(scores), 4) if scores else None, "tokens": sum(r["tokens"] for r in rows), "cost_usd": round(sum(r["cost"] for r in rows), 8),
            "cost_per_successful_task": round(sum(r["cost"] for r in rows) / len(ok), 8) if ok else None, "statuses": {s: sum(1 for r in rows if r["status"] == s) for s in {r["status"] for r in rows}}}
    with db_lock, session_scope(org_id) as db:
        run = db.get(BenchmarkRun, run_id)
        run.results = {"kind": "measured", "disclaimer": DISCLAIMER, "environment": {"execution_mode": get_settings().execution_mode, "database": get_settings().sqlalchemy_database_url.split(":")[0]}, "variants": report}
        run.status, run.finished_at = "completed", now_utc()
