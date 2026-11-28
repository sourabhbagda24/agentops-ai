"""Label-based RAG evaluation: retrieval ranking metrics + answer-level checks. Pure functions, standard library only.

How relevance is labelled
-------------------------
A question has `facts`. Each fact is a list of alternative spellings (any one counts). A retrieved chunk is RELEVANT when it
contains at least one fact. Labels are substrings, not chunk ids, so they survive re-uploading / re-chunking a document.
Matching ignores case and ALL whitespace, because PDF extraction produces "Scikit -learn" and "W eaviate".

Metrics (k = how many chunks the search returned/kept)
  hit@k        1 if any relevant chunk is in the top k
  recall@k     facts found in the top-k chunks / total facts (a fact may live in any chunk)
  precision@k  relevant chunks / k
  mrr          1 / rank of the first relevant chunk (0 if none)
  ndcg@k       binary-relevance nDCG; the ideal ranking puts max(facts, relevant-retrieved) hits on top (capped at k), so it stays <= 1
Answer level (needs an LLM; skipped with --no-llm)
  correct      the answer contains every required item
  abstained    the model said NOT_FOUND; unanswerable questions SHOULD abstain, answerable ones should NOT (false refusal)
  citation_ok  every [n] cite points at a real chunk and at least one cited chunk is relevant
  faithful     an LLM judge says every claim is supported by the chunks (an opinion, not ground truth)
"""
import math
import re
from collections.abc import Callable

NOT_FOUND = "NOT_FOUND"


def squeeze(text: str) -> str:
    return re.sub(r"\s+", "", (text or "").lower())


def contains_any(text: str, alternatives: list[str]) -> bool:
    t = squeeze(text)
    return any(squeeze(a) in t for a in alternatives)


def chunk_relevant(text: str, facts: list[list[str]]) -> bool:
    return any(contains_any(text, f) for f in facts)


def retrieval_metrics(chunks: list[str], facts: list[list[str]], k: int) -> dict | None:
    """None when there are no facts (unanswerable question): ranking metrics are undefined, not zero."""
    if not facts:
        return None
    top = chunks[:k]
    rel = [chunk_relevant(c, facts) for c in top]
    found = sum(1 for f in facts if any(contains_any(c, f) for c in top))
    first = next((i for i, r in enumerate(rel, 1) if r), None)
    dcg = sum(1 / math.log2(i + 1) for i, r in enumerate(rel, 1) if r)
    n_ideal = min(k, max(len(facts), sum(rel)))  # never fewer ideal hits than relevant chunks actually retrieved, so nDCG <= 1
    ideal = sum(1 / math.log2(i + 1) for i in range(1, n_ideal + 1))
    return {
        "hit": 1.0 if any(rel) else 0.0,
        "recall": round(found / len(facts), 4),
        "precision": round(sum(rel) / k, 4) if k else 0.0,
        "mrr": round(1 / first, 4) if first else 0.0,
        "ndcg": round(dcg / ideal, 4) if ideal else 0.0,
        "facts_found": found, "facts_total": len(facts),
    }


def answer_correct(answer: str, must_include: list[list[str]]) -> bool | None:
    if not must_include:
        return None
    return all(contains_any(answer, alts) for alts in must_include)


def abstained(answer: str) -> bool:
    return NOT_FOUND.lower() in (answer or "").lower()


def citation_ok(answer: str, chunks: list[str], facts: list[list[str]]) -> bool | None:
    cites = {int(n) for n in re.findall(r"\[(\d{1,2})\]", answer or "")}
    if not cites or not facts:
        return None if not cites else False
    if any(n < 1 or n > len(chunks) for n in cites):
        return False
    return any(chunk_relevant(chunks[n - 1], facts) for n in cites)


def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 4) if values else None


def build_answer_prompt(question: str, chunks: list[str]) -> str:
    ctx = "\n\n".join(f"[{i}] {c}" for i, c in enumerate(chunks, 1))
    return (f"Answer the question using ONLY the numbered context below. Cite the chunk numbers you used like [1]. "
            f"If the context does not contain the answer, reply exactly {NOT_FOUND} and nothing else.\n\n"
            f"Context:\n{ctx}\n\nQuestion: {question}\nAnswer:")


