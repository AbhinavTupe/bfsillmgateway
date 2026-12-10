"""Monthly USD spend tracking backed by Redis with process-local degradation."""

import logging
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.config import PRICE_TABLE

logger = logging.getLogger(__name__)
_SPEND_TTL_SECONDS = 40 * 24 * 60 * 60
_MICRO_USD = Decimal("1000000")
_ADD_SPEND_SCRIPT = """
local total = redis.call('INCRBY', KEYS[1], ARGV[1])
redis.call('EXPIRE', KEYS[1], ARGV[2])
return total
"""


def current_month_key(team_id: UUID, now: datetime | None = None) -> str:
    month = (now or datetime.now(UTC)).astimezone(UTC).strftime("%Y%m")
    return f"spend:{team_id}:{month}"


def estimate_cost(
    provider: str, model_alias: str, prompt_tokens: int, completion_tokens: int
) -> Decimal:
    """Estimate provider spend in USD using the configured per-1K-token rates."""
    prices = PRICE_TABLE.get((provider, model_alias))
    if prices is None:
        prices = PRICE_TABLE.get((provider, "default"))
    if prices is None:
        raise ValueError(f"No token pricing configured for provider {provider!r}")
    raw_cost = (
        Decimal(prompt_tokens) * prices[0] + Decimal(completion_tokens) * prices[1]
    ) / Decimal(1000)
    return raw_cost.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


class BudgetStore:
    """Track integer micro-USD per team and UTC calendar month."""

    def __init__(self, redis_client: Redis) -> None:
        self._redis = redis_client
        self._local_spend: dict[str, int] = {}

    async def get_spend(self, team_id: UUID) -> tuple[Decimal, bool]:
        key = current_month_key(team_id)
        try:
            value = await self._redis.get(key)
            return self._usd(int(value or 0)), False
        except (RedisError, OSError, TimeoutError):
            logger.warning("Budget Redis unavailable; using approximate local spend")
            return self._usd(self._local_spend.get(key, 0)), True

    async def add_spend(self, team_id: UUID, cost_usd: Decimal) -> tuple[Decimal, bool]:
        key = current_month_key(team_id)
        micro_usd = int((cost_usd * _MICRO_USD).to_integral_value(rounding=ROUND_HALF_UP))
        try:
            total = await self._redis.eval(
                _ADD_SPEND_SCRIPT, 1, key, micro_usd, _SPEND_TTL_SECONDS
            )
            return self._usd(int(total)), False
        except (RedisError, OSError, TimeoutError):
            logger.warning("Budget Redis unavailable; recording approximate local spend")
            total = self._local_spend.get(key, 0) + micro_usd
            self._local_spend[key] = total
            return self._usd(total), True

    @staticmethod
    def _usd(micro_usd: int) -> Decimal:
        return (Decimal(micro_usd) / _MICRO_USD).quantize(Decimal("0.000001"))
