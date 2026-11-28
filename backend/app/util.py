"""Small dependency-free helpers shared across modules (text metrics, statistics)."""
import math
import re
from collections import Counter
from collections.abc import Iterable

STOPWORDS = frozenset(
    "a an the and or but if then else of to in on at by for with from as is are was were be been being it its this that these those "
    "i you he she we they them his her our your their not no yes do does did done have has had will would can could should may might "
    "than so such into over under about between within without also which who whom what when where why how there here".split()
)
_WORD = re.compile(r"[A-Za-z0-9_]+(?:'[a-z]+)?")
_SENT = re.compile(r"(?<=[.!?])\s+|\n+")


def tokenize(text: str, drop_stopwords: bool = True) -> list[str]:
    words = [w.lower() for w in _WORD.findall(text or "")]
    return [w for w in words if w not in STOPWORDS] if drop_stopwords else words


def sentences(text: str) -> list[str]:
    parts = [p.strip() for p in _SENT.split(text or "")]
    return [p for p in parts if len(tokenize(p)) >= 2]


def estimate_tokens(text: str) -> int:
    """Rough token estimate (~4 chars/token). Used only for *estimates*; providers report actual usage."""
    return max(1, round(len(text or "") / 4))


def jaccard(a: Iterable[str], b: Iterable[str]) -> float:
    sa, sb = set(a), set(b)
    if not sa and not sb:
        return 1.0
    return len(sa & sb) / len(sa | sb)


def cosine(a: str, b: str) -> float:
    ca, cb = Counter(tokenize(a)), Counter(tokenize(b))
    if not ca or not cb:
        return 0.0
    dot = sum(ca[k] * cb.get(k, 0) for k in ca)
    na = math.sqrt(sum(v * v for v in ca.values()))
    nb = math.sqrt(sum(v * v for v in cb.values()))
    return dot / (na * nb) if na and nb else 0.0


def f1(prediction: str, reference: str) -> float:
    p, r = Counter(tokenize(prediction)), Counter(tokenize(reference))
    overlap = sum((p & r).values())
    if not overlap:
        return 0.0
    precision, recall = overlap / sum(p.values()), overlap / sum(r.values())
    return 2 * precision * recall / (precision + recall)


def percentile(values: list[float], q: float) -> float | None:
    """Linear-interpolated percentile, q in [0, 100]."""
    if not values:
        return None
    data = sorted(values)
    if len(data) == 1:
        return float(data[0])
    k = (len(data) - 1) * q / 100
    lo, hi = math.floor(k), math.ceil(k)
    return float(data[lo] + (data[hi] - data[lo]) * (k - lo))


def mean(values: Iterable[float]) -> float | None:
    data = [v for v in values if v is not None]
    return sum(data) / len(data) if data else None


def stdev(values: list[float]) -> float:
    if len(values) < 2:
        return 0.0
    m = sum(values) / len(values)
    return math.sqrt(sum((v - m) ** 2 for v in values) / (len(values) - 1))


def latency_summary(values: list[float]) -> dict:
    return {"count": len(values), "mean": mean(values), **{f"p{q}": percentile(values, q) for q in (50, 90, 95, 99)}}


def clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))
