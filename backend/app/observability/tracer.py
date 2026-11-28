"""Per-execution tracer: persists spans (waterfall) and mirrors them to OpenTelemetry when enabled."""
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from time import perf_counter

from ..database import db_lock, session_scope
from ..guardrails.redaction import redact_obj
from ..models import new_id
from ..models_platform import Span
from .otel import get_otel_tracer


@dataclass
class SpanHandle:
    id: str
    name: str
    kind: str
    attributes: dict = field(default_factory=dict)
    status: str = "ok"
    otel: object | None = None

    def set(self, **attrs) -> None:
        self.attributes.update(attrs)
        if self.otel is not None:
            for k, v in attrs.items():
                if isinstance(v, (str, int, float, bool)):
                    self.otel.set_attribute(k, v)

    def fail(self, message: str) -> None:
        self.status = "error"
        self.attributes["error"] = message[:300]


class Tracer:
    def __init__(self, org_id: str, trace_id: str, execution_id: str | None) -> None:
        self.org_id, self.trace_id, self.execution_id = org_id, trace_id, execution_id
        self._handles: dict[str, SpanHandle] = {}
        self._lock = threading.Lock()

    @contextmanager
    def span(self, name: str, kind: str, parent: "SpanHandle | str | None" = None, **attrs):
        handle = SpanHandle(new_id(), name, kind, dict(attrs))
        parent_id = parent.id if isinstance(parent, SpanHandle) else parent
        otel_tracer = get_otel_tracer()
        otel_cm = None
        if otel_tracer is not None:
            from opentelemetry import trace as ot

            parent_handle = parent if isinstance(parent, SpanHandle) else self._handles.get(parent_id or "")
            ctx = ot.set_span_in_context(parent_handle.otel) if parent_handle and parent_handle.otel else None
            otel_cm = otel_tracer.start_as_current_span(name, context=ctx, attributes={"agentops.kind": kind, "agentops.trace_id": self.trace_id})
            handle.otel = otel_cm.__enter__()
        with self._lock:
            self._handles[handle.id] = handle
        started_at, t0 = datetime.now(UTC), perf_counter()
        try:
            yield handle
        except BaseException as exc:
            handle.fail(f"{type(exc).__name__}: {exc}")
            raise
        finally:
            duration = (perf_counter() - t0) * 1000
            with db_lock, session_scope(self.org_id) as db:
                db.add(Span(id=handle.id, organization_id=self.org_id, execution_id=self.execution_id, trace_id=self.trace_id,
                            parent_id=parent_id, name=name, kind=kind, start_time=started_at, end_time=datetime.now(UTC),
                            duration_ms=round(duration, 3), status=handle.status, attributes=redact_obj(handle.attributes)))
            if otel_cm is not None:
                if handle.status == "error" and handle.otel is not None:
                    from opentelemetry.trace import Status, StatusCode

                    handle.otel.set_status(Status(StatusCode.ERROR))
                otel_cm.__exit__(None, None, None)
