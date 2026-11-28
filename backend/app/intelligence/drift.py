"""Statistical drift monitoring. Windows are compared with PSI, a two-sample KS test and Welch's z; findings are typed."""
import math
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import WorkflowExecution, now_utc, utc
from ..models_platform import Alert, DriftReport, LLMCall
from ..util import cosine, estimate_tokens, mean, stdev

MIN_SAMPLES = 8


def psi(base: list[float], cur: list[float], bins: int = 5) -> float:
    if len(base) < 2 or len(cur) < 2:
        return 0.0
    srt = sorted(base)
    edges = sorted({srt[int(len(srt) * i / bins)] for i in range(1, bins)})
    def dist(vals):
        counts = [0] * (len(edges) + 1)
        for v in vals:
            counts[sum(v > e for e in edges)] += 1
        return [max(c / len(vals), 1e-4) for c in counts]
    pb, pc = dist(base), dist(cur)
    return round(sum((c - b) * math.log(c / b) for b, c in zip(pb, pc)), 4)


def ks(base: list[float], cur: list[float]) -> tuple[float, float]:
    if not base or not cur:
        return 0.0, 1.0
    allv = sorted(set(base) | set(cur))
    sb, sc = sorted(base), sorted(cur)
    import bisect

    d = max(abs(bisect.bisect_right(sb, v) / len(sb) - bisect.bisect_right(sc, v) / len(sc)) for v in allv)
    en = math.sqrt(len(base) * len(cur) / (len(base) + len(cur)))
    lam = (en + 0.12 + 0.11 / en) * d
    p = 2 * sum((-1) ** (k - 1) * math.exp(-2 * (k * lam) ** 2) for k in range(1, 101))
    return round(d, 4), round(max(0.0, min(1.0, p)), 6)


def welch_z(base: list[float], cur: list[float]) -> float:
    if len(base) < 2 or len(cur) < 2:
        return 0.0
    se = math.sqrt(stdev(base) ** 2 / len(base) + stdev(cur) ** 2 / len(cur))
    return round((mean(cur) - mean(base)) / se, 3) if se else 0.0


def _rows(db: Session, org_id: str, start, end):
    return [e for e in db.scalars(select(WorkflowExecution).where(WorkflowExecution.organization_id == org_id, WorkflowExecution.created_at >= start, WorkflowExecution.created_at < end))
            if not e.synthetic and e.mode == "live"]


