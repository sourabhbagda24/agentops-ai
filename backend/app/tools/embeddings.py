"""Embeddings for hybrid retrieval.

* local   - deterministic signed feature hashing of word unigrams/bigrams. No network, no model download. It captures
            lexical overlap and word-order, NOT deep semantics; label results accordingly.
* openai  - POST {base}/embeddings on the OpenAI-compatible endpoint (needs OPENAI_API_KEY). Not exercised against the live API here.
* gemini  - Google Gemini embeddings (free tier with an AI Studio key: GEMINI_API_KEY). Real semantic vectors, 768 dimensions.
            Set EMBEDDING_BACKEND=gemini and EMBEDDING_MODEL=gemini-embedding-001. Only tested here against a mocked transport.
Vectors from different backends/models are never compared (chunks store `embedding_model`).
"""
import hashlib
import logging
import math
import time

import httpx

from ..config import get_settings
from ..util import tokenize

log = logging.getLogger("agentops.embeddings")
LOCAL_DIM = 256
GEMINI_DIM = 768  # gemini-embedding-001 can return 768 dims instead of 3072: much smaller to store and compare, little quality loss


def model_id() -> str:
    s = get_settings()
    if s.embedding_backend == "local":
        return f"local-hash-{LOCAL_DIM}"
    if s.embedding_backend == "gemini":
        return f"gemini:{s.embedding_model}:{GEMINI_DIM}"
    return f"openai:{s.embedding_model}"


def _local(text: str) -> list[float]:
    toks = tokenize(text)
    feats = toks + [f"{a}_{b}" for a, b in zip(toks, toks[1:])]
    vec = [0.0] * LOCAL_DIM
    for f in feats:
        h = int.from_bytes(hashlib.blake2b(f.encode(), digest_size=8).digest(), "big")
        vec[h % LOCAL_DIM] += 1.0 if (h >> 40) & 1 else -1.0
    norm = math.sqrt(sum(v * v for v in vec))
    return [v / norm for v in vec] if norm else vec


def _openai(texts: list[str]) -> list[list[float]]:
    s = get_settings()
    if not s.openai_api_key:
        raise RuntimeError("OPENAI_API_KEY is required for EMBEDDING_BACKEND=openai")
    out: list[list[float]] = []
    with httpx.Client(timeout=s.provider_timeout_seconds) as c:
        for i in range(0, len(texts), 64):
            r = c.post(f"{s.openai_base_url.rstrip('/')}/embeddings", headers={"Authorization": f"Bearer {s.openai_api_key}"},
                       json={"model": s.embedding_model, "input": texts[i:i + 64]})
            r.raise_for_status()
            out += [d["embedding"] for d in sorted(r.json()["data"], key=lambda d: d["index"])]
    return out


def _client() -> httpx.Client:
    return httpx.Client(timeout=get_settings().provider_timeout_seconds)


def _normalize(v: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v] if n else v


def _gemini(texts: list[str]) -> list[list[float]]:
    s = get_settings()
    if not s.gemini_api_key:
        raise RuntimeError("GEMINI_API_KEY is required for EMBEDDING_BACKEND=gemini")
    model = s.embedding_model if s.embedding_model.startswith("gemini") else "gemini-embedding-001"
    url = f"{s.gemini_base_url.rstrip('/')}/v1beta/models/{model}:batchEmbedContents"
    out: list[list[float]] = []
    with _client() as c:
        for i in range(0, len(texts), 50):
            body = {"requests": [{"model": f"models/{model}", "content": {"parts": [{"text": t}]}, "outputDimensionality": GEMINI_DIM} for t in texts[i:i + 50]]}
            for attempt in range(4):  # free tier is rate limited: wait and retry on 429 / 5xx
                r = c.post(url, headers={"x-goog-api-key": s.gemini_api_key}, json=body)
                if r.status_code in (429, 500, 503) and attempt < 3:
                    time.sleep(2 * (attempt + 1))
                    continue
                r.raise_for_status()
                break
            vecs = [e["values"] for e in r.json()["embeddings"]]
            if len(vecs) != len(body["requests"]):
                raise RuntimeError("Gemini returned a different number of embeddings than requested")
            out += [_normalize(v) for v in vecs]  # truncated dimensions are not unit length
    return out


def embed(texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    backend = get_settings().embedding_backend
    if backend == "local":
        return [_local(t) for t in texts]
    return _gemini(texts) if backend == "gemini" else _openai(texts)


def try_embed(texts: list[str]) -> tuple[list[list[float]] | None, str]:
    """Never fail an upload because embeddings are unavailable: the chunk is stored without a vector and BM25 still works."""
    try:
        return embed(texts), model_id()
    except Exception as exc:  # noqa: BLE001
        log.warning("embedding failed, falling back to BM25 only: %s", type(exc).__name__)
        return None, model_id()


def cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def rrf(rankings: list[list[int]], k: int = 60) -> dict[int, float]:
    """Reciprocal rank fusion of several best-first index lists."""
    fused: dict[int, float] = {}
    for ranking in rankings:
        for rank, idx in enumerate(ranking):
            fused[idx] = fused.get(idx, 0.0) + 1.0 / (k + rank + 1)
    return fused