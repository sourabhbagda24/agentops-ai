"""AgentOps SDK: send traces from any Python app to an AgentOps server (LangSmith-style).

    from agentops_sdk import AgentOps
    ops = AgentOps(base_url="http://localhost:8000", api_key="aop_...", project="my-app")

    @ops.trace("answer_question")
    def answer(q): ...

    with ops.span("retrieve", kind="retriever", input=q) as sp:
        docs = search(q); sp.set_output(docs)

Standard library only. Sending happens on a background thread and never raises into your app: if the server is down, spans are
retried a few times and then dropped (see `ops.dropped`). The server is idempotent per (trace_id, span_id), so retries are safe.
"""
import atexit
import contextvars
import functools
import json
import queue
import threading
import time
import urllib.error
import urllib.request
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Callable, Iterator

__all__ = ["AgentOps", "Span"]
__version__ = "0.1.0"

_MAX_TEXT = 50_000
_current: contextvars.ContextVar["Span | None"] = contextvars.ContextVar("agentops_current_span", default=None)


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value[:_MAX_TEXT]
    try:
        return json.dumps(value, default=repr, ensure_ascii=False)[:_MAX_TEXT]
    except (TypeError, ValueError):
        return repr(value)[:_MAX_TEXT]


def _new_id() -> str:
    return uuid.uuid4().hex[:16]


class Span:
    def __init__(self, name: str, kind: str, trace_id: str, parent_id: str | None, project: str, input: Any = None, tags: list[str] | None = None, metadata: dict | None = None) -> None:
        self.name, self.kind, self.trace_id, self.parent_id, self.project = name, kind, trace_id, parent_id, project
        self.span_id = _new_id()
        self.input, self.output, self.error = _text(input), "", None
        self.provider = self.model = None
        self.input_tokens = self.output_tokens = 0
        self.tags, self.metadata = list(tags or []), dict(metadata or {})
        self.started_at = datetime.now(timezone.utc)
        self._t0 = time.perf_counter()
        self.duration_ms = 0.0

    def set_input(self, value: Any) -> None:
        self.input = _text(value)

    def set_output(self, value: Any) -> None:
        self.output = _text(value)

    def set_error(self, exc: BaseException | str) -> None:
        self.error = (f"{type(exc).__name__}: {exc}" if isinstance(exc, BaseException) else str(exc))[:2000]

    def set_usage(self, model: str | None = None, provider: str | None = None, input_tokens: int = 0, output_tokens: int = 0) -> None:
        self.model, self.provider = model, provider
        self.input_tokens, self.output_tokens = int(input_tokens or 0), int(output_tokens or 0)

    def to_dict(self) -> dict:
        return {
            "trace_id": self.trace_id, "span_id": self.span_id, "parent_id": self.parent_id, "project": self.project, "name": self.name[:200], "kind": self.kind,
            "status": "error" if self.error else "ok", "input": self.input, "output": self.output, "error": self.error, "provider": self.provider, "model": self.model,
            "input_tokens": self.input_tokens, "output_tokens": self.output_tokens, "started_at": self.started_at.isoformat(), "duration_ms": round(self.duration_ms, 3),
            "tags": self.tags[:20], "metadata": self.metadata,
        }


