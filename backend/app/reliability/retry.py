"""Bounded retry with exponential backoff + jitter. Never unlimited: attempts are hard-capped."""
import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TypeVar

from ..config import get_settings

T = TypeVar("T")


@dataclass
class RetryPolicy:
    max_attempts: int = 3  # total attempts including the first
    base_delay: float = field(default_factory=lambda: get_settings().retry_base_delay)
    max_delay: float = 8.0
    jitter: float = 0.2
    sleep: Callable[[float], None] = field(default=time.sleep, repr=False)

    def __post_init__(self) -> None:
        cap = get_settings().max_retry_cap + 1
        self.max_attempts = max(1, min(self.max_attempts, cap))

    def delay(self, attempt: int) -> float:
        raw = min(self.max_delay, self.base_delay * (2 ** (attempt - 1)))
        return max(0.0, raw * (1 + random.uniform(-self.jitter, self.jitter)))


def call_with_retry(fn: Callable[[int], T], policy: RetryPolicy, is_retryable: Callable[[BaseException], bool],
                    on_error: Callable[[int, BaseException], None] | None = None) -> T:
    last: BaseException | None = None
    for attempt in range(1, policy.max_attempts + 1):
        try:
            return fn(attempt)
        except Exception as exc:  # noqa: BLE001
            last = exc
            if on_error:
                on_error(attempt, exc)
            if attempt >= policy.max_attempts or not is_retryable(exc):
                break
            policy.sleep(policy.delay(attempt))
    assert last is not None
    raise last
