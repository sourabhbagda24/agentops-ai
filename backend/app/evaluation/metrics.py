"""Evaluation metrics.

IMPORTANT: these are deterministic *lexical* proxies (token overlap / cosine / F1), not semantic judgements.
They are fast, reproducible and cost nothing, which makes them suitable for regression gating, but they can
miss paraphrases and cannot verify factual truth. Combine with the LLM judge and human review for decisions.
A metric returns None when its required inputs are missing - scores are never fabricated."""
import json
import re
from itertools import combinations

from ..util import clamp, cosine, f1, mean, sentences, tokenize

SUPPORT_THRESHOLD = 0.5


def _support(sentence: str, context_tokens: set[str]) -> float:
    toks = set(tokenize(sentence))
    return len(toks & context_tokens) / len(toks) if toks else 0.0


def _ctx_tokens(contexts: list[str]) -> set[str]:
    return {t for c in contexts for t in tokenize(c)}


def faithfulness(answer: str, contexts: list[str]) -> dict | None:
    """Share of answer sentences supported by the contexts (>= SUPPORT_THRESHOLD of their content words)."""
    sents = sentences(answer)
    if not contexts or not sents:
        return None
    ct = _ctx_tokens(contexts)
    flags = [(s, _support(s, ct)) for s in sents]
    unsupported = [s for s, sup in flags if sup < SUPPORT_THRESHOLD]
    return {"score": round(1 - len(unsupported) / len(sents), 4), "unsupported": unsupported}


def groundedness(answer: str, contexts: list[str]) -> float | None:
    sents = sentences(answer)
    if not contexts or not sents:
        return None
    ct = _ctx_tokens(contexts)
    return round(mean(_support(s, ct) for s in sents), 4)


def hallucination(answer: str, contexts: list[str]) -> dict | None:
    f = faithfulness(answer, contexts)
    return None if f is None else {"rate": round(1 - f["score"], 4), "unsupported_claims": f["unsupported"]}


def answer_relevancy(question: str, answer: str) -> float | None:
    return round(cosine(question, answer), 4) if question.strip() and answer.strip() else None


def context_precision(question: str, contexts: list[str], reference: str | None = None, threshold: float = 0.2) -> float | None:
    """Rank-aware average precision of relevant contexts (relevance judged against reference, else question)."""
    if not contexts:
        return None
    target = set(tokenize(reference or question))
    if not target:
        return None
    rel = [len(target & set(tokenize(c))) / len(target) >= threshold for c in contexts]
    if not any(rel):
        return 0.0
    hits, precisions = 0, []
    for i, r in enumerate(rel, 1):
        if r:
            hits += 1
            precisions.append(hits / i)
    return round(sum(precisions) / hits, 4)


def context_recall(reference: str | None, contexts: list[str]) -> float | None:
    if not reference or not contexts:
        return None
    sents = sentences(reference)
    if not sents:
        return None
    ct = _ctx_tokens(contexts)
    return round(sum(1 for s in sents if _support(s, ct) >= SUPPORT_THRESHOLD) / len(sents), 4)


def answer_correctness(answer: str, reference: str | None) -> float | None:
    if not reference or not answer.strip():
        return None
    return round((f1(answer, reference) + cosine(answer, reference)) / 2, 4)


def instruction_following(output: str, criteria: dict | None) -> dict | None:
    """Checks explicit, machine-checkable constraints. Supported keys: must_include, must_not_include, min_words,
    max_words, format (json|bullets|headings), starts_with, regex."""
    if not criteria:
        return None
    checks: dict[str, bool] = {}
    low, words = output.lower(), len(output.split())
    for term in criteria.get("must_include", []):
        checks[f"includes:{term}"] = term.lower() in low
    for term in criteria.get("must_not_include", []):
        checks[f"excludes:{term}"] = term.lower() not in low
    if "min_words" in criteria:
        checks["min_words"] = words >= criteria["min_words"]
    if "max_words" in criteria:
        checks["max_words"] = words <= criteria["max_words"]
    if "starts_with" in criteria:
        checks["starts_with"] = output.strip().lower().startswith(str(criteria["starts_with"]).lower())
    if "regex" in criteria:
        checks["regex"] = re.search(criteria["regex"], output) is not None
    fmt = criteria.get("format")
    if fmt == "json":
        try:
            json.loads(output)
            checks["format:json"] = True
        except ValueError:
            checks["format:json"] = False
    elif fmt == "bullets":
        checks["format:bullets"] = len(re.findall(r"(?m)^\s*[-*•]\s+\S", output)) >= 2
    elif fmt == "headings":
        checks["format:headings"] = bool(re.search(r"(?m)^#{1,6}\s+\S", output))
    if not checks:
        return None
    return {"score": round(sum(checks.values()) / len(checks), 4), "checks": checks}


