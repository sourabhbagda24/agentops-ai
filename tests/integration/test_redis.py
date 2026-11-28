"""Redis-backed paths. Run with TEST_REDIS_URL=redis://localhost:6379/15 (uses a throwaway key prefix)."""
import os
import uuid

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("TEST_REDIS_URL"), reason="set TEST_REDIS_URL to run Redis integration tests")


@pytest.fixture()
def client():
    import redis
    c = redis.Redis.from_url(os.environ["TEST_REDIS_URL"], decode_responses=True)
    c.ping()
    yield c
    c.close()


def test_redis_limiter_shared_across_instances_and_blocks_after_limit(client):
    from app.reliability.ratelimit import RedisLimiter
    key = f"it-{uuid.uuid4().hex}"
    a, b = RedisLimiter(client), RedisLimiter(client)  # two "API replicas" sharing one budget
    results = [(a if i % 2 else b).hit(key, limit=5, window=60) for i in range(7)]
    assert [r.allowed for r in results] == [True] * 5 + [False] * 2
    assert results[-1].retry_after > 0
    other = a.hit(key + "-other", limit=5, window=60)
    assert other.allowed and other.remaining == 4


def test_redis_bucket_expires(client):
    from app.reliability.ratelimit import RedisLimiter
    key = f"it-{uuid.uuid4().hex}"
    RedisLimiter(client).hit(key, limit=1, window=2)
    keys = client.keys(f"rl:{key}:*")
    assert keys and 0 < client.ttl(keys[0]) <= 3
