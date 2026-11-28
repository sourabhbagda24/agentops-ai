"""LLM judge on live runs: off by default, mock judges never move the score, real judges blend in, failures never fail the run."""
import json
from types import SimpleNamespace

import pytest
from app.config import get_settings
from app.evaluation import judge, live_judge
from app.providers.base import LLMResponse


@pytest.fixture
def judge_on(monkeypatch):
    monkeypatch.setattr(get_settings(), "judge_on_runs", True)


def fake_llm(monkeypatch, text, provider="groq", prompts=None):
    def call(ctx, **kw):
        if prompts is not None:
            prompts.append((ctx.purpose, kw["prompt"]))
        return SimpleNamespace(response=LLMResponse(text=text, input_tokens=10, output_tokens=5, model="judge-model", provider=provider, latency_ms=1))
    monkeypatch.setattr(live_judge, "call_llm", call)


def evaluation_of(org, run):
    assert run["status"] == "succeeded", run
    return org.get(f"/api/v1/executions/{run['id']}").json()["evaluation"]


def test_judge_is_off_by_default(org):
    ev = evaluation_of(org, org.run())
    assert ev["evaluator_type"] == "lexical-metrics" and "judge" not in ev["details_json"]


def test_mock_judge_is_recorded_but_never_changes_the_score(org, monkeypatch):
    baseline = evaluation_of(org, org.run())["overall_score"]
    monkeypatch.setattr(get_settings(), "judge_on_runs", True)
    ev = evaluation_of(org, org.run())
    verdict = ev["details_json"]["judge"]
    assert verdict["is_mock"] is True and "not used in the score" in verdict["note"]
    assert ev["evaluator_type"] == "lexical-metrics" and "judge_score" not in ev["details_json"]["metrics"]
    assert ev["overall_score"] == pytest.approx(baseline)


def test_real_judge_is_blended_with_the_lexical_score(org, judge_on, monkeypatch):
    prompts: list = []
    r = org.client.post("/api/v1/documents", headers=org.h, files={"file": ("p.txt", b"Northwind Analytics costs 29 USD per user per month. Contoso Insights Enterprise costs 129 USD per user per month.", "text/plain")})
    assert r.status_code == 201, r.text
    fake_llm(monkeypatch, json.dumps({"scores": {"relevance": 5, "faithfulness": 5, "context_consistency": 5, "completeness": 5, "clarity": 5}, "explanation": "good", "confidence": 0.9}), prompts=prompts)
    ev = evaluation_of(org, org.run())
    d = ev["details_json"]
    lexical = d["overall"] * 2 - d["metrics"]["judge_score"]  # overall = (lexical + judge) / 2
    assert ev["evaluator_type"] == "lexical+judge" and d["metrics"]["judge_score"] == 1.0 and ev["confidence"] == pytest.approx(0.9)
    assert ev["overall_score"] == pytest.approx((lexical + 1.0) / 2) and d["judge"]["is_mock"] is False and d["judge"]["model"] == "judge-model"
    assert prompts and all(p[0] == "judge" for p in prompts)
    assert "context_consistency" in prompts[0][1]  # the live run had retrieved evidence, so the 'not disclosed' check is asked


def test_judge_failure_or_garbage_never_fails_or_changes_the_run(org, judge_on, monkeypatch):
    def boom(ctx, **kw):
        raise RuntimeError("provider down")
    monkeypatch.setattr(live_judge, "call_llm", boom)
    ev = evaluation_of(org, org.run())
    assert "RuntimeError" in ev["details_json"]["judge"]["error"] and ev["evaluator_type"] == "lexical-metrics"
    fake_llm(monkeypatch, "I think the answer is fine!")
    ev = evaluation_of(org, org.run())
    assert ev["details_json"]["judge"]["parse_ok"] is False and ev["evaluator_type"] == "lexical-metrics" and "judge_score" not in ev["details_json"]["metrics"]


def test_sampling_and_mode_gate(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "judge_on_runs", True)
    assert live_judge.enabled_for("abc", "live") and not live_judge.enabled_for("abc", "evaluation")
    monkeypatch.setattr(s, "judge_sample_rate", 0.0)
    assert not live_judge.enabled_for("abc", "live")
    monkeypatch.setattr(s, "judge_sample_rate", 0.5)
    picks = {live_judge.enabled_for(f"exec-{i}", "live") for i in range(60)}
    assert picks == {True, False} and live_judge.enabled_for("exec-7", "live") == live_judge.enabled_for("exec-7", "live")  # stable per run
    monkeypatch.setattr(s, "judge_on_runs", False)
    assert not live_judge.enabled_for("abc", "live")


def test_context_consistency_is_only_asked_when_there_is_context():
    seen = []
    def llm(req):
        seen.append(req.prompt)
        return LLMResponse(text='{"scores": {"relevance": 4}, "explanation": "", "confidence": 0.5}', input_tokens=1, output_tokens=1, model="m", provider="x", latency_ms=1)
    judge.judge(llm, "q", "a", contexts=None)
    judge.judge(llm, "q", "a", contexts=["Enterprise costs 129 USD"])
    assert "context_consistency" not in seen[0] and "context_consistency" in seen[1]