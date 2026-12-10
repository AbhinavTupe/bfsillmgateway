"""Redis-backed per-team token bucket with a stricter process-local fallback."""

import asyncio
import logging
import math
import time
from dataclasses import dataclass
from uuid import UUID

from redis.asyncio import Redis
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)

_TOKEN_BUCKET_SCRIPT = """
local values = redis.call('HMGET', KEYS[1], 'tokens', 'updated_at')
local now = redis.call('TIME')
local timestamp = tonumber(now[1]) + tonumber(now[2]) / 1000000
local capacity = tonumber(ARGV[1])
local refill = tonumber(ARGV[2])
local consume = tonumber(ARGV[3])
local tokens = tonumber(values[1]) or capacity
local updated_at = tonumber(values[2]) or timestamp
tokens = math.min(capacity, tokens + math.max(0, timestamp - updated_at) * refill)
local allowed = 0
local retry_after = 0
if consume == 0 then
    allowed = 1
elseif tokens >= 1 then
    tokens = tokens - 1
    allowed = 1
else
    retry_after = (1 - tokens) / refill
end
redis.call('HSET', KEYS[1], 'tokens', tokens, 'updated_at', timestamp)
return {allowed, math.floor(tokens), retry_after}
"""


@dataclass(frozen=True, slots=True)
class LimitDecision:
    allowed: bool
    remaining: int
    retry_after: float
    degraded: bool = False


@dataclass(slots=True)
class _Bucket:
    tokens: float
    updated_at: float


class TokenBucketLimiter:
    """Share rate state through Redis, degrading to a stricter in-memory bucket."""

    def __init__(self, redis_client: Redis, *, fallback_factor: float = 0.5) -> None:
        if not 0 < fallback_factor < 1:
            raise ValueError("fallback_factor must be greater than 0 and less than 1")
        self._redis = redis_client
        self._fallback_factor = fallback_factor
        self._buckets: dict[str, _Bucket] = {}
        self._lock = asyncio.Lock()

    async def check(self, team_id: UUID, rpm: int, burst: int) -> LimitDecision:
        key = f"rl:{{{team_id}}}"
        try:
            allowed, remaining, retry_after = await self._redis.eval(
                _TOKEN_BUCKET_SCRIPT, 1, key, burst, rpm / 60, 1
            )
            return LimitDecision(
                allowed=bool(int(allowed)),
                remaining=int(remaining),
                retry_after=float(retry_after),
            )
        except (RedisError, OSError, TimeoutError):
            logger.warning("Rate limiter Redis unavailable; using stricter local limit")
            return await self._check_local(team_id, rpm, burst)

    async def bucket_level(self, team_id: UUID, rpm: int, burst: int) -> int:
        key = f"rl:{{{team_id}}}"
        try:
            _, remaining, _ = await self._redis.eval(
                _TOKEN_BUCKET_SCRIPT, 1, key, burst, rpm / 60, 0
            )
            return int(remaining)
        except (RedisError, OSError, TimeoutError):
            logger.warning("Rate limiter Redis unavailable; reading local bucket level")
            async with self._lock:
                now = time.monotonic()
                bucket = self._buckets.get(str(team_id))
                if bucket is None:
                    return max(1, min(burst, math.floor(burst * self._fallback_factor)))
                local_burst = max(1, min(burst, math.floor(burst * self._fallback_factor)))
                refill = max(1.0, rpm * self._fallback_factor) / 60
                tokens = min(
                    local_burst,
                    bucket.tokens + max(0, now - bucket.updated_at) * refill,
                )
                bucket.tokens = tokens
                bucket.updated_at = now
                return math.floor(tokens)

    async def _check_local(self, team_id: UUID, rpm: int, burst: int) -> LimitDecision:
        local_rpm = max(1.0, rpm * self._fallback_factor)
        local_burst = max(1, min(burst, math.floor(burst * self._fallback_factor)))
        refill = local_rpm / 60
        async with self._lock:
            now = time.monotonic()
            bucket = self._buckets.get(str(team_id))
            if bucket is None:
                bucket = _Bucket(tokens=float(local_burst), updated_at=now)
                self._buckets[str(team_id)] = bucket
            else:
                bucket.tokens = min(
                    local_burst,
                    bucket.tokens + max(0, now - bucket.updated_at) * refill,
                )
                bucket.updated_at = now
            if bucket.tokens >= 1:
                bucket.tokens -= 1
                return LimitDecision(True, math.floor(bucket.tokens), 0, degraded=True)
            retry_after = (1 - bucket.tokens) / refill
            return LimitDecision(
                False,
                0,
                retry_after,
                degraded=True,
            )
