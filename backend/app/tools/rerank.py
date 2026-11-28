"""Optional second-stage reranker for document_search (RERANKER=heuristic turns it on; the default is none).

First stage (BM25 + embeddings, RRF) is cheap and recall-oriented. This stage re-orders the best candidates with signals a bag-of-words
score ignores: how many DISTINCT question terms the chunk covers, whether question words appear next to each other (phrase match),
whether numbers/units from the question appear, and how tightly the matched terms sit together. The final order blends this with
the first-stage rank, so a chunk that was clearly best before is not thrown away by one noisy feature.

Measured so far (scripts/rerank_eval.py, 12 questions over 10 short passages): top-1 correct 11/12 with and without it, i.e. no gain there,
which is why it is off by default. Measure on YOUR documents before enabling it.

Honest scope: this is a transparent, deterministic heuristic with no model and no extra dependency. It is NOT a cross-encoder and will
not understand meaning the way one does. `rerank()` is the single place to swap in a cross-encoder later (same inputs and outputs).
"""
import re

from ..util import tokenize

_NUM = re.compile(r"\d+(?:[.,]\d+)?")
W_COVERAGE, W_PHRASE, W_NUMBER, W_PROXIMITY = 0.45, 0.25, 0.15, 0.15
FIRST_STAGE_WEIGHT = 0.35  # share of the final score that comes from the first-stage rank


def _proximity(q_terms: list[str], tokens: list[str]) -> float:
    """1.0 when all matched question terms sit in a tight window, falling toward 0 as they spread out."""
    wanted = set(q_terms)
    positions = [(i, t) for i, t in enumerate(tokens) if t in wanted]
    found = {t for _, t in positions}
    if len(found) <= 1:
        return 1.0 if found else 0.0
    best, left, seen = len(tokens), 0, {}
    for right, (pos, term) in enumerate(positions):
        seen[term] = seen.get(term, 0) + 1
        while len(seen) == len(found):
            best = min(best, pos - positions[left][0] + 1)
            lt = positions[left][1]
            seen[lt] -= 1
            if seen[lt] == 0:
                del seen[lt]
            left += 1
    return min(1.0, len(found) / max(best, 1))


def feature_score(query: str, text: str) -> float:
    q_terms = list(dict.fromkeys(tokenize(query)))
    if not q_terms:
        return 0.0
    tokens = tokenize(text)
    token_set = set(tokens)
    coverage = sum(t in token_set for t in q_terms) / len(q_terms)
    q_all = tokenize(query, drop_stopwords=False)
    t_all = tokenize(text, drop_stopwords=False)
    q_bi = {(a, b) for a, b in zip(q_all, q_all[1:])}
    t_bi = {(a, b) for a, b in zip(t_all, t_all[1:])}
    phrase = len(q_bi & t_bi) / len(q_bi) if q_bi else 0.0
    q_nums = {n.replace(",", "") for n in _NUM.findall(query)}
    numbers = (sum(n in {m.replace(",", "") for m in _NUM.findall(text)} for n in q_nums) / len(q_nums)) if q_nums else coverage  # no number asked: neutral
    return W_COVERAGE * coverage + W_PHRASE * phrase + W_NUMBER * numbers + W_PROXIMITY * _proximity(q_terms, tokens)


def rerank(query: str, texts: list[str]) -> list[float]:
    """Final score for each candidate, given in first-stage order (best first). Higher is better; use the scores to sort."""
    n = len(texts)
    return [FIRST_STAGE_WEIGHT * (1.0 - i / max(n, 1)) + (1.0 - FIRST_STAGE_WEIGHT) * feature_score(query, t) for i, t in enumerate(texts)]