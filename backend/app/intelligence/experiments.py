"""A/B experiments: run the same dataset through several variants and compare quality, cost, latency and reliability."""
import random

from sqlalchemy import select

from ..database import db_lock, session_scope
from ..evaluation import runner
from ..models import now_utc
from ..models_platform import EvalCaseResult, EvalDataset, EvalRun, Experiment
from ..util import mean


def _bootstrap_ci(diffs: list[float], n: int = 1000, seed: int = 13) -> tuple[float, float] | None:
    if len(diffs) < 3:
        return None
    rng = random.Random(seed)
    means = sorted(mean(rng.choices(diffs, k=len(diffs))) for _ in range(n))
    return round(means[int(0.025 * n)], 4), round(means[int(0.975 * n)], 4)


def run_experiment(exp_id: str, org_id: str, user_id: str | None) -> None:
    with db_lock, session_scope(org_id) as db:
        exp = db.get(Experiment, exp_id)
        exp.status, exp.started_at = "running", now_utc()
        ds = db.get(EvalDataset, exp.dataset_id)
        version, kind, variants = exp.dataset_version or ds.current_version, exp.kind, list(exp.variants)
    run_ids: dict[str, str] = {}
    for v in variants:
        cfg = {"pass_threshold": v.get("pass_threshold", 0.6)}
        if kind == "model":
            cfg["model"] = v["model"]
            state = {"model_override": v["model"]}
        elif kind == "prompt":
            state = {"system_override": v["system_prompt"]}
        else:
            state = {}
        cfg["state"] = state
        ttype, tid, tver = ("workflow", v.get("workflow_id"), None)
        if kind == "agent_config":
            ttype, tid, tver = "agent", v["agent_id"], v["version"]
        if kind in ("model", "prompt"):
            ttype, tid = "workflow", v["workflow_id"]
        with db_lock, session_scope(org_id) as db:
            run = EvalRun(organization_id=org_id, dataset_id=exp.dataset_id, dataset_version=version, target_type=ttype, target_id=tid, target_version=tver, evaluator=v.get("evaluator", "lexical"),
                          config=cfg, status="pending", created_by=user_id)
            db.add(run)
            db.flush()
            run_ids[v["name"]] = run.id
        runner.execute_run(run_ids[v["name"]], org_id, user_id)
    results = {}
    with session_scope(org_id) as db:
        by_variant_cases = {}
        for name, rid in run_ids.items():
            run = db.get(EvalRun, rid)
            cases = list(db.scalars(select(EvalCaseResult).where(EvalCaseResult.run_id == rid).order_by(EvalCaseResult.test_case_id)))
            by_variant_cases[name] = {c.test_case_id: c.scores.get("overall") for c in cases}
            s = run.summary
            results[name] = {"run_id": rid, "quality": s.get("overall"), "pass_rate": s.get("pass_rate"), "cost_usd": s.get("cost_usd"), "tokens": s.get("tokens"),
                             "latency_p50_ms": s["latency_ms"].get("p50"), "latency_p95_ms": s["latency_ms"].get("p95"), "error_rate": round(s["errors"] / s["cases"], 4) if s.get("cases") else None,
                             "success_rate": s.get("completion_rate"), "cases": s.get("cases")}
    names = list(results)
    control = names[0]
    for name in names[1:]:
        diffs = [by_variant_cases[name][k] - by_variant_cases[control][k] for k in by_variant_cases[control] if by_variant_cases[name].get(k) is not None and by_variant_cases[control][k] is not None]
        results[name]["vs_control"] = {"mean_quality_diff": round(mean(diffs), 4) if diffs else None, "ci95": _bootstrap_ci(diffs), "n": len(diffs)}
    ranked = sorted(names, key=lambda n: (-(results[n]["quality"] or 0), results[n]["cost_usd"] or 0))
    winner = ranked[0]
    conclusive = len(names) > 1 and all((results[n].get("vs_control") or {}).get("ci95") is not None for n in names[1:])
    with db_lock, session_scope(org_id) as db:
        exp = db.get(Experiment, exp_id)
        exp.results = {"variants": results, "control": control, "note": "winner = highest mean quality (ties: cheaper). ci95 is a paired bootstrap interval on per-case quality difference vs control; if it spans 0 the difference is not conclusive.",
                       "statistically_conclusive": conclusive and any(((results[n]["vs_control"]["ci95"][0] > 0) or (results[n]["vs_control"]["ci95"][1] < 0)) for n in names[1:])}
        exp.winner, exp.status, exp.finished_at = winner, "completed", now_utc()
