"""Streaming: provider SSE parsing (mocked transport), token events end to end, reset on retry, bounded buffers and the on/off switch."""
import json

import httpx
import pytest
from app.config import get_settings
from app.orchestration import stream_hub
from app.providers.base import LLMRequest, ProviderError
from app.providers.http_adapters import OpenAICompatibleProvider


def sse(*chunks, done=True):
    lines = [f"data: {json.dumps(c)}\n\n" for c in chunks] + (["data: [DONE]\n\n"] if done else [])
    return "".join(lines).encode()


def provider(handler, name="groq"):
    return OpenAICompatibleProvider(name, "key", "https://api.test/v1", transport=httpx.MockTransport(handler))


def delta(text):
    return {"choices": [{"delta": {"content": text}}]}


def test_adapter_streams_deltas_and_reads_usage_from_last_chunk():
    seen = {}

    def handler(req: httpx.Request):
        seen["payload"] = json.loads(req.content)
        return httpx.Response(200, content=sse(delta("Hel"), delta("lo "), delta("world"), {"choices": [], "usage": {"prompt_tokens": 12, "completion_tokens": 3}}))

    got: list[str] = []
    resp = provider(handler).generate(LLMRequest(prompt="hi", model="m"), on_delta=got.append)
    assert got == ["Hel", "lo ", "world"] and resp.text == "Hello world"
    assert (resp.input_tokens, resp.output_tokens) == (12, 3) and seen["payload"]["stream"] is True


def test_adapter_estimates_usage_and_says_so_when_provider_reports_none():
    resp = provider(lambda r: httpx.Response(200, content=sse(delta("some streamed text here")))).generate(LLMRequest(prompt="a question", model="m"), on_delta=lambda _t: None)
    assert resp.text == "some streamed text here" and resp.raw.get("usage_estimated") is True and resp.output_tokens >= 1


def test_adapter_maps_errors_and_malformed_frames():
    with pytest.raises(ProviderError) as e:
        provider(lambda r: httpx.Response(401, json={"error": "bad key"})).generate(LLMRequest(prompt="x", model="m"), on_delta=lambda _t: None)
    assert e.value.kind == "auth"
    with pytest.raises(ProviderError) as e:
        provider(lambda r: httpx.Response(200, content=b"data: {not json}\n\n")).generate(LLMRequest(prompt="x", model="m"), on_delta=lambda _t: None)
    assert e.value.kind == "invalid_response"

    def boom(_req):
        raise httpx.ConnectError("down")
    with pytest.raises(ProviderError) as e:
        provider(boom).generate(LLMRequest(prompt="x", model="m"), on_delta=lambda _t: None)
    assert e.value.kind == "unavailable"


def test_adapter_without_on_delta_still_uses_the_normal_non_streaming_call():
    payloads = []

    def handler(req: httpx.Request):
        payloads.append(json.loads(req.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "plain"}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}})

    assert provider(handler).generate(LLMRequest(prompt="x", model="m")).text == "plain" and "stream" not in payloads[0]


# ----------------------------------------------------------------------------- hub
def test_hub_orders_events_resets_and_stays_bounded(monkeypatch):
    monkeypatch.setattr(get_settings(), "stream_buffer_events", 5)
    sink = stream_hub.Sink("hub-ex", "writer", "writer")
    for w in ["a", "b", "c"]:
        sink.delta(w)
    sink.reset()
    sink.delta("")  # empty pieces are ignored
    for w in ["x", "y", "z", "w"]:
        sink.delta(w)
    events = stream_hub.read("hub-ex")
    assert len(events) == 5 and [e["seq"] for e in events] == sorted(e["seq"] for e in events)  # bounded to the newest 5, still in order
    assert stream_hub.read("hub-ex", after_seq=events[-2]["seq"]) == [events[-1]]
    assert stream_hub.read("never-published") == []
    stream_hub.close("hub-ex")


# ----------------------------------------------------------------------------- end to end
def sse_body(client, org, execution_id):
    with client.stream("GET", f"/api/v1/executions/{execution_id}/stream", headers=org.h) as r:
        assert r.status_code == 200
        return "".join(r.iter_text())


def events_of(body, name):
    out = []
    for frame in body.split("\n\n"):
        if frame.startswith(f"event: {name}\n"):
            out.append(json.loads(frame.split("data: ", 1)[1]))
    return out


def test_tokens_are_streamed_per_step_when_enabled(org, client, monkeypatch):
    monkeypatch.setattr(get_settings(), "stream_tokens", True)
    ex = org.run()
    body = sse_body(client, org, ex["id"])
    tokens = events_of(body, "token")
    assert tokens and all({"step", "role", "text"} <= set(t) for t in tokens)
    assert len({t["step"] for t in tokens}) >= 2  # more than one step produced text
    assert events_of(body, "status")[-1]["status"] == "succeeded"


def test_no_token_events_when_disabled(org, client, monkeypatch):
    monkeypatch.setattr(get_settings(), "stream_tokens", False)
    ex = org.run()
    body = sse_body(client, org, ex["id"])
    assert "event: token" not in body and "event: step" in body


def test_stream_of_another_orgs_execution_is_404(make_org, client):
    a, b = make_org(), make_org()
    ex = a.run()
    r = client.get(f"/api/v1/executions/{ex['id']}/stream", headers=b.h)
    assert r.status_code == 404