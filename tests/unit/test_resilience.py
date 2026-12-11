"""Unit tests for provider retries and circuit-breaker transitions."""

import random
import threading
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.core.resilience import (
    CircuitBreaker,
    CircuitBreakerRegistry,
    CircuitState,
    execute_with_retries,
    full_jitter_delay,
)
from app.core.resilience.retry import ProviderExecution
from app.providers.base import ChatRequest, ChatResult, ProviderError


class FakeClock:
    def __init__(self) -> None:
        self.value = 0.0
        self.delays: list[float] = []

    def now(self) -> float:
        return self.value

    async def sleep(self, delay: float) -> None:
        self.delays.append(delay)
        self.value += delay


class SequenceProvider:
    name = "mock-sequence"
    is_local = True
    approved = False
    enabled = True

    def __init__(
        self,
        failures: int,
        *,
        error_status: int = 503,
        retryable: bool | None = None,
        retry_after: float | None = None,
    ) -> None:
        self.failures = failures
        self.error_status = error_status
        self.retryable = retryable
        self.retry_after = retry_after
        self.calls = 0

    async def complete(self, _request: ChatRequest) -> ChatResult:
        self.calls += 1
        if self.failures:
            self.failures -= 1
            raise ProviderError(
                "provider failed",
                retryable=(
                    self.error_status >= 500 or self.error_status == 429
                    if self.retryable is None
                    else self.retryable
                ),
                status=self.error_status,
                retry_after=self.retry_after,
            )
        return ChatResult("ok", 1, 1, "stop", self.name)

    def stream(self, _request: ChatRequest) -> AsyncIterator[str]:
        raise NotImplementedError

    async def healthy(self) -> bool:
        return True


def _request() -> ChatRequest:
    return ChatRequest([], "default", None, None, False, "request")


def _breaker(clock: FakeClock, threshold: int = 5) -> CircuitBreaker:
    return CircuitBreaker(
        failure_threshold=threshold,
        cooldown_seconds=5,
        clock=clock.now,
    )


def _rate_breaker(
    clock: FakeClock,
    *,
    window_seconds: int = 10,
    min_requests: int = 4,
    failure_rate_threshold: float = 0.5,
    failure_threshold: int = 100,
) -> CircuitBreaker:
    return CircuitBreaker(
        failure_threshold=failure_threshold,
        cooldown_seconds=5,
        window_seconds=window_seconds,
        min_requests=min_requests,
        failure_rate_threshold=failure_rate_threshold,
        clock=clock.now,
    )


async def test_retry_succeeds_on_second_attempt_with_full_jitter() -> None:
    clock = FakeClock()
    provider = SequenceProvider(failures=1)

    result = await execute_with_retries(
        provider,
        _request(),
        _breaker(clock),
        max_attempts=2,
        backoff_base_seconds=0.2,
        backoff_cap_seconds=1,
        per_attempt_timeout_seconds=1,
        deadline=10,
        sleep=clock.sleep,
        random_value=lambda: 0.5,
        clock=clock.now,
    )

    assert result.result is not None
    assert result.attempts == 2
    assert provider.calls == 2
    assert clock.delays == [0.1]


async def test_non_retryable_provider_error_is_attempted_once() -> None:
    clock = FakeClock()
    provider = SequenceProvider(failures=1, error_status=400, retryable=True)

    result = await execute_with_retries(
        provider,
        _request(),
        _breaker(clock),
        max_attempts=2,
        backoff_base_seconds=0.2,
        backoff_cap_seconds=1,
        per_attempt_timeout_seconds=1,
        deadline=10,
        sleep=clock.sleep,
        clock=clock.now,
    )

    assert result.error is not None
    assert result.error.status == 400
    assert result.attempts == 1
    assert clock.delays == []