def build_judge_prompt(answer: str, chunks: list[str]) -> str:
    ctx = "\n\n".join(f"[{i}] {c}" for i, c in enumerate(chunks, 1))
    return ("You are a strict fact checker. Decide whether EVERY factual claim in the ANSWER is supported by the CONTEXT. "
            'Reply with JSON only: {"supported": true|false, "unsupported": ["claim", ...]}\n\n'
            f"CONTEXT:\n{ctx}\n\nANSWER:\n{answer}")


def run_eval(dataset: list[dict], search: Callable[[str, int], list[dict]], k: int = 5,
             generate: Callable[[str], str] | None = None, judge: Callable[[str], dict | None] | None = None) -> dict:
    """search(question, k) -> list of {"text", "score", ...}; generate(prompt) -> answer text; judge(prompt) -> {"supported": bool} or None."""
    rows = []
    for q in dataset:
        hits = search(q["question"], k)
        chunks = [h["text"] for h in hits]
        facts = q.get("facts", [])
        answerable = q.get("answerable", True)
        row = {"id": q["id"], "question": q["question"], "answerable": answerable, "n_chunks": len(chunks),
               "top_score": hits[0].get("score") if hits else None, "retrieval": retrieval_metrics(chunks, facts, k) if answerable else None,
               "chunks": [{"score": h.get("score"), "relevant": chunk_relevant(h["text"], facts), "preview": h["text"][:160]} for h in hits]}
        if generate is not None:
            ans = generate(build_answer_prompt(q["question"], chunks)) if chunks else NOT_FOUND
            row["answer"] = ans
            row["abstained"] = abstained(ans)
            if answerable:
                row["correct"] = answer_correct(ans, q.get("answer_must_include", []))
                row["citation_ok"] = None if row["abstained"] else citation_ok(ans, chunks, facts)
            if judge is not None and not row["abstained"]:
                verdict = judge(build_judge_prompt(ans, chunks))
                row["faithful"] = None if verdict is None else bool(verdict.get("supported"))
        rows.append(row)
    return {"k": k, "rows": rows, "summary": summarize(rows)}


def summarize(rows: list[dict]) -> dict:
    ans = [r for r in rows if r["answerable"]]
    unans = [r for r in rows if not r["answerable"]]
    ret = [r["retrieval"] for r in ans if r["retrieval"]]
    has_llm = any("abstained" in r for r in rows)
    out = {
        "questions": len(rows), "answerable": len(ans), "unanswerable": len(unans),
        "hit_rate": _mean([m["hit"] for m in ret]), "recall": _mean([m["recall"] for m in ret]), "precision": _mean([m["precision"] for m in ret]),
        "mrr": _mean([m["mrr"] for m in ret]), "ndcg": _mean([m["ndcg"] for m in ret]),
    }
    if has_llm:
        correct = [r["correct"] for r in ans if r.get("correct") is not None]
        cites = [r["citation_ok"] for r in ans if r.get("citation_ok") is not None]
        faith = [r["faithful"] for r in rows if r.get("faithful") is not None]
        out.update({
            "answer_correctness": _mean([1.0 if c else 0.0 for c in correct]),
            "citation_accuracy": _mean([1.0 if c else 0.0 for c in cites]),
            "faithfulness_judge": _mean([1.0 if f else 0.0 for f in faith]),
            "abstention_accuracy": _mean([1.0 if r["abstained"] else 0.0 for r in unans]),
            "false_refusal_rate": _mean([1.0 if r["abstained"] else 0.0 for r in ans]),
        })
    return out


# ---------------------------------------------------------------------------------------------------------------------
# Auto-generated dataset for ANY document (so one script works for every PDF).
# Honest scope: questions are written by an LLM from the document's own passages, so they are usually easier and share words
# with the text (flatters keyword search). Every label is validated by code (quote and keywords must literally occur in the
# passage) - nothing unverifiable is kept - but the unanswerable questions are only "probably not in the document".
# Use hand-written datasets (evals/*.json) when the result will be quoted as a benchmark.
# ---------------------------------------------------------------------------------------------------------------------
def make_passages(text: str, n: int, words: int = 150) -> list[str]:
    toks = text.split()
    windows = [" ".join(toks[i:i + words]) for i in range(0, len(toks), words)]
    windows = [w for w in windows if len(w.split()) >= 40]
    if len(windows) <= n:
        return windows
    step = len(windows) / n
    return [windows[int(i * step)] for i in range(n)]


