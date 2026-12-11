"""Provider retry execution with full-jitter backoff and an overall deadline."""

import asyncio
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass

import httpx

from app.core.resilience.circuit_breaker import CircuitBreaker, CircuitState
from app.providers.base import (
    ChatRequest,
    ChatResult,
    Provider,
    ProviderError,
    ProviderStreamChunk,
)


@dataclass(frozen=True)
class ProviderExecution:
    result: ChatResult | None
    error: ProviderError | None
    attempts: int
    admitted: bool
    deadline_exceeded: bool = False
    timed_out: bool = False
    attempt_results: tuple[str, ...] = ()


@dataclass(frozen=True)
class StreamExecution:
    iterator: AsyncIterator[str | ProviderStreamChunk] | None
    first_chunk: str | ProviderStreamChunk | None
    error: ProviderError | None
    attempts: int
    admitted: bool
    deadline_exceeded: bool = False
    timed_out: bool = False
    attempt_results: tuple[str, ...] = ()


async def execute_with_retries(
    provider: Provider,
    request: ChatRequest,
    breaker: CircuitBreaker,
    *,
    max_attempts: int,
    backoff_base_seconds: float,
    backoff_cap_seconds: float,
    per_attempt_timeout_seconds: float,
    deadline: float,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    random_value: Callable[[], float] = random.random,
    clock: Callable[[], float] = time.monotonic,
) -> ProviderExecution:
    if not 1 <= max_attempts <= 2:
        raise ValueError("max_attempts must be one or two")
    if deadline - clock() <= 0:
        return ProviderExecution(
            None,
            ProviderError("Provider request timed out", retryable=True),
            0,
            True,
            deadline_exceeded=True,
        )
    if not breaker.acquire():
        return ProviderExecution(None, None, 0, False)

    attempts = 0
    attempt_results: list[str] = []
    try:
        while attempts < max_attempts:
            remaining = deadline - clock()
            if remaining <= 0:
                return ProviderExecution(
                    None,
                    ProviderError("Provider request timed out", retryable=True),
                    attempts,
                    True,
                    deadline_exceeded=True,
                    attempt_results=tuple(attempt_results),
                )

            attempts += 1
            failure: ProviderError | None = None
            timed_out = False
            try:
                result = await asyncio.wait_for(
                    provider.complete(request),
                    timeout=min(per_attempt_timeout_seconds, remaining),
                )
            except ProviderError as error:
                failure = error
                timed_out = error.status in (408, 504)
            except (TimeoutError, httpx.TimeoutException):
                failure = ProviderError("Provider request timed out", retryable=True)
                timed_out = True
            except (ConnectionError, OSError, httpx.NetworkError):
                failure = ProviderError("Provider connection failed", retryable=True)

            if failure is None:
                breaker.record_success()
                attempt_results.append("ok")
                return ProviderExecution(
                    result,
                    None,
                    attempts,
                    True,
                    attempt_results=tuple(attempt_results),
                )

            breaker.record_failure()
            attempt_results.append(
                "timeout"
                if timed_out
                else (
                    "retryable_error"
                    if is_retryable_provider_error(failure)
                    else "fatal_error"
                )
            )
            if not is_retryable_provider_error(failure):
                return ProviderExecution(
                    None,
                    failure,
                    attempts,
                    True,
                    timed_out=timed_out,
                    attempt_results=tuple(attempt_results),
                )
            if attempts >= max_attempts or breaker.state is CircuitState.OPEN:
                return ProviderExecution(
                    None,
                    failure,
                    attempts,
                    True,
                    timed_out=timed_out,
                    attempt_results=tuple(attempt_results),
                )

            remaining = deadline - clock()
            if remaining <= 0:
                return ProviderExecution(
                    None,
                    failure,
                    attempts,
                    True,
                    deadline_exceeded=True,
                    timed_out=timed_out,
                    attempt_results=tuple(attempt_results),
                )
            jitter = full_jitter_delay(
                base_seconds=backoff_base_seconds,
                cap_seconds=backoff_cap_seconds,
                attempt=attempts - 1,
                random_value=random_value,
            )
            delay = max(jitter, failure.retry_after or 0.0)
            if delay >= remaining:
                await sleep(remaining)
                return ProviderExecution(
                    None,
                    failure,
                    attempts,
                    True,
                    deadline_exceeded=True,
                    timed_out=timed_out,
                    attempt_results=tuple(attempt_results),
                )
            await sleep(delay)
            if clock() >= deadline:
                return ProviderExecution(
                    None,
                    failure,
                    attempts,
                    True,
                    deadline_exceeded=True,
                    timed_out=timed_out,
                    attempt_results=tuple(attempt_results),
                )

        return ProviderExecution(
            None,
            None,
            attempts,
            True,
            attempt_results=tuple(attempt_results),
        )
    except asyncio.CancelledError:
        breaker.abandon()
        raise


