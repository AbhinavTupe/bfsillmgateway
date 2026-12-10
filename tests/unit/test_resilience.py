"""Unit tests for provider retries and circuit-breaker transitions."""

import random
import threading
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor

from app.core.resilience import (
    CircuitBreaker,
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
