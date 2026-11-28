"""Pure-python BM25 retrieval over document chunks (default vector-free store; swap for FAISS/Qdrant via the same interface)."""
import math
import re
from collections import Counter

from ..util import tokenize

_SPLIT = re.compile(r"(?<=[.!?])\s+")
# Only patterns that are unmistakably headings: "2. Contoso Insights", "3.1 Pricing", "Q7. Thread ID vs State", "# Title", "SECURITY AND COMPLIANCE", "Plans:".
# Plain short lines (e.g. a table cell like "Starter") are NOT treated as headings, because that would label rows wrongly.
# A number WITHOUT a dot ("403 Forbidden", "2 API calls, DB and retrieval") is not a heading: it is usually the wrapped tail of a long title or body text.
_NUMBERED_HEADING = re.compile(r"^(?:\d+[.)]|\d+(?:\.\d+)+[.)]?)\s+[A-Z][^.!?;]*$")
_QUESTION_HEADING = re.compile(r"^Q\d+\s*[.:)]\s*\S")
_PAGE_MARKER = re.compile(r"^\[page \d+\]\s*")
_PAGE_NUMBER_LINE = re.compile(r"^Page\s+\d+(?:\s*(?:/|of)\s*\d+)?$", re.I)
_MARKDOWN_HEADING = re.compile(r"^#{1,6}\s+\S")
MAX_HEADING_WORDS = 10


def is_heading(line: str) -> bool:
    line = line.strip()
    words = len(line.split())
    if not line or words > MAX_HEADING_WORDS:
        return False
    if _MARKDOWN_HEADING.match(line) or _NUMBERED_HEADING.match(line) or _QUESTION_HEADING.match(line):
        return True
    letters = [c for c in line if c.isalpha()]
    if len(letters) >= 4 and all(c.isupper() for c in letters) and not line.endswith((".", ",")):
        return True  # ALL CAPS title
    return line.endswith(":") and words <= 6 and line[0].isupper() and not any(c.isdigit() for c in line)


def clean_lines(text: str) -> list[str]:
    """Split into lines, drop the "[page N]" markers and PDF page furniture (running header/footer + "Page N" lines).

    A line counts as a running header/footer only when it sits next to a "Page N" line at least 3 times in the document, so repeated
    content labels such as "Hinglish explanation" are kept. Without this, a footer lands inside a sentence that continues across pages
    ("... rather than | LangGraph Interview Preparation | English Page 5 | replaced.") and chunks get cut and mislabeled."""
    lines = [_PAGE_MARKER.sub("", ln.strip()) for ln in text.split("\n")]
    numbers = [i for i, ln in enumerate(lines) if _PAGE_NUMBER_LINE.match(ln)]
    furniture: set[str] = set()
    if numbers:
        near: Counter = Counter()
        for i in numbers:
            for j in (i - 1, i + 1):
                if 0 <= j < len(lines) and lines[j] and not _PAGE_NUMBER_LINE.match(lines[j]):
                    near[lines[j]] += 1
        furniture = {ln for ln, c in near.items() if c >= 3 and len(ln.split()) <= 14}
    return [ln for ln in lines if ln and ln not in furniture and not _PAGE_NUMBER_LINE.match(ln)]


def _context_prefix(title: str | None, heading: str | None) -> str:
    parts = [x.strip()[:80] for x in (title, heading) if x and x.strip()]
    return f"[{' > '.join(parts)}] " if parts else ""


def chunk_text(text: str, max_words: int = 120, overlap: int = 20, title: str | None = None) -> list[str]:
    """Pack whole sentences/lines into chunks of at most ~max_words words, each starting with where it came from.

    - Splitting on sentence and line boundaries keeps a fact (e.g. a price-table row) in one chunk instead of cutting it in half.
    - The last sentence(s) of a chunk (up to `overlap` words) are repeated at the start of the next one so context is not lost at the seam.
    - A heading always starts a new chunk (and nothing is carried over from the previous section), so a chunk belongs to one section.
    - Every chunk gets a short prefix "[document title > nearest heading above] " (headings: "2. Contoso Insights", "# Title", ALL CAPS, "Plans:").
      Without it a chunk such as "Enterprise 129 Dedicated support..." says nothing about WHICH company it belongs to, so a question about
      that company cannot find it and a model may answer "not disclosed". The prefix is extra to `max_words`.
    - A single sentence longer than max_words is split by words.
    """
    units: list[tuple[str, str | None, bool]] = []  # (text, heading in effect at this unit, is_heading)
    heading: str | None = None
    for line in clean_lines(text):
        if is_heading(line):
            heading = line.lstrip("# ").strip()
            units.append((line, heading, True))
            continue
        for part in _SPLIT.split(line):
            part = part.strip()
            if not part:
                continue
            words = part.split()
            if len(words) <= max_words:
                units.append((part, heading, False))
            else:
                step = max(1, max_words - overlap)
                units.extend((" ".join(words[i:i + max_words]), heading, False) for i in range(0, len(words), step))

    chunks: list[str] = []
    cur: list[tuple[str, str | None, bool]] = []
    cur_words = 0

    def flush() -> None:
        first = cur[0]
        head = None if first[2] else first[1]  # a chunk that starts with its own heading line needs no extra heading
        chunks.append(_context_prefix(title, head) + " ".join(u[0] for u in cur))

    for u in units:
        n = len(u[0].split())
        if cur and (u[2] or cur_words + n > max_words):  # a new section always starts a new chunk, so a chunk never mixes two sections
            flush()
            carry: list[tuple[str, str | None, bool]] = []
            carried = 0
            for prev in reversed(cur if not u[2] else []):  # no overlap across a section boundary
                pn = len(prev[0].split())
                if carried + pn > overlap:
                    break
                carry.insert(0, prev)
                carried += pn
            cur, cur_words = carry, carried
        cur.append(u)
        cur_words += n
    if cur:
        flush()
    return chunks


def bm25_rank(query: str, docs: list[str], k: int = 5, k1: float = 1.5, b: float = 0.75) -> list[tuple[int, float]]:
    tokenized = [tokenize(d) for d in docs]
    n = len(tokenized)
    if not n:
        return []
    avgdl = sum(len(t) for t in tokenized) / n or 1.0
    df: Counter = Counter()
    for toks in tokenized:
        df.update(set(toks))
    q_terms = tokenize(query)
    scored = []
    for i, toks in enumerate(tokenized):
        tf, score = Counter(toks), 0.0
        for term in q_terms:
            if term not in tf:
                continue
            idf = math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5))
            score += idf * tf[term] * (k1 + 1) / (tf[term] + k1 * (1 - b + b * len(toks) / avgdl))
        if score > 0:
            scored.append((i, round(score, 6)))
    return sorted(scored, key=lambda x: -x[1])[:k]