"""Run-to-run comparison and quality gates used to block promotion."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models_platform import EvalCaseResult, EvalRun, QualityGate


def compare(base_summary: dict, new_summary: dict, base_cases: list[EvalCaseResult], new_cases: list[EvalCaseResult], tolerance: float = 0.05) -> dict:
    deltas = {}
    for metric, new_val in (new_summary.get("metrics") or {}).items():
        base_val = (base_summary.get("metrics") or {}).get(metric)
        if new_val is not None and base_val is not None:
            deltas[metric] = round(new_val - base_val, 4)
    base_by = {c.test_case_id: c for c in base_cases}
    failing = []
    for c in new_cases:
        b = base_by.get(c.test_case_id)
        if b is None:
            continue
        nb, nn = b.scores.get("overall"), c.scores.get("overall")
        newly_failing = b.passed and not c.passed
        dropped = nb is not None and nn is not None and nn < nb - tolerance
        if newly_failing or dropped:
            failing.append({"test_case_id": c.test_case_id, "was_passing": b.passed, "now_passing": c.passed, "base_overall": nb, "new_overall": nn})
    overall_delta = (new_summary.get("overall") or 0) - (base_summary.get("overall") or 0)
    return {"overall_delta": round(overall_delta, 4), "metric_deltas": deltas, "regressed_cases": failing, "regressed": overall_delta < -tolerance or bool(failing)}


def evaluate_gate(db: Session, org_id: str, run: EvalRun, comparison: dict | None) -> dict:
    gates = [g for g in db.scalars(select(QualityGate).where(QualityGate.organization_id == org_id, QualityGate.enabled.is_(True)))
             if g.target_type in ("*", run.target_type) and g.target_id in (None, run.target_id)]
    if not gates:
        return {"passed": True, "gates": 0, "checks": [], "note": "no quality gate configured for this target"}
    checks = []
    s = run.summary
    for g in gates:
        checks.append({"gate": g.name, "check": "min_cases", "ok": s.get("cases", 0) >= g.min_cases, "actual": s.get("cases", 0), "required": g.min_cases})
        checks.append({"gate": g.name, "check": "min_overall", "ok": (s.get("overall") or 0) >= g.min_overall, "actual": s.get("overall"), "required": g.min_overall})
        for metric, floor in (g.metric_mins or {}).items():
            actual = (s.get("metrics") or {}).get(metric)
            checks.append({"gate": g.name, "check": f"metric:{metric}", "ok": actual is not None and actual >= floor, "actual": actual, "required": floor})
        if comparison is not None:
            checks.append({"gate": g.name, "check": "max_regression", "ok": comparison["overall_delta"] >= -g.max_regression, "actual": comparison["overall_delta"], "required": -g.max_regression})
            checks.append({"gate": g.name, "check": "no_regressed_cases", "ok": not comparison["regressed_cases"], "actual": len(comparison["regressed_cases"]), "required": 0})
    return {"passed": all(c["ok"] for c in checks), "gates": len(gates), "checks": checks}


def latest_baseline(db: Session, org_id: str, run: EvalRun) -> EvalRun | None:
    return db.scalar(select(EvalRun).where(EvalRun.organization_id == org_id, EvalRun.dataset_id == run.dataset_id, EvalRun.target_type == run.target_type, EvalRun.target_id == run.target_id,
                                           EvalRun.status == "completed", EvalRun.id != run.id, EvalRun.target_version != run.target_version).order_by(EvalRun.created_at.desc()))
