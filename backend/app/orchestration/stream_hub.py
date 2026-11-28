"""In-process hub that carries LLM output tokens from the worker thread to SSE readers (STREAM_TOKENS=true).

Scope, stated plainly: the hub lives in the memory of ONE process. Token streaming therefore works when the run executes in the same
process that serves the SSE request (EXECUTION_MODE=inline or thread). With Celery workers the browser still gets the normal per-step
events, just not the token-by-token text. Each execution keeps at most STREAM_BUFFER_EVENTS events and closed channels are purged after
two minutes, so memory stays bounded.
"""
import threading
import time

from ..config import get_settings

_lock = threading.Lock()
_channels: dict[str, "_Channel"] = {}
PURGE_AFTER_SECONDS = 120


class _Channel:
    def __init__(self) -> None:
        self.events: list[dict] = []
        self.seq = 0
        self.closed_at: float | None = None


def _purge(now: float) -> None:
    for key in [k for k, c in _channels.items() if c.closed_at is not None and now - c.closed_at > PURGE_AFTER_SECONDS]:
        del _channels[key]


def publish(execution_id: str, kind: str, **data) -> None:
    now = time.monotonic()
    with _lock:
        ch = _channels.get(execution_id)
        if ch is None:
            _purge(now)
            ch = _channels[execution_id] = _Channel()
        ch.seq += 1
        ch.events.append({"seq": ch.seq, "type": kind, **data})
        overflow = len(ch.events) - get_settings().stream_buffer_events
        if overflow > 0:
            del ch.events[:overflow]


def read(execution_id: str, after_seq: int = 0) -> list[dict]:
    with _lock:
        ch = _channels.get(execution_id)
        return [e for e in ch.events if e["seq"] > after_seq] if ch else []


def close(execution_id: str) -> None:
    with _lock:
        ch = _channels.get(execution_id)
        if ch is not None:
            ch.closed_at = time.monotonic()


class Sink:
    """What the gateway writes to while a provider streams: `delta(text)` for each piece, `reset()` when a retry or fallback starts the text over."""

    def __init__(self, execution_id: str, step_key: str, role: str) -> None:
        self.execution_id, self.step_key, self.role = execution_id, step_key, role

    def delta(self, text: str) -> None:
        if text:
            publish(self.execution_id, "token", step=self.step_key, role=self.role, text=text)

    def reset(self) -> None:
        publish(self.execution_id, "reset", step=self.step_key)