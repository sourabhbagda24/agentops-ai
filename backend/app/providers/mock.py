"""Deterministic provider for tests/dev. It reasons over the *actual prompt content* (context sections),
so downstream lexical evaluation produces honest, non-constant scores."""
import re

from ..util import sentences, tokenize
from .base import LLMRequest, LLMResponse

_HEADERS = "Task|Instructions|Context|Previous|Reviewer feedback|Question|Answer|Reference|Criteria"


def _section(prompt: str, name: str) -> str:
    match = re.search(rf"(?ms)^{name}:\s*(.*?)(?=^(?:{_HEADERS}):\s*$|\Z)", prompt)
    return match.group(1).strip() if match else ""


def _top_sentences(text: str, query: str, n: int) -> list[str]:
    q = set(tokenize(query))
    ranked = sorted(sentences(text), key=lambda s: -len(q & set(tokenize(s))))
    return ranked[:n]


class DeterministicMockProvider:
    name = "mock"

    def __init__(self, latency_ms: int = 1) -> None:
        self.latency_ms = latency_ms

    def health(self) -> bool:
        return True

    def generate(self, request: LLMRequest) -> LLMResponse:
        prompt, role = request.prompt, (request.role or "generic").lower()
        task = _section(prompt, "Task") or prompt[:200]
        context = _section(prompt, "Context")
        previous = _section(prompt, "Previous")
        feedback = _section(prompt, "Reviewer feedback")
        if request.json_mode:
            text = self._judge(prompt)
        elif role == "planner":
            text = f"Plan for '{task[:120]}': 1) identify the key questions, 2) collect evidence from available sources, 3) analyse findings, 4) draft the report, 5) review for unsupported claims."
        elif role == "researcher":
            picks = _top_sentences(context or previous, task, 3)
            if picks:
                text = "Research findings (from provided sources): " + " ".join(picks)
            else:
                text = f"No supporting sources were provided for '{task[:100]}'. Evidence is missing and should be collected before conclusions are drawn."
        elif role in {"analyst", "data_analyst"}:
            terms = [t for t in tokenize(previous or context) if len(t) > 3]
            top = ", ".join(sorted(set(terms), key=lambda t: (-terms.count(t), t))[:5]) or "none"
            text = f"Analysis: the key themes in the evidence are {top}. " + " ".join(_top_sentences(previous or context, task, 2))
        elif role == "writer":
            body = " ".join(_top_sentences(previous or context, task, 4)) or "No evidence available."
            extra = f" Revised to address: {feedback[:160]}" if feedback else ""
            text = f"Report on {task[:100]}. {body}{extra}"
        elif role == "reviewer":
            draft = previous or context
            q = set(tokenize(task))
            overlap = len(q & set(tokenize(draft))) / max(1, len(q))
            if len(tokenize(draft)) < 8 or overlap < 0.15:
                text = "REVISE: the draft does not address the task with enough supporting detail; include the task keywords and cited evidence."
            else:
                text = "APPROVED: the draft addresses the task and stays within the provided evidence."
        else:
            text = f"Completed task using supplied context: {' '.join(_top_sentences(context or previous, task, 2)) or task[:160]}"
        in_tokens = max(1, len(prompt.split()) + len(request.system.split()))
        return LLMResponse(text=text, input_tokens=in_tokens, output_tokens=max(1, len(text.split())),
                           model=request.model or "mock-medium", provider=self.name, latency_ms=self.latency_ms)

    @staticmethod
    def _judge(prompt: str) -> str:
        """Deterministic stand-in for a judge model: scores by lexical overlap between question and answer."""
        question, answer = _section(prompt, "Question"), _section(prompt, "Answer")
        overlap = len(set(tokenize(question)) & set(tokenize(answer))) / max(1, len(set(tokenize(question))))
        score = max(1, min(5, round(1 + 4 * overlap)))
        criteria = re.findall(r"^- (\w[\w ]*?):", prompt, flags=re.M)
        scores = {c.strip(): score for c in criteria} or {"overall": score}
        return ('{"scores": ' + str(scores).replace("'", '"') + ', "explanation": "mock judge: lexical overlap between question and answer", "confidence": 0.3}')
