"""Unit tests for per-team token buckets and monthly spend."""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from redis.exceptions import RedisError

from app.core.ratelimit import BudgetStore, TokenBucketLimiter, estimate_cost
from app.core.ratelimit.budget import current_month_key


class FakeRedis:
    def __init__(self) -> None:
        self.now = 1_000.0
        self.buckets: dict[str, tuple[float, float]] = {}
        self.values: dict[str, int] = {}
        self.expirations: dict[str, int] = {}
        self.lock = asyncio.Lock()
        self.failed = False

    async def eval(self, script: str, _numkeys: int, key: str, *args):
        if self.failed:
            raise RedisError("unavailable")
        async with self.lock:
            if "INCRBY" in script:
                self.values[key] = self.values.get(key, 0) + int(args[0])
                self.expirations[key] = int(args[1])
                return self.values[key]

            capacity = float(args[0])
            refill = float(args[1])
            tokens, updated_at = self.buckets.get(key, (capacity, self.now))
            tokens = min(capacity, tokens + max(0, self.now - updated_at) * refill)
            self.buckets[key] = (tokens, self.now)
            if int(args[2]):
                if tokens >= 1:
                    tokens -= 1
                    allowed = 1
                    retry_after = 0
                else:
                    allowed = 0
                    retry_after = (1 - tokens) / refill
                self.buckets[key] = (tokens, self.now)
                return [allowed, int(tokens), retry_after]
            return [1, int(tokens), 0]

    async def get(self, key: str) -> int | None:
        if self.failed:
            raise RedisError("unavailable")
        return self.values.get(key)


async def test_token_bucket_refill_and_team_isolation() -> None:
    redis = FakeRedis()
    limiter = TokenBucketLimiter(redis)
    team_a = uuid4()
    team_b = uuid4()

    first = await limiter.check(team_a, rpm=2, burst=2)
    second = await limiter.check(team_a, rpm=2, burst=2)
    assert first.allowed
    assert second.allowed
    assert first.remaining == 1
    assert second.remaining == first.remaining - 1
    rejected = await limiter.check(team_a, rpm=2, burst=2)
    assert not rejected.allowed
    assert rejected.remaining == 0
    assert 0 <= rejected.remaining <= 2
    assert rejected.retry_after == pytest.approx(30)
    assert (await limiter.check(team_b, rpm=2, burst=2)).allowed
    assert await limiter.bucket_level(team_b, rpm=2, burst=2) == 1

    redis.now += 30
    refilled = await limiter.check(team_a, rpm=2, burst=2)
    assert refilled.allowed
    assert refilled.remaining == 0
    assert 0 <= refilled.remaining <= 2


async def test_concurrent_requests_never_exceed_burst() -> None:
    limiter = TokenBucketLimiter(FakeRedis())
    team_id = uuid4()
    decisions = await asyncio.gather(
        *(limiter.check(team_id, rpm=60, burst=7) for _ in range(40))
    )
    assert sum(decision.allowed for decision in decisions) == 7


async def test_redis_failure_uses_stricter_degraded_bucket() -> None:
    redis = FakeRedis()
    redis.failed = True
    limiter = TokenBucketLimiter(redis, fallback_factor=0.5)
    team_id = uuid4()

    decisions = [await limiter.check(team_id, rpm=4, burst=4) for _ in range(3)]
    assert [decision.allowed for decision in decisions] == [True, True, False]
    assert all(decision.degraded for decision in decisions)
    assert [decision.remaining for decision in decisions] == [1, 0, 0]
    assert all(0 <= decision.remaining <= 4 for decision in decisions)
    assert decisions[-1].retry_after == pytest.approx(30, abs=0.1)


async def test_monthly_spend_cost_and_utc_rollover() -> None:
    redis = FakeRedis()
    store = BudgetStore(redis)
    team_id = uuid4()

    spend, degraded = await store.get_spend(team_id)
    assert spend == Decimal("0.000000")
    assert not degraded
    added, degraded = await store.add_spend(team_id, Decimal("0.000003"))
    assert added == Decimal("0.000003")
    assert not degraded
    assert (await store.get_spend(team_id))[0] == Decimal("0.000003")
    assert redis.expirations[current_month_key(team_id)] == 40 * 24 * 60 * 60

    dec_month = datetime(2026, 12, 1, tzinfo=UTC)
    jan_month = datetime(2027, 1, 1, tzinfo=UTC)
    assert current_month_key(team_id, dec_month) != current_month_key(team_id, jan_month)
    assert estimate_cost("mock-cloud", "default", 1, 1) == Decimal("0.000300")
    assert estimate_cost("openai", "unlisted", 1000, 1000) == Decimal("0.040000")
    assert estimate_cost("ollama", "default", 1000, 1000) == Decimal("0.000000")
    assert estimate_cost("ollama", "unlisted", 1000, 1000) == Decimal("0.040000")


async def test_budget_store_uses_local_spend_when_redis_is_down() -> None:
    redis = FakeRedis()
    store = BudgetStore(redis)
    team_id = uuid4()
    redis.failed = True

    spend, degraded = await store.add_spend(team_id, Decimal("0.000005"))
    assert spend == Decimal("0.000005")
    assert degraded
    spend, degraded = await store.get_spend(team_id)
    assert spend == Decimal("0.000005")
    assert degraded