async def test_retry_after_overrides_full_jitter_when_larger() -> None:
    clock = FakeClock()
    provider = SequenceProvider(failures=1, retry_after=0.25)

    result = await execute_with_retries(
        provider,
        _request(),
        _breaker(clock),
        max_attempts=2,
        backoff_base_seconds=0.2,
        backoff_cap_seconds=1,
        per_attempt_timeout_seconds=1,
        deadline=10,
        sleep=clock.sleep,
        random_value=lambda: 0.5,
        clock=clock.now,
    )

    assert result.result is not None
    assert clock.delays == [0.25]


async def test_connection_error_is_normalized_and_retried() -> None:
    clock = FakeClock()
    provider = SequenceProvider(failures=0)
    calls = 0

    async def fail_once(_request: ChatRequest) -> ChatResult:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ConnectionError
        return ChatResult("ok", 1, 1, "stop", provider.name)

    provider.complete = fail_once
    result = await execute_with_retries(
        provider,
        _request(),
        _breaker(clock),
        max_attempts=2,
        backoff_base_seconds=0,
        backoff_cap_seconds=1,
        per_attempt_timeout_seconds=1,
        deadline=10,
        sleep=clock.sleep,
        clock=clock.now,
    )

    assert result.result is not None
    assert result.attempts == 2
    assert calls == 2


async def test_backoff_grows_until_capped_with_full_jitter_bounds() -> None:
    rng = random.Random(42)
    samples = [
        full_jitter_delay(
            base_seconds=0.2,
            cap_seconds=0.3,
            attempt=attempt,
            random_value=rng.random,
        )
        for attempt in range(3)
    ]
    delays = [
        full_jitter_delay(
            base_seconds=0.2,
            cap_seconds=0.3,
            attempt=attempt,
            random_value=lambda: 1.0,
        )
        for attempt in range(3)
    ]

    assert [round(sample, 12) for sample in samples] == [
        0.127885359692,
        0.007503226567,
        0.082508795511,
    ]
    assert all(0 <= delay <= cap for delay, cap in zip(samples, [0.2, 0.3, 0.3]))
    assert delays == [0.2, 0.3, 0.3]
    assert all(0 <= delay <= 0.3 for delay in delays)


async def test_overall_deadline_uses_injected_clock_and_sleep() -> None:
    clock = FakeClock()
    provider = SequenceProvider(failures=2)

    result = await execute_with_retries(
        provider,
        _request(),
        _breaker(clock),
        max_attempts=2,
        backoff_base_seconds=0.2,
        backoff_cap_seconds=1,
        per_attempt_timeout_seconds=1,
        deadline=0.1,
        sleep=clock.sleep,
        random_value=lambda: 0.5,
        clock=clock.now,
    )

    assert result.deadline_exceeded
    assert result.attempts == 1
    assert clock.delays == [0.1]


async def test_breaker_counts_failed_attempts_not_requests_or_skipped_calls() -> None:
    clock = FakeClock()
    breaker = _breaker(clock, threshold=3)
    provider = SequenceProvider(failures=10)

    async def execute() -> ProviderExecution:
        return await execute_with_retries(
            provider,
            _request(),
            breaker,
            max_attempts=2,
            backoff_base_seconds=0,
            backoff_cap_seconds=1,
            per_attempt_timeout_seconds=1,
            deadline=10,
            sleep=clock.sleep,
            clock=clock.now,
        )

    first_request = await execute()
    second_request = await execute()
    skipped_request = await execute()

    assert first_request.attempts == 2
    assert first_request.admitted
    assert second_request.attempts == 1
    assert second_request.admitted
    assert breaker.state is CircuitState.OPEN
    assert skipped_request.attempts == 0
    assert not skipped_request.admitted
    assert provider.calls == 3