def build_question_prompt(passage: str) -> str:
    return ("Read the PASSAGE and write ONE factual question that a person who has NOT seen the passage could ask, answerable from the passage alone. "
            "Do not say 'the passage' or 'the text' in the question. Then copy a VERBATIM snippet of 6-12 words from the passage that contains the answer, "
            "and list 1-3 short answer keywords that appear inside that snippet.\n"
            'Reply with JSON only: {"question": "...", "snippet": "...", "keywords": ["..."]}\n\nPASSAGE:\n' + passage)


def build_unanswerable_prompt(sample: str, n: int) -> str:
    return (f"Below is an excerpt of a document. Write {n} specific factual questions that sound relevant to this kind of document but whose answers "
            'are almost certainly NOT stated anywhere in it (e.g. salary, age, phone number, a competitor, a date or number it never mentions). '
            'Reply with JSON only: {"questions": ["...", "..."]}\n\nEXCERPT:\n' + sample)


def validate_generated(item: dict | None, passage: str, idx: int) -> dict | None:
    """Keep a generated question only when its labels are literally present in the passage."""
    if not isinstance(item, dict):
        return None
    q, snip, kws = (item.get("question") or "").strip(), (item.get("snippet") or "").strip(), item.get("keywords") or []
    if len(q) < 10 or not snip or squeeze(snip) not in squeeze(passage):
        return None
    kws = [k.strip() for k in kws if isinstance(k, str) and len(k.strip()) >= 2 and squeeze(k) in squeeze(snip)]
    if not kws:
        return None
    return {"id": f"a{idx:02d}", "question": q, "answerable": True, "facts": [[snip]], "answer_must_include": [[k] for k in kws], "auto": True}


def unanswerable_items(raw: dict | None, start: int) -> list[dict]:
    qs = [q.strip() for q in (raw or {}).get("questions", []) if isinstance(q, str) and len(q.strip()) >= 10]
    return [{"id": f"u{start + i:02d}", "question": q, "answerable": False, "auto": True} for i, q in enumerate(qs)]


def parse_json_object(text: str) -> dict | None:
    """First {...} block in an LLM reply, or None (models sometimes wrap JSON in prose or code fences)."""
    import json as _json
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        data = _json.loads(m.group(0))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def generate_dataset(chunks: list[str], n: int, n_unanswerable: int, ask: Callable[[str], str]) -> dict:
    """Build a labelled question set from a document's own chunks. `ask(prompt) -> reply text` is the only LLM touchpoint.
    Raises RuntimeError when every question failed (e.g. no model available), so the caller can show the real reason."""
    usable = [c for c in chunks if len(c.split()) >= 25]
    if not usable:
        raise RuntimeError("this document has no chunk with enough text to write questions from")
    step = max(1, len(usable) / n)
    picked = [usable[min(len(usable) - 1, int(i * step))] for i in range(min(n, len(usable)))]
    items: list[dict] = []
    errors: list[str] = []
    skipped = 0
    for i, chunk in enumerate(picked, 1):
        try:
            item = validate_generated(parse_json_object(ask(build_question_prompt(chunk))), chunk, i)
        except Exception as exc:  # noqa: BLE001 - one bad call must not lose the others
            errors.append(str(exc)[:200])
            continue
        if item and all(item["question"] != x["question"] for x in items):
            items.append(item)
        else:
            skipped += 1
    if not items:
        raise RuntimeError(errors[-1] if errors else "the model returned no usable questions; try again")
    if n_unanswerable:
        try:
            sample = " ".join(" ".join(usable).split()[:700])
            items += unanswerable_items(parse_json_object(ask(build_unanswerable_prompt(sample, n_unanswerable))), 1)
        except Exception as exc:  # noqa: BLE001
            errors.append(str(exc)[:200])
    return {"items": items, "answerable": sum(1 for x in items if x["answerable"]), "unanswerable": sum(1 for x in items if not x["answerable"]), "skipped": skipped, "errors": errors}