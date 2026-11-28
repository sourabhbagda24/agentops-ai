"""HTTP adapters for OpenAI-compatible APIs (OpenAI, Groq), Anthropic and Gemini.
Unit-tested with mocked HTTP transports. Not exercised against live vendor APIs in this repository."""
import json
import time
from collections.abc import Callable

import httpx

from ..util import estimate_tokens
from .base import LLMRequest, LLMResponse, ProviderError


def _map_status(status: int, provider: str, body: str) -> ProviderError:
    if status in (401, 403):
        return ProviderError("auth", f"{provider} rejected the credentials", provider, status)
    if status == 429:
        return ProviderError("rate_limit", f"{provider} rate limit reached", provider, status)
    if status in (408, 504):
        return ProviderError("timeout", f"{provider} timed out", provider, status)
    if status >= 500:
        return ProviderError("unavailable", f"{provider} unavailable ({status})", provider, status)
    return ProviderError("bad_request", f"{provider} rejected the request ({status}): {body[:200]}", provider, status)


class _HttpProvider:
    name = "http"

    def __init__(self, api_key: str | None, base_url: str, transport: httpx.BaseTransport | None = None) -> None:
        self.api_key, self.base_url, self.transport = api_key, base_url.rstrip("/"), transport

    def _post(self, url: str, headers: dict, payload: dict, timeout: float) -> dict:
        if not self.api_key:
            raise ProviderError("auth", f"no API key configured for {self.name}", self.name)
        try:
            with httpx.Client(transport=self.transport, timeout=timeout) as client:
                response = client.post(url, headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            raise ProviderError("timeout", f"{self.name} request timed out", self.name) from exc
        except httpx.HTTPError as exc:
            raise ProviderError("unavailable", f"{self.name} network error: {type(exc).__name__}", self.name) from exc
        if response.status_code >= 400:
            raise _map_status(response.status_code, self.name, response.text)
        try:
            return response.json()
        except ValueError as exc:
            raise ProviderError("invalid_response", f"{self.name} returned non-JSON body", self.name) from exc

    def health(self) -> bool:
        return bool(self.api_key)


class OpenAICompatibleProvider(_HttpProvider):
    def __init__(self, name: str, api_key: str | None, base_url: str, transport=None) -> None:
        super().__init__(api_key, base_url, transport)
        self.name = name

    supports_streaming = True

    def _stream(self, url: str, headers: dict, payload: dict, timeout: float, on_delta: Callable[[str], None]) -> tuple[str, dict]:
        """Server-sent events from an OpenAI-compatible /chat/completions. Returns (full text, usage dict)."""
        if not self.api_key:
            raise ProviderError("auth", f"no API key configured for {self.name}", self.name)
        parts: list[str] = []
        usage: dict = {}
        try:
            with httpx.Client(transport=self.transport, timeout=timeout) as client, client.stream("POST", url, headers=headers, json=payload) as response:
                if response.status_code >= 400:
                    response.read()
                    raise _map_status(response.status_code, self.name, response.text)
                for line in response.iter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    if not data:
                        continue
                    try:
                        frame = json.loads(data)
                        usage = frame.get("usage") or usage
                        choices = frame.get("choices") or []
                        piece = ((choices[0].get("delta") or {}).get("content") or "") if choices else ""
                    except (ValueError, AttributeError, IndexError, TypeError) as exc:
                        raise ProviderError("invalid_response", f"{self.name} sent a malformed stream frame", self.name) from exc
                    if piece:
                        parts.append(piece)
                        on_delta(piece)
        except httpx.TimeoutException as exc:
            raise ProviderError("timeout", f"{self.name} request timed out", self.name) from exc
        except httpx.HTTPError as exc:
            raise ProviderError("unavailable", f"{self.name} network error: {type(exc).__name__}", self.name) from exc
        return "".join(parts), usage

    def generate(self, request: LLMRequest, on_delta: Callable[[str], None] | None = None) -> LLMResponse:
        messages = ([{"role": "system", "content": request.system}] if request.system else []) + [{"role": "user", "content": request.prompt}]
        payload = {"model": request.model, "messages": messages, "temperature": request.temperature, "max_tokens": request.max_tokens}
        if request.json_mode:
            payload["response_format"] = {"type": "json_object"}
        started = time.perf_counter()
        if on_delta is not None:
            payload["stream"] = True
            payload["stream_options"] = {"include_usage": True}
            text, usage = self._stream(f"{self.base_url}/chat/completions", {"Authorization": f"Bearer {self.api_key}"}, payload, request.timeout, on_delta)
            raw: dict = {}
            if usage:
                tokens_in, tokens_out = int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0))
            else:  # the provider reported no usage on the stream: estimate, and say so
                tokens_in, tokens_out = estimate_tokens(request.system + request.prompt), estimate_tokens(text) if text else 0
                tokens_out = max(tokens_out, 1) if text else 0
                raw["usage_estimated"] = True
            return LLMResponse(text, tokens_in, tokens_out, request.model, self.name, int((time.perf_counter() - started) * 1000), raw)
        data = self._post(f"{self.base_url}/chat/completions", {"Authorization": f"Bearer {self.api_key}"}, payload, request.timeout)
        try:
            text = data["choices"][0]["message"]["content"] or ""
            usage = data.get("usage") or {}
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError("invalid_response", f"{self.name} response missing choices", self.name) from exc
        return LLMResponse(text, int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0)), request.model, self.name,
                           int((time.perf_counter() - started) * 1000))


class AnthropicProvider(_HttpProvider):
    name = "anthropic"

    def generate(self, request: LLMRequest, on_delta=None) -> LLMResponse:  # on_delta ignored: the gateway replays the finished text instead
        payload = {"model": request.model, "max_tokens": request.max_tokens, "temperature": request.temperature,
                   "messages": [{"role": "user", "content": request.prompt}]}
        if request.system:
            payload["system"] = request.system
        started = time.perf_counter()
        data = self._post(f"{self.base_url}/v1/messages", {"x-api-key": self.api_key or "", "anthropic-version": "2023-06-01"}, payload, request.timeout)
        try:
            text = "".join(block.get("text", "") for block in data["content"] if block.get("type") == "text")
            usage = data.get("usage") or {}
        except (KeyError, TypeError, AttributeError) as exc:
            raise ProviderError("invalid_response", "anthropic response missing content", self.name) from exc
        return LLMResponse(text, int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0)), request.model, self.name,
                           int((time.perf_counter() - started) * 1000))


class GeminiProvider(_HttpProvider):
    name = "gemini"

    def generate(self, request: LLMRequest, on_delta=None) -> LLMResponse:  # on_delta ignored: the gateway replays the finished text instead
        payload: dict = {"contents": [{"role": "user", "parts": [{"text": request.prompt}]}],
                         "generationConfig": {"temperature": request.temperature, "maxOutputTokens": request.max_tokens}}
        if request.system:
            payload["systemInstruction"] = {"parts": [{"text": request.system}]}
        if request.json_mode:
            payload["generationConfig"]["responseMimeType"] = "application/json"
        started = time.perf_counter()
        url = f"{self.base_url}/v1beta/models/{request.model}:generateContent"
        data = self._post(url, {"x-goog-api-key": self.api_key or ""}, payload, request.timeout)
        try:
            text = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
            usage = data.get("usageMetadata") or {}
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError("invalid_response", "gemini response missing candidates", self.name) from exc
        return LLMResponse(text, int(usage.get("promptTokenCount", 0)), int(usage.get("candidatesTokenCount", 0)), request.model, self.name,
                           int((time.perf_counter() - started) * 1000))