async def execute_stream_with_retries(
    provider: Provider,
    request: ChatRequest,
    breaker: CircuitBreaker,
    *,
    max_attempts: int,
    backoff_base_seconds: float,
    backoff_cap_seconds: float,
    per_attempt_timeout_seconds: float,
    deadline: float,
) -> StreamExecution:
    """Retry only while acquiring the first upstream stream chunk."""
    if not 1 <= max_attempts <= 2:
        raise ValueError("max_attempts must be one or two")
    if deadline - time.monotonic() <= 0:
        return StreamExecution(
            None,
            None,
            ProviderError("Provider request timed out", retryable=True, status=504),
            0,
            True,
            deadline_exceeded=True,
            timed_out=True,
        )
    if not breaker.acquire():
        return StreamExecution(None, None, None, 0, False)

    attempts = 0
    attempt_results: list[str] = []
    while attempts < max_attempts:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return StreamExecution(
                None,
                None,
                ProviderError("Provider request timed out", retryable=True, status=504),
                attempts,
                True,
                deadline_exceeded=True,
                timed_out=True,
                attempt_results=tuple(attempt_results),
            )

        attempts += 1
        iterator: AsyncIterator[str | ProviderStreamChunk] | None = None
        try:
            iterator = provider.stream(request)
            first_chunk = await asyncio.wait_for(
                anext(iterator),
                timeout=min(per_attempt_timeout_seconds, remaining),
            )
            attempt_results.append("ok")
            return StreamExecution(
                iterator,
                first_chunk,
                None,
                attempts,
                True,
                attempt_results=tuple(attempt_results),
            )
        except asyncio.CancelledError:
            breaker.abandon()
            raise
        except StopAsyncIteration:
            failure = ProviderError(
                "Provider returned an empty stream", retryable=True, status=502
            )
            timed_out = False
        except ProviderError as error:
            failure = error
            timed_out = error.status in (408, 504)
        except (TimeoutError, httpx.TimeoutException):
            failure = ProviderError("Provider stream timed out", retryable=True, status=504)
            timed_out = True
        except (ConnectionError, OSError, httpx.NetworkError):
            failure = ProviderError("Provider stream connection failed", retryable=True)
            timed_out = False
        except Exception:
            failure = ProviderError("Provider stream failed", retryable=True, status=502)
            timed_out = False

        if iterator is not None:
            closer = getattr(iterator, "aclose", None)
            if closer is not None:
                try:
                    await closer()
                except (RuntimeError, OSError, ProviderError):
                    pass

        breaker.record_failure()
        attempt_results.append(
            "timeout"
            if timed_out
            else (
                "retryable_error"
                if is_retryable_provider_error(failure)
                else "fatal_error"
            )
        )
        if not is_retryable_provider_error(failure):
            return StreamExecution(
                None,
                None,
                failure,
                attempts,
                True,
                timed_out=timed_out,
                attempt_results=tuple(attempt_results),
            )
        if attempts >= max_attempts or breaker.state is CircuitState.OPEN:
            return StreamExecution(
                None,
                None,
                failure,
                attempts,
                True,
                timed_out=timed_out,
                attempt_results=tuple(attempt_results),
            )

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return StreamExecution(
                None,
                None,
                failure,
                attempts,
                True,
                deadline_exceeded=True,
                timed_out=timed_out,
                attempt_results=tuple(attempt_results),
            )
        jitter = full_jitter_delay(
            base_seconds=backoff_base_seconds,
            cap_seconds=backoff_cap_seconds,
            attempt=attempts - 1,
        )
        delay = max(jitter, failure.retry_after or 0.0)
        if delay >= remaining:
            await asyncio.sleep(remaining)
            return StreamExecution(
                None,
                None,
                failure,
                attempts,
                True,
                deadline_exceeded=True,
                timed_out=timed_out,
                attempt_results=tuple(attempt_results),
            )
        await asyncio.sleep(delay)

    return StreamExecution(
        None,
        None,
        None,
        attempts,
        True,
        attempt_results=tuple(attempt_results),
    )


def is_retryable_provider_error(error: ProviderError) -> bool:
    return error.retryable and (
        error.status is None or error.status == 429 or error.status >= 500
    )


def full_jitter_delay(
    *,
    base_seconds: float,
    cap_seconds: float,
    attempt: int,
    random_value: Callable[[], float] = random.random,
) -> float:
    """Return one full-jitter delay for a zero-based retry number."""
    if base_seconds < 0 or cap_seconds <= 0 or attempt < 0:
        raise ValueError("Backoff settings and attempt number must be non-negative")
    ceiling = min(cap_seconds, base_seconds * (2**attempt))
    return min(1.0, max(0.0, random_value())) * ceiling
