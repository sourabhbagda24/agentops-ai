"""Sliding-window rate limiting. In-memory by default; Redis-backed when REDIS_URL is set."""
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass

from ..config import get_settings


@dataclass
class LimitResult:
    allowed: bool
    remaining: int
    retry_after: int


class MemoryLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, window: int = 60) -> LimitResult:
        now = time.monotonic()
        with self._lock:
            q = self._hits[key]
            while q and now - q[0] >= window:
                q.popleft()
            if len(q) >= limit:
                return LimitResult(False, 0, max(1, int(window - (now - q[0]))))
            q.append(now)
            return LimitResult(True, limit - len(q), 0)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


class RedisLimiter:
    def __init__(self, client) -> None:
        self.client = client

    def hit(self, key: str, limit: int, window: int = 60) -> LimitResult:
        bucket = f"rl:{key}:{int(time.time() // window)}"
        pipe = self.client.pipeline()
        pipe.incr(bucket)
        pipe.expire(bucket, window + 1)
        count, _ = pipe.execute()
        if count > limit:
            return LimitResult(False, 0, window - int(time.time() % window))
        return LimitResult(True, limit - int(count), 0)


_limiter: MemoryLimiter | RedisLimiter | None = None


def get_limiter() -> MemoryLimiter | RedisLimiter:
    global _limiter
    if _limiter is None:
        url = get_settings().redis_url
        if url:
            import redis

            _limiter = RedisLimiter(redis.Redis.from_url(url))
        else:
            _limiter = MemoryLimiter()
    return _limiter


def set_limiter(limiter) -> None:
    global _limiter
    _limiter = limiter
