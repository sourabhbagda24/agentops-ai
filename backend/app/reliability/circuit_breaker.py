"""Per-key circuit breaker (closed -> open -> half-open)."""
import threading
import time
from dataclasses import dataclass


@dataclass
class _State:
    failures: int = 0
    opened_at: float | None = None
    half_open_probe: bool = False


class CircuitOpenError(Exception):
    kind = "unavailable"


class CircuitBreaker:
    def __init__(self, failure_threshold: int = 5, reset_timeout: float = 30.0, clock=time.monotonic) -> None:
        self.failure_threshold = failure_threshold
        self.reset_timeout = reset_timeout
        self._clock = clock
        self._states: dict[str, _State] = {}
        self._lock = threading.Lock()

    def _state(self, key: str) -> _State:
        return self._states.setdefault(key, _State())

    def status(self, key: str) -> str:
        with self._lock:
            s = self._state(key)
            if s.opened_at is None:
                return "closed"
            if self._clock() - s.opened_at >= self.reset_timeout:
                return "half_open"
            return "open"

    def allow(self, key: str) -> bool:
        with self._lock:
            s = self._state(key)
            if s.opened_at is None:
                return True
            if self._clock() - s.opened_at >= self.reset_timeout and not s.half_open_probe:
                s.half_open_probe = True  # let exactly one probe through
                return True
            return False

    def success(self, key: str) -> None:
        with self._lock:
            self._states[key] = _State()

    def failure(self, key: str) -> None:
        with self._lock:
            s = self._state(key)
            s.failures += 1
            s.half_open_probe = False
            if s.failures >= self.failure_threshold or s.opened_at is not None:
                s.opened_at = self._clock()

    def reset(self) -> None:
        with self._lock:
            self._states.clear()


breaker = CircuitBreaker()
