"""LLM-as-judge on live runs.

Off by default (JUDGE_ON_RUNS=true turns it on; JUDGE_SAMPLE_RATE samples a share of runs). The judge's opinion is *added* to the
deterministic lexical score, never trusted blindly:
  - a mock judge model is recorded for visibility but never moves the score,
  - a real judge whose answer parses is blended 50/50 with the lexical score (evaluator_type 'lexical+judge'),
  - any failure (provider down, budget, garbage output) is recorded and the run keeps its lexical score. A judge can never fail a run.
"""
import hashlib

from ..config import get_settings
from ..providers.base import LLMResponse
from ..orchestration.gateway import CallContext, call_llm
from ..reliability.retry import RetryPolicy
from . import judge as judge_mod

SYSTEM = "You are a strict, impartial evaluator of AI answers. Reply with JSON only."


def enabled_for(execution_id: str, mode: str) -> bool:
    s = get_settings()
    if not s.judge_on_runs or mode != "live":
        return False
    rate = max(0.0, min(1.0, float(s.judge_sample_rate)))
    if rate >= 1.0:
        return True
    if rate <= 0.0:
        return False
    bucket = int(hashlib.sha256(execution_id.encode()).hexdigest()[:8], 16) / 0xFFFFFFFF  # stable: the same run always gets the same answer
    return bucket < rate


def _is_mock(resp: LLMResponse | None) -> bool:
    return resp is None or "mock" in f"{resp.provider}/{resp.model}".lower() or resp.provider in ("replay", "recorded")


def run(call_ctx: CallContext, question: str, answer: str, contexts: list[str], evaluation: dict) -> tuple[dict, str, float | None]:
    """Judge one finished run. Returns (evaluation, evaluator_type, confidence); `evaluation` is the lexical result, updated in place."""
    seen: dict = {}

    def llm(req):
        out = call_llm(call_ctx, role="judge", instructions="Judge the answer against the rubric.", prompt=req.prompt, system=SYSTEM,
                       model_override=get_settings().judge_model or None, json_mode=True, max_tokens=600)
        seen["resp"] = out.response
        return out.response

    try:
        result = judge_mod.judge(llm, question, answer, contexts=contexts or None)
    except Exception as exc:  # noqa: BLE001 - provider down, budget block, no model...: the run itself is unaffected
        evaluation["judge"] = {"error": f"{type(exc).__name__}: {exc}"[:300], "note": "judge failed; the run keeps its lexical score"}
        return evaluation, "lexical-metrics", None
    resp = seen.get("resp")
    verdict = {**result.as_dict(), "is_mock": _is_mock(resp), "model": getattr(resp, "model", None), "provider": getattr(resp, "provider", None)}
    evaluation["judge"] = verdict
    if verdict["is_mock"]:
        verdict["note"] = "mock judge model: recorded for visibility, not used in the score"
        return evaluation, "lexical-metrics", None
    if not result.parse_ok:
        verdict["note"] = "judge output could not be parsed: not used in the score"
        return evaluation, "lexical-metrics", None
    lexical = evaluation["overall"]
    evaluation["metrics"]["judge_score"] = result.normalized
    evaluation["lexical_overall"] = lexical
    evaluation["overall"] = round((lexical + result.normalized) / 2, 4)
    verdict["note"] = "blended 50/50 with the lexical score"
    return evaluation, "lexical+judge", result.confidence