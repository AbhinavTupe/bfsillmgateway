"""Redis-backed integration tests for atomic team token buckets."""

import asyncio
from uuid import uuid4

import pytest
from redis.asyncio import Redis

from app.config import get_settings
from app.core.ratelimit import TokenBucketLimiter

pytestmark = pytest.mark.integration


async def test_redis_bucket_is_atomic_and_team_scoped() -> None:
    redis = Redis.from_url(get_settings().redis_url, decode_responses=True)
    team_a = uuid4()
    team_b = uuid4()
    key_a = f"rl:{{{team_a}}}"
    key_b = f"rl:{{{team_b}}}"
    limiter = TokenBucketLimiter(redis)
    try:
        await redis.delete(key_a, key_b)
        decisions = await asyncio.gather(
            *(limiter.check(team_a, rpm=1, burst=5) for _ in range(40))
        )
        assert sum(decision.allowed for decision in decisions) == 5
        assert (await limiter.check(team_b, rpm=1, burst=1)).allowed
    finally:
        await redis.delete(key_a, key_b)
        await redis.aclose()