class AgentOps:
    def __init__(self, base_url: str = "http://localhost:8000", api_key: str | None = None, project: str = "default", *, enabled: bool = True, batch_size: int = 50,
                 flush_interval: float = 2.0, timeout: float = 5.0, max_retries: int = 3, transport: Callable[[dict], None] | None = None) -> None:
        self.base_url, self.api_key, self.project = base_url.rstrip("/"), api_key, project
        self.enabled, self.batch_size, self.flush_interval, self.timeout, self.max_retries = enabled, batch_size, flush_interval, timeout, max_retries
        self._transport = transport or self._http_send
        self._q: queue.Queue[dict] = queue.Queue(maxsize=10_000)
        self.sent = self.dropped = 0
        self._stop = threading.Event()
        self._worker = threading.Thread(target=self._loop, name="agentops-sdk", daemon=True)
        if enabled:
            self._worker.start()
            atexit.register(self.close)

    # ---- tracing API -------------------------------------------------------
    @contextmanager
    def span(self, name: str, kind: str = "chain", input: Any = None, tags: list[str] | None = None, metadata: dict | None = None) -> Iterator[Span]:
        parent = _current.get()
        sp = Span(name, kind, parent.trace_id if parent else _new_id(), parent.span_id if parent else None, self.project, input, tags, metadata)
        token = _current.set(sp)
        try:
            yield sp
        except BaseException as exc:
            sp.set_error(exc)
            raise
        finally:
            sp.duration_ms = (time.perf_counter() - sp._t0) * 1000
            _current.reset(token)
            self._enqueue(sp)

    def trace(self, name: str | Callable | None = None, kind: str = "chain", tags: list[str] | None = None) -> Callable:
        """Decorator: records the call's arguments, return value and any exception as a span. Works as @ops.trace or @ops.trace("name")."""
        def decorate(fn: Callable) -> Callable:
            label = name if isinstance(name, str) else fn.__name__

            @functools.wraps(fn)
            def wrapper(*args: Any, **kwargs: Any) -> Any:
                with self.span(label, kind=kind, input={"args": args, "kwargs": kwargs}, tags=tags) as sp:
                    result = fn(*args, **kwargs)
                    sp.set_output(result)
                    return result
            return wrapper
        return decorate(name) if callable(name) else decorate

    def wrap_openai(self, client: Any, provider: str = "openai") -> Any:
        """Record every `client.chat.completions.create(...)` as an llm span (tokens and model included). Works with OpenAI and Groq SDK clients; no streaming."""
        original = client.chat.completions.create

        @functools.wraps(original)
        def create(*args: Any, **kwargs: Any) -> Any:
            with self.span(f"{provider}.chat", kind="llm", input=kwargs.get("messages")) as sp:
                response = original(*args, **kwargs)
                usage = getattr(response, "usage", None)
                sp.set_usage(getattr(response, "model", None) or kwargs.get("model"), provider, getattr(usage, "prompt_tokens", 0), getattr(usage, "completion_tokens", 0))
                try:
                    sp.set_output(response.choices[0].message.content)
                except (AttributeError, IndexError):
                    sp.set_output(repr(response))
                return response
        client.chat.completions.create = create
        return client

    # ---- delivery ----------------------------------------------------------
    def _enqueue(self, sp: Span) -> None:
        if not self.enabled:
            return
        try:
            self._q.put_nowait(sp.to_dict())
        except queue.Full:
            self.dropped += 1

    def flush(self, timeout: float = 10.0) -> None:
        """Block until queued spans were sent (or dropped), at most `timeout` seconds."""
        deadline = time.monotonic() + timeout
        while not self._q.empty() and time.monotonic() < deadline:
            self._send_batch(self._drain())
        self._send_batch(self._drain())

    def close(self) -> None:
        if not self._stop.is_set():
            self._stop.set()
            self.flush()

    def _drain(self) -> list[dict]:
        batch: list[dict] = []
        while len(batch) < min(self.batch_size, 200):
            try:
                batch.append(self._q.get_nowait())
            except queue.Empty:
                break
        return batch

    def _loop(self) -> None:
        while not self._stop.wait(self.flush_interval):
            self._send_batch(self._drain())

    def _send_batch(self, batch: list[dict]) -> None:
        if not batch:
            return
        for attempt in range(self.max_retries):
            try:
                self._transport({"spans": batch})
                self.sent += len(batch)
                return
            except Exception:  # noqa: BLE001 - tracing must never break the host app
                time.sleep(min(0.2 * 2**attempt, 2.0))
        self.dropped += len(batch)

    def _http_send(self, payload: dict) -> None:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["X-API-Key"] = self.api_key
        req = urllib.request.Request(f"{self.base_url}/api/v1/traces/ingest", data=json.dumps(payload).encode(), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310 - URL is operator configured
                resp.read()
        except urllib.error.HTTPError as exc:
            if 400 <= exc.code < 500 and exc.code != 429:
                self.dropped += len(payload["spans"])  # a bad request will never succeed on retry: drop it, do not loop
                return
            raise