def tool_calling_accuracy(expected: list[dict], actual: list[dict]) -> dict | None:
    """F1 over tool names; when expected args are given they must match (subset match)."""
    if not expected:
        return None

    def sig(call: dict) -> str:
        return call["name"]

    exp, act = list(expected), list(actual)
    matched = 0
    for e in exp:
        for a in act:
            if sig(a) == sig(e) and all(a.get("args", {}).get(k) == v for k, v in (e.get("args") or {}).items()):
                matched += 1
                act.remove(a)
                break
    precision = matched / len(actual) if actual else 0.0
    recall = matched / len(exp)
    f = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"score": round(f, 4), "precision": round(precision, 4), "recall": round(recall, 4)}


def task_completion(status: str, output: str) -> float:
    return 1.0 if status == "succeeded" and output.strip() else 0.0


def output_consistency(outputs: list[str]) -> float | None:
    if len(outputs) < 2:
        return None
    return round(mean(cosine(a, b) for a, b in combinations(outputs, 2)), 4)


def workflow_outcome(status: str, events: list[dict], reviewer_verdict: str | None, revisions: int) -> dict:
    failed = [e for e in events if e.get("event_type", "").endswith("failed")]
    score = 1.0 if status == "succeeded" and not failed else 0.0
    if reviewer_verdict == "REVISE":
        score = min(score, 0.5)
    return {"score": score, "failed_steps": [e.get("step_key") for e in failed], "reviewer_verdict": reviewer_verdict, "revisions": revisions}


def evaluate_case(*, question: str, answer: str, contexts: list[str], reference: str | None = None, criteria: dict | None = None,
                  expected_tools: list[dict] | None = None, actual_tools: list[dict] | None = None, status: str = "succeeded",
                  events: list[dict] | None = None, reviewer_verdict: str | None = None, revisions: int = 0, pass_threshold: float = 0.6, grounding_required: bool = False) -> dict:
    faith = faithfulness(answer, contexts)
    ungrounded = grounding_required and not contexts  # retrieval was expected but found nothing: that is a failure, not a skipped metric
    if ungrounded:
        faith = {"score": 0.0, "unsupported": ["no supporting evidence was retrieved"]}
    metrics = {
        "task_completion": task_completion(status, answer),
        "faithfulness": faith["score"] if faith else None,
        "groundedness": 0.0 if ungrounded else groundedness(answer, contexts),
        "hallucination_rate": (1 - faith["score"]) if faith else None,
        "answer_relevancy": answer_relevancy(question, answer),
        "context_precision": context_precision(question, contexts, reference),
        "context_recall": context_recall(reference, contexts),
        "answer_correctness": answer_correctness(answer, reference),
        "instruction_following": (instruction_following(answer, criteria) or {}).get("score"),
        "tool_calling_accuracy": (tool_calling_accuracy(expected_tools or [], actual_tools or []) or {}).get("score"),
        "workflow_outcome": workflow_outcome(status, events or [], reviewer_verdict, revisions)["score"],
    }
    # "Higher is better" metrics that contribute to overall; hallucination_rate is the complement of faithfulness.
    contributing = [k for k in ("task_completion", "faithfulness", "groundedness", "answer_relevancy", "answer_correctness", "instruction_following", "tool_calling_accuracy", "workflow_outcome", "context_recall") if metrics[k] is not None]
    overall = round(clamp(mean(metrics[k] for k in contributing) or 0.0), 4)
    return {"metrics": {k: (round(v, 4) if isinstance(v, float) else v) for k, v in metrics.items()}, "overall": overall, "contributing": contributing,
            "unsupported_claims": (faith or {}).get("unsupported", []), "passed": overall >= pass_threshold and metrics["task_completion"] == 1.0,
            "method": "lexical-proxy metrics (token overlap); see evaluation/metrics.py"}