def analyze(db: Session, org_id: str, window_days: int = 7, save: bool = True, now=None) -> dict:
    now = now or now_utc()
    cur_start, base_start = now - timedelta(days=window_days), now - timedelta(days=2 * window_days)
    base, cur = _rows(db, org_id, base_start, cur_start), _rows(db, org_id, cur_start, now + timedelta(seconds=1))
    out = {"baseline_window": {"start": base_start.isoformat(), "end": cur_start.isoformat(), "executions": len(base)}, "current_window": {"start": cur_start.isoformat(), "end": now.isoformat(), "executions": len(cur)},
           "findings": [], "severity": "none"}
    if len(base) < MIN_SAMPLES or len(cur) < MIN_SAMPLES:
        out["status"] = "insufficient_data"
        out["note"] = f"need at least {MIN_SAMPLES} live executions in each window"
        return out
    out["status"] = "analyzed"
    def evals(rows):
        return [e.evaluation.overall_score for e in rows if e.evaluation]
    series = {
        "input_length": ([estimate_tokens(e.input_text) for e in base], [estimate_tokens(e.input_text) for e in cur]),
        "output_length": ([estimate_tokens(e.output_text) for e in base if e.output_text], [estimate_tokens(e.output_text) for e in cur if e.output_text]),
        "tokens_per_execution": ([e.total_tokens for e in base], [e.total_tokens for e in cur]),
        "latency_s": ([(utc(e.finished_at) - utc(e.started_at)).total_seconds() for e in base if e.finished_at and e.started_at], [(utc(e.finished_at) - utc(e.started_at)).total_seconds() for e in cur if e.finished_at and e.started_at]),
        "evaluation_score": (evals(base), evals(cur)),
    }
    stats = {}
    for name, (b, c) in series.items():
        if len(b) >= 3 and len(c) >= 3:
            d, p = ks(b, c)
            stats[name] = {"psi": psi(b, c), "ks": d, "ks_p": p, "z": welch_z(b, c), "baseline_mean": round(mean(b), 4), "current_mean": round(mean(c), 4)}
    out["statistics"] = stats
    fail_b, fail_c = sum(e.status == "failed" for e in base) / len(base), sum(e.status == "failed" for e in cur) / len(cur)
    out["error_rate"] = {"baseline": round(fail_b, 4), "current": round(fail_c, 4)}
    f = out["findings"]
    data_drift = stats.get("input_length", {}).get("psi", 0) > 0.2 or stats.get("input_length", {}).get("ks_p", 1) < 0.01
    if data_drift:
        f.append({"type": "data_drift", "severity": "medium", "detail": "input length distribution changed", "evidence": stats["input_length"]})
    q = stats.get("evaluation_score")
    if q and q["z"] < -2 and q["current_mean"] < q["baseline_mean"] - 0.05:
        f.append({"type": "concept_drift_suspected" if data_drift else "quality_regression", "severity": "high",
                  "detail": "evaluation scores dropped significantly" + (" alongside input changes (inputs may have moved outside what the workflow handles)" if data_drift else " with stable inputs"), "evidence": q})
    # model behaviour: same prompt, different response across windows
    pairs = {}
    for c in db.scalars(select(LLMCall).where(LLMCall.organization_id == org_id, LLMCall.created_at >= base_start, LLMCall.purpose == "step", LLMCall.status == "ok", LLMCall.cached.is_(False))):
        if c.prompt_hash and c.response_text:
            pairs.setdefault(c.prompt_hash, {"b": [], "c": []})["c" if utc(c.created_at) >= cur_start else "b"].append(c.response_text)
    sims = [cosine(x["b"][0], x["c"][0]) for x in pairs.values() if x["b"] and x["c"]]
    if len(sims) >= 3:
        out["response_consistency"] = {"identical_prompts": len(sims), "mean_similarity": round(mean(sims), 4)}
        if mean(sims) < 0.8:
            f.append({"type": "model_behavior_change", "severity": "high", "detail": "identical prompts now produce different responses", "evidence": out["response_consistency"]})
    for name, label in (("latency_s", "latency_change"), ("tokens_per_execution", "token_consumption_change")):
        s = stats.get(name)
        if s and abs(s["z"]) > 3 and s["baseline_mean"] and abs(s["current_mean"] - s["baseline_mean"]) / s["baseline_mean"] > 0.25:
            f.append({"type": label, "severity": "medium", "detail": f"{name} mean moved {s['baseline_mean']} -> {s['current_mean']}", "evidence": s})
    if fail_c - fail_b > 0.1:
        f.append({"type": "error_rate_change", "severity": "high", "detail": f"failure rate {fail_b:.0%} -> {fail_c:.0%}", "evidence": out["error_rate"]})
    order = {"none": 0, "medium": 1, "high": 2}
    out["severity"] = max((x["severity"] for x in f), key=lambda s: order[s], default="none")
    if save:
        db.add(DriftReport(organization_id=org_id, baseline_window=out["baseline_window"], current_window=out["current_window"], findings=f, severity=out["severity"]))
        if f:
            key = f"drift:{now.date()}:{','.join(sorted(x['type'] for x in f))}"
            if not db.scalar(select(Alert.id).where(Alert.organization_id == org_id, Alert.dedupe_key == key)):
                db.add(Alert(organization_id=org_id, kind="drift", severity=out["severity"], title="Drift detected: " + ", ".join(sorted({x["type"] for x in f})), dedupe_key=key, detail={"findings": f}))
        db.commit()
    return out
