"""LLM-as-a-judge with configurable rubric, structured output, explanations and explicit confidence/limitations.
Judge scores are model opinions and must not be treated as ground truth."""
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from ..providers.base import LLMRequest, LLMResponse
from ..util import mean, stdev

DEFAULT_RUBRIC = {
    "scale": [1, 5],
    "criteria": [
        {"name": "relevance", "description": "answers the question that was asked", "weight": 1.0},
        {"name": "faithfulness", "description": "claims are supported by the provided context", "weight": 1.5},
        {"name": "completeness", "description": "covers the important aspects of the task", "weight": 1.0},
        {"name": "clarity", "description": "clear, well structured and concise", "weight": 0.5},
    ],
}
CONTEXT_CONSISTENCY = {"name": "context_consistency", "description": "does not contradict the context, and says 'not disclosed' instead of inventing what the context does not state", "weight": 1.0, "optional": True}
LIMITATIONS = [
    "Judge scores are opinions of a language model, not ground truth.",
    "Judges can favour longer or more fluent answers and may share biases with the model being judged.",
    "Use human review and ground-truth datasets for decisions with real consequences.",
]


@dataclass
class JudgeResult:
    scores: dict[str, float]
    normalized: float
    explanation: str
    confidence: float
    parse_ok: bool
    samples: int = 1
    limitations: list[str] = field(default_factory=lambda: list(LIMITATIONS))
    raw: str = ""

    def as_dict(self) -> dict:
        return {"scores": self.scores, "normalized": self.normalized, "explanation": self.explanation, "confidence": self.confidence,
                "parse_ok": self.parse_ok, "samples": self.samples, "limitations": self.limitations}


def build_prompt(question: str, answer: str, contexts: list[str], reference: str | None, rubric: dict) -> str:
    lo, hi = rubric.get("scale", [1, 5])
    crit = "\n".join(f"- {c['name']}: {c['description']}" for c in rubric["criteria"])
    parts = [f"You are a strict evaluator. Score the answer on each criterion from {lo} to {hi}.", f"Question:\n{question}", f"Answer:\n{answer}"]
    if contexts:
        parts.append("Context:\n" + "\n---\n".join(contexts[:5]))
    if reference:
        parts.append(f"Reference:\n{reference}")
    parts.append("Criteria:\n" + crit)
    parts.append('Respond with JSON only: {"scores": {"<criterion>": <number>}, "explanation": "<short>", "confidence": <0..1>}')
    return "\n\n".join(parts)


def parse(text: str, rubric: dict) -> JudgeResult:
    lo, hi = rubric.get("scale", [1, 5])
    names = [c["name"] for c in rubric["criteria"]]
    required = [c["name"] for c in rubric["criteria"] if not c.get("optional")] or names
    weights = {c["name"]: c.get("weight", 1.0) for c in rubric["criteria"]}
    candidate = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    match = re.search(r"\{.*\}", candidate, flags=re.S)
    try:
        data = json.loads(match.group(0) if match else candidate)
        raw_scores = data["scores"]
        scores = {n: float(raw_scores[n]) for n in names if n in raw_scores}
        if not scores:
            raise KeyError("no rubric criteria scored")
        scores = {n: max(lo, min(hi, v)) for n, v in scores.items()}
    except (ValueError, KeyError, TypeError):
        return JudgeResult({}, 0.0, "judge output could not be parsed", 0.0, False, raw=text[:500])
    total_w = sum(weights[n] for n in scores)
    normalized = sum(weights[n] * (v - lo) / (hi - lo) for n, v in scores.items()) / total_w
    conf = data.get("confidence")
    confidence = max(0.0, min(1.0, float(conf))) if isinstance(conf, (int, float)) else 0.5
    if any(n not in scores for n in required):
        confidence *= sum(1 for n in required if n in scores) / len(required)
    return JudgeResult(scores, round(normalized, 4), str(data.get("explanation", ""))[:1000], round(confidence, 3), True, raw=text[:500])


def judge(llm: Callable[[LLMRequest], LLMResponse], question: str, answer: str, contexts: list[str] | None = None, reference: str | None = None,
          rubric: dict | None = None, samples: int = 1, model: str = "") -> JudgeResult:
    rubric = rubric or DEFAULT_RUBRIC
    if contexts and not any(c["name"] == "context_consistency" for c in rubric["criteria"]):  # only ask the 'not disclosed' question when there is context to check against
        rubric = {**rubric, "criteria": [*rubric["criteria"], CONTEXT_CONSISTENCY]}
    prompt = build_prompt(question, answer, contexts or [], reference, rubric)
    results = [parse(llm(LLMRequest(prompt=prompt, role="judge", model=model, json_mode=True, temperature=0.0 if samples == 1 else 0.7)).text, rubric) for _ in range(max(1, samples))]
    ok = [r for r in results if r.parse_ok]
    if not ok:
        return results[0]
    best = ok[0]
    if len(ok) > 1:
        norms = [r.normalized for r in ok]
        best = JudgeResult({k: round(mean(r.scores.get(k, 0) for r in ok), 3) for k in ok[0].scores}, round(mean(norms), 4), ok[0].explanation,
                           round(max(0.0, min(1.0, mean(r.confidence for r in ok)) * (1 - min(1.0, 2 * stdev(norms)))), 3), True, len(ok))
    return best