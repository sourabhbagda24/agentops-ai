import math

import httpx
import pytest

from app import config
from app.tools import embeddings


def _settings(monkeypatch, **kw):
    s = config.get_settings()
    for k, v in {"embedding_backend": "gemini", "embedding_model": "gemini-embedding-001", "gemini_api_key": "k", **kw}.items():
        monkeypatch.setattr(s, k, v, raising=False)


def _patch_http(monkeypatch, handler):
    monkeypatch.setattr(embeddings, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(embeddings.time, "sleep", lambda *_: None)


def test_gemini_embeddings_are_requested_in_batch_and_normalized(monkeypatch):
    _settings(monkeypatch)
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json
        body = json.loads(request.content)
        seen["key"] = request.headers["x-goog-api-key"]
        seen["dims"] = {r["outputDimensionality"] for r in body["requests"]}
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"embeddings": [{"values": [3.0, 4.0]} for _ in body["requests"]]})

    _patch_http(monkeypatch, handler)
    out = embeddings.embed(["a", "b", "c"])
    assert len(out) == 3 and all(math.isclose(sum(x * x for x in v), 1.0) for v in out)
    assert seen["key"] == "k" and seen["dims"] == {768} and seen["url"].endswith("gemini-embedding-001:batchEmbedContents")
    assert embeddings.model_id() == "gemini:gemini-embedding-001:768"


def test_gemini_retries_on_rate_limit_then_succeeds(monkeypatch):
    _settings(monkeypatch)
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(429) if calls["n"] < 3 else httpx.Response(200, json={"embeddings": [{"values": [1.0, 0.0]}]})

    _patch_http(monkeypatch, handler)
    assert embeddings.embed(["x"]) == [[1.0, 0.0]] and calls["n"] == 3


def test_gemini_without_key_fails_clearly_and_upload_path_falls_back_to_bm25(monkeypatch):
    _settings(monkeypatch, gemini_api_key=None)
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        embeddings.embed(["x"])
    vecs, model = embeddings.try_embed(["x"])  # an upload must never fail because embeddings are down
    assert vecs is None and model.startswith("gemini:")


def test_wrong_number_of_vectors_is_an_error(monkeypatch):
    _settings(monkeypatch)
    _patch_http(monkeypatch, lambda r: httpx.Response(200, json={"embeddings": []}))
    with pytest.raises(RuntimeError, match="different number"):
        embeddings.embed(["x"])


def test_local_backend_is_unchanged(monkeypatch):
    _settings(monkeypatch, embedding_backend="local")
    v = embeddings.embed(["hello world"])[0]
    assert len(v) == embeddings.LOCAL_DIM and embeddings.model_id() == "local-hash-256"