def test_breaker_opens_and_allows_only_one_concurrent_half_open_probe() -> None:
    now = [0.0]
    breaker = CircuitBreaker(
        failure_threshold=2,
        cooldown_seconds=5,
        clock=lambda: now[0],
    )
    breaker.record_failure()
    breaker.record_failure()
    assert breaker.state is CircuitState.OPEN
    assert not breaker.acquire()

    now[0] = 5
    assert breaker.state is CircuitState.HALF_OPEN
    barrier = threading.Barrier(8)

    def acquire_probe(_index: int) -> bool:
        barrier.wait()
        return breaker.acquire()

    with ThreadPoolExecutor(max_workers=8) as executor:
        admitted = list(executor.map(acquire_probe, range(8)))
    assert sum(admitted) == 1

    breaker.record_failure()
    assert breaker.state is CircuitState.OPEN
    now[0] = 10
    assert breaker.acquire()
    breaker.record_success()
    assert breaker.state is CircuitState.CLOSED


def test_rate_rule_opens_at_exact_minimum_and_threshold() -> None:
    clock = FakeClock()
    breaker = _rate_breaker(clock, min_requests=4, failure_rate_threshold=0.5)

    breaker.record_failure()
    breaker.record_failure()
    breaker.record_success()
    assert breaker.state is CircuitState.CLOSED

    breaker.record_success()

    assert breaker.state is CircuitState.OPEN
    assert breaker._window_attempts == 4
    assert breaker._window_failures == 2


def test_rate_rule_does_not_open_below_minimum_requests() -> None:
    breaker = _rate_breaker(FakeClock(), min_requests=4)

    for _ in range(3):
        breaker.record_failure()

    assert breaker.state is CircuitState.CLOSED
    assert breaker._window_attempts == 3


def test_old_one_second_buckets_expire_from_rolling_window() -> None:
    clock = FakeClock()
    breaker = _rate_breaker(
        clock,
        window_seconds=3,
        min_requests=4,
        failure_rate_threshold=0.75,
    )
    breaker.record_failure()
    breaker.record_failure()

    clock.value = 3
    breaker.record_failure()
    breaker.record_failure()
    assert breaker.state is CircuitState.CLOSED
    assert breaker._window_attempts == 2

    breaker.record_failure()
    breaker.record_failure()

    assert breaker.state is CircuitState.OPEN
    assert breaker._window_attempts == 4


def test_successes_dilute_the_rolling_failure_rate() -> None:
    breaker = _rate_breaker(
        FakeClock(),
        min_requests=4,
        failure_rate_threshold=0.6,
    )
    breaker.record_failure()
    breaker.record_failure()
    for _ in range(3):
        breaker.record_success()
    assert breaker.state is CircuitState.CLOSED
    assert breaker._window_failures / breaker._window_attempts == 0.4

    for _ in range(3):
        breaker.record_failure()

    assert breaker.state is CircuitState.OPEN


def test_consecutive_failure_rule_still_opens_before_rate_minimum() -> None:
    breaker = _rate_breaker(
        FakeClock(),
        min_requests=20,
        failure_rate_threshold=0.5,
        failure_threshold=2,
    )

    breaker.record_failure()
    assert breaker.state is CircuitState.CLOSED
    breaker.record_failure()

    assert breaker.state is CircuitState.OPEN


def test_zero_failure_rate_disables_the_rolling_rule() -> None:
    breaker = _rate_breaker(
        FakeClock(),
        min_requests=1,
        failure_rate_threshold=0,
        failure_threshold=100,
    )

    for _ in range(20):
        breaker.record_failure()

    assert breaker.state is CircuitState.CLOSED


def test_calls_skipped_while_open_do_not_count_as_attempts() -> None:
    breaker = _rate_breaker(
        FakeClock(),
        min_requests=1,
        failure_rate_threshold=0.5,
        failure_threshold=1,
    )

    breaker.record_failure()
    assert breaker.state is CircuitState.OPEN
    assert not breaker.acquire()

    assert breaker._window_attempts == 1
    assert breaker._window_failures == 1


def test_half_open_probe_success_clears_the_rolling_window() -> None:
    clock = FakeClock()
    breaker = _rate_breaker(clock, min_requests=2, failure_rate_threshold=0.5)
    breaker.record_failure()
    breaker.record_failure()
    assert breaker.state is CircuitState.OPEN

    clock.value = 5
    assert breaker.acquire()
    breaker.record_success()

    assert breaker.state is CircuitState.CLOSED
    assert not breaker._failure_buckets
    assert breaker._window_attempts == 0
    assert breaker._window_failures == 0


def test_half_open_probe_failure_reopens_and_restarts_cooldown() -> None:
    clock = FakeClock()
    breaker = _rate_breaker(clock, min_requests=2, failure_rate_threshold=0.5)
    breaker.record_failure()
    breaker.record_failure()

    clock.value = 5
    assert breaker.acquire()
    breaker.record_failure()
    assert breaker.state is CircuitState.OPEN
    assert breaker._window_attempts == 3
    assert breaker._window_failures == 3

    clock.value = 9.99
    assert not breaker.acquire()
    clock.value = 10
    assert breaker.acquire()


def test_rolling_window_updates_are_thread_safe() -> None:
    breaker = _rate_breaker(
        FakeClock(),
        min_requests=1,
        failure_rate_threshold=1,
        failure_threshold=2000,
    )
    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(lambda _: breaker.record_success(), range(1000)))

    assert breaker.state is CircuitState.CLOSED
    assert breaker._window_attempts == 1000
    assert breaker._window_failures == 0
    assert len(breaker._failure_buckets) == 1


def test_rolling_window_memory_is_bounded_after_long_run() -> None:
    clock = FakeClock()
    breaker = _rate_breaker(
        clock,
        window_seconds=5,
        min_requests=100_000,
        failure_rate_threshold=1,
        failure_threshold=100_000,
    )

    for _ in range(10_000):
        clock.value += 0.1
        breaker.record_success()

    assert len(breaker._failure_buckets) <= breaker.window_seconds
    assert 0 < breaker._window_attempts <= 52
    assert breaker._window_attempts == sum(bucket[1] for bucket in breaker._failure_buckets)


def test_registry_passes_rolling_rule_settings_to_breakers() -> None:
    registry = CircuitBreakerRegistry(
        failure_threshold=7,
        cooldown_seconds=8,
        window_seconds=9,
        min_requests=10,
        failure_rate_threshold=0.25,
    )

    breaker = registry.get("mock-test")

    assert breaker.window_seconds == 9
    assert breaker.min_requests == 10
    assert breaker.failure_rate_threshold == 0.25


def test_breaker_settings_have_validated_defaults_and_rate_bounds(monkeypatch) -> None:
    monkeypatch.delenv("BREAKER_WINDOW_SECONDS", raising=False)
    monkeypatch.delenv("BREAKER_MIN_REQUESTS", raising=False)
    monkeypatch.delenv("BREAKER_FAILURE_RATE", raising=False)
    settings = Settings(_env_file=None)
    assert settings.breaker_window_seconds == 30
    assert settings.breaker_min_requests == 20
    assert settings.breaker_failure_rate == 0.5
    assert Settings(_env_file=None, breaker_failure_rate=0).breaker_failure_rate == 0
    assert Settings(_env_file=None, breaker_failure_rate=1).breaker_failure_rate == 1
    with pytest.raises(ValidationError):
        Settings(_env_file=None, breaker_failure_rate=1.01)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, breaker_window_seconds=0)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, breaker_min_requests=0)


def test_breaker_settings_read_environment_variables(monkeypatch) -> None:
    monkeypatch.setenv("BREAKER_WINDOW_SECONDS", "45")
    monkeypatch.setenv("BREAKER_MIN_REQUESTS", "25")
    monkeypatch.setenv("BREAKER_FAILURE_RATE", "0.75")

    settings = Settings(_env_file=None)

    assert settings.breaker_window_seconds == 45
    assert settings.breaker_min_requests == 25
    assert settings.breaker_failure_rate == 0.75
