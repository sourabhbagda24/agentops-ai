"""Retry helper for transient PostgreSQL concurrency failures (deadlock, serialization failure).

Only these SQLSTATEs are retried: 40P01 (deadlock_detected), 40001 (serialization_failure). Everything else propagates,
because blindly retrying other errors can repeat side effects. The callable must be safe to re-run from scratch
(it gets a fresh transaction each attempt).
"""
import random
import time
from collections.abc import Callable
from typing import TypeVar

from sqlalchemy.exc import DBAPIError

T = TypeVar("T")
RETRYABLE_SQLSTATES = {"40P01", "40001"}


def is_retryable(exc: BaseException) -> bool:
    if not isinstance(exc, DBAPIError):
        return False
    orig = exc.orig
    return (getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)) in RETRYABLE_SQLSTATES


def run_with_retry(fn: Callable[[], T], attempts: int = 4, base_delay: float = 0.05, sleep: Callable[[float], None] = time.sleep) -> T:
    attempts = max(1, min(attempts, 8))
    for n in range(1, attempts + 1):
        try:
            return fn()
        except DBAPIError as exc:
            if not is_retryable(exc) or n == attempts:
                raise
            sleep(base_delay * (2 ** (n - 1)) * (0.5 + random.random()))  # noqa: S311 - jitter only
    raise AssertionError("unreachable")
