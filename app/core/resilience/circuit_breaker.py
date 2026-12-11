"""Per-provider in-memory circuit breakers."""

import logging
import threading
import time
from collections.abc import Callable, Iterable
from enum import StrEnum

from app.providers.base import Provider

logger = logging.getLogger(__name__)


class CircuitState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreaker:
    def __init__(
        self,
        *,
        failure_threshold: int,
        cooldown_seconds: float,
        clock: Callable[[], float] = time.monotonic,
        provider_name: str = "unknown",
        on_state_change: Callable[[str, CircuitState], None] | None = None,
    ) -> None:
        if failure_threshold < 1 or cooldown_seconds <= 0:
            raise ValueError("Circuit-breaker settings must be positive")
        self.failure_threshold = failure_threshold
        self.cooldown_seconds = cooldown_seconds
        self._clock = clock
        self._provider_name = provider_name
        self._on_state_change = on_state_change
        self._lock = threading.Lock()
        self._state = CircuitState.CLOSED
        self._consecutive_failures = 0
        self._opened_at: float | None = None
        self._active_probes = 0

    @property
    def state(self) -> CircuitState:
        with self._lock:
            self._refresh_state()
            return self._state

    def acquire(self) -> bool:
        """Admit a provider call, reserving the sole half-open probe."""
        with self._lock:
            self._refresh_state()
            if self._state is CircuitState.OPEN:
                return False
            if self._state is CircuitState.HALF_OPEN:
                if self._active_probes >= 1:
                    return False
                self._active_probes += 1
            return True

    def record_success(self) -> None:
        with self._lock:
            previous = self._state
            self._state = CircuitState.CLOSED
            self._consecutive_failures = 0
            self._opened_at = None
            self._active_probes = 0
            self._log_transition(previous, self._state)

    def record_failure(self) -> None:
        with self._lock:
            self._refresh_state()
            if self._state is CircuitState.HALF_OPEN:
                self._open()
                return
            if self._state is CircuitState.CLOSED:
                self._consecutive_failures += 1
                if self._consecutive_failures >= self.failure_threshold:
                    self._open()

    def abandon(self) -> None:
        """Release a half-open probe if its task is cancelled."""
        with self._lock:
            if self._state is CircuitState.HALF_OPEN and self._active_probes:
                self._active_probes -= 1

    def reset(self) -> None:
        """Return the breaker to its initial state for guarded development controls."""
        with self._lock:
            previous = self._state
            self._state = CircuitState.CLOSED
            self._consecutive_failures = 0
            self._opened_at = None
            self._active_probes = 0
            self._log_transition(previous, self._state)

    def _refresh_state(self) -> None:
        if (
            self._state is CircuitState.OPEN
            and self._opened_at is not None
            and self._clock() - self._opened_at >= self.cooldown_seconds
        ):
            previous = self._state
            self._state = CircuitState.HALF_OPEN
            self._active_probes = 0
            self._log_transition(previous, self._state)

    def _open(self) -> None:
        previous = self._state
        self._state = CircuitState.OPEN
        self._opened_at = self._clock()
        self._active_probes = 0
        self._log_transition(previous, self._state)

    def _log_transition(self, previous: CircuitState, current: CircuitState) -> None:
        if previous is not current:
            logger.info(
                "provider.circuit_breaker.state_changed",
                extra={"provider": self._provider_name, "state": current.value},
            )
            if self._on_state_change is not None:
                try:
                    self._on_state_change(self._provider_name, current)
                except Exception:
                    logger.warning("Circuit-breaker state hook failed")


class CircuitBreakerRegistry:
    """Lazily creates one breaker per provider for one application instance."""

    def __init__(
        self,
        *,
        failure_threshold: int,
        cooldown_seconds: float,
        clock: Callable[[], float] = time.monotonic,
        providers: Iterable[Provider] = (),
        on_state_change: Callable[[str, CircuitState], None] | None = None,
    ) -> None:
        self._settings = {
            "failure_threshold": failure_threshold,
            "cooldown_seconds": cooldown_seconds,
            "clock": clock,
            "on_state_change": on_state_change,
        }
        self._lock = threading.Lock()
        self._breakers = {
            provider.name: self._create(provider.name) for provider in providers
        }

    def get(self, provider_name: str) -> CircuitBreaker:
        with self._lock:
            breaker = self._breakers.get(provider_name)
            if breaker is None:
                breaker = self._create(provider_name)
                self._breakers[provider_name] = breaker
            return breaker

    def is_open(self, provider_name: str) -> bool:
        return self.get(provider_name).state is CircuitState.OPEN

    def reset(self, provider_name: str) -> None:
        self.get(provider_name).reset()

    def _create(self, provider_name: str) -> CircuitBreaker:
        return CircuitBreaker(**self._settings, provider_name=provider_name)
