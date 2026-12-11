"""Application-scoped Prometheus metrics and chat request instrumentation."""

import logging
import time

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger(__name__)


def safe_record(metrics: object | None, method: str, *args: object) -> None:
    """Keep broken or unavailable instrumentation out of application behavior."""
    if metrics is None:
        try:
            logger.warning("Metrics recording failed")
        except Exception:
            pass
        return
    try:
        getattr(metrics, method)(*args)
    except Exception:
        try:
            logger.warning("Metrics recording failed")
        except Exception:
            pass


class Metrics:
    """Owns one isolated collector registry and its bounded label vocabulary."""

    PROVIDERS = frozenset(
        {"mock-cloud", "mock-local", "ollama", "openai", "anthropic", "none"}
    )
    SENSITIVITIES = frozenset({"normal", "sensitive", "unknown"})
    OUTCOMES = frozenset(
        {
            "ok",
            "rate_limited",
            "budget_exceeded",
            "injection_blocked",
            "no_eligible_provider",
            "upstream_error",
            "upstream_timeout",
            "audit_unavailable",
            "compliance_check_failed",
            "stream_interrupted",
            "client_disconnected",
            "invalid_request",
            "auth_failed",
        }
    )
    ENTITY_TYPES = frozenset(
        {"PAN", "AADHAAR", "CARD", "ACCOUNT", "IFSC", "PHONE", "EMAIL", "OTHER"}
    )
    BREAKER_STATES = frozenset({"closed", "half_open", "open"})
    PROVIDER_RESULTS = frozenset(
        {"ok", "retryable_error", "fatal_error", "timeout", "skipped_breaker_open"}
    )
    INJECTION_ACTIONS = frozenset({"none", "flagged", "blocked"})
    HISTOGRAM_BUCKETS = (
        0.005,
        0.01,
        0.025,
        0.05,
        0.1,
        0.25,
        0.5,
        1,
        2.5,
        5,
        10,
        30,
        60,
    )

    def __init__(self) -> None:
        self.registry = CollectorRegistry()
        self.requests_total = Counter(
            "gateway_requests_total",
            "Chat requests by result class and bounded metadata.",
            ("status_class", "sensitivity", "provider", "outcome"),
            registry=self.registry,
        )
        self.request_duration_seconds = Histogram(
            "gateway_request_duration_seconds",
            "End-to-end chat request duration in seconds.",
            ("stream",),
            buckets=self.HISTOGRAM_BUCKETS,
            registry=self.registry,
        )
        self.stream_ttfb_seconds = Histogram(
            "gateway_stream_ttfb_seconds",
            "Time from request start to the first streamed content chunk.",
            buckets=self.HISTOGRAM_BUCKETS,
            registry=self.registry,
        )
        self.provider_attempts_total = Counter(
            "gateway_provider_attempts_total",
            "Provider call attempts by provider and result.",
            ("provider", "result"),
            registry=self.registry,
        )
        self.failovers_total = Counter(
            "gateway_failovers_total",
            "Provider failovers.",
            ("from_provider", "to_provider"),
            registry=self.registry,
        )
        self.breaker_state = Gauge(
            "gateway_breaker_state",
            "Circuit breaker state: 0 closed, 1 half-open, 2 open.",
            ("provider",),
            registry=self.registry,
        )
        self.breaker_transitions_total = Counter(
            "gateway_breaker_transitions_total",
            "Circuit breaker transitions by destination state.",
            ("provider", "to_state"),
            registry=self.registry,
        )
        self.redactions_total = Counter(
            "gateway_redactions_total",
            "PII redactions by entity type.",
            ("entity_type",),
            registry=self.registry,
        )
        self.injection_total = Counter(
            "gateway_injection_total",
            "Prompt-injection outcomes.",
            ("action",),
            registry=self.registry,
        )
        self.rate_limited_total = Counter(
            "gateway_rate_limited_total",
            "Requests rejected by a team rate limit.",
            registry=self.registry,
        )
        self.budget_exceeded_total = Counter(
            "gateway_budget_exceeded_total",
            "Requests rejected by a monthly budget.",
            registry=self.registry,
        )
        self.rate_limit_fallback_total = Counter(
            "gateway_rate_limit_fallback_total",
            "Rate-limit checks served by the in-memory fallback.",
            registry=self.registry,
        )
        self.tokens_total = Counter(
            "gateway_tokens_total",
            "Prompt and completion tokens reported or estimated.",
            ("provider", "direction"),
            registry=self.registry,
        )
        self.cost_usd_total = Counter(
            "gateway_cost_usd_total",
            "Estimated provider cost in USD.",
            ("provider",),
            registry=self.registry,
        )
        self.audit_queue_depth = Gauge(
            "gateway_audit_queue_depth",
            "Number of reserved or queued audit events.",
            registry=self.registry,
        )
        self.audit_write_failures_total = Counter(
            "gateway_audit_write_failures_total",
            "Audit database health or batch write failures.",
            registry=self.registry,
        )

    @classmethod
    def _provider(cls, value: str | None) -> str:
        return value if value in cls.PROVIDERS else "none"

    @classmethod
    def _sensitivity(cls, value: str | None) -> str:
        normalized = (value or "").lower()
        return normalized if normalized in cls.SENSITIVITIES else "unknown"

    @classmethod
    def _outcome(cls, value: str | None) -> str:
        return value if value in cls.OUTCOMES else "upstream_error"

    def record_request(
        self,
        status_code: int,
        sensitivity: str | None,
        provider: str | None,
        outcome: str | None,
        duration_seconds: float,
        stream: bool,
    ) -> None:
        try:
            status_class = f"{status_code // 100}xx"
            if status_class not in {"1xx", "2xx", "3xx", "4xx", "5xx"}:
                status_class = "other"
            self.requests_total.labels(
                status_class,
                self._sensitivity(sensitivity),
                self._provider(provider),
                self._outcome(outcome),
            ).inc()
            self.request_duration_seconds.labels(str(stream).lower()).observe(
                max(0.0, duration_seconds)
            )
        except Exception:
            safe_record(None, "record_request")

    def observe_stream_ttfb(self, seconds: float) -> None:
        try:
            self.stream_ttfb_seconds.observe(max(0.0, seconds))
        except Exception:
            safe_record(None, "observe_stream_ttfb")

    def record_provider_attempt(
        self, provider: str, result: str, count: int = 1
    ) -> None:
        try:
            safe_provider = self._provider(provider)
            safe_result = (
                result if result in self.PROVIDER_RESULTS else "fatal_error"
            )
            if count > 0:
                self.provider_attempts_total.labels(safe_provider, safe_result).inc(count)
        except Exception:
            safe_record(None, "record_provider_attempt")

    def record_failover(self, from_provider: str, to_provider: str) -> None:
        try:
            self.failovers_total.labels(
                self._provider(from_provider), self._provider(to_provider)
            ).inc()
        except Exception:
            safe_record(None, "record_failover")

    def set_breaker_state(self, provider: str, state: str) -> None:
        try:
            if state not in self.BREAKER_STATES:
                return
            self.breaker_state.labels(self._provider(provider)).set(
                {"closed": 0, "half_open": 1, "open": 2}[state]
            )
        except Exception:
            safe_record(None, "set_breaker_state")

    def record_breaker_transition(self, provider: str, state: str) -> None:
        try:
            if state not in self.BREAKER_STATES:
                return
            safe_provider = self._provider(provider)
            self.breaker_state.labels(safe_provider).set(
                {"closed": 0, "half_open": 1, "open": 2}[state]
            )
            self.breaker_transitions_total.labels(safe_provider, state).inc()
        except Exception:
            safe_record(None, "record_breaker_transition")

    def record_redactions(self, entity_types: list[str]) -> None:
        try:
            for entity_type in entity_types:
                label = entity_type if entity_type in self.ENTITY_TYPES else "OTHER"
                self.redactions_total.labels(label).inc()
        except Exception:
            safe_record(None, "record_redactions")

    def record_injection(self, action: str) -> None:
        try:
            label = action if action in self.INJECTION_ACTIONS else "flagged"
            self.injection_total.labels(label).inc()
        except Exception:
            safe_record(None, "record_injection")

    def record_rate_limited(self) -> None:
        self._increment(self.rate_limited_total)

    def record_budget_exceeded(self) -> None:
        self._increment(self.budget_exceeded_total)

    def record_rate_limit_fallback(self) -> None:
        self._increment(self.rate_limit_fallback_total)

    def record_usage(self, provider: str, direction: str, amount: int) -> None:
        try:
            if direction in {"prompt", "completion"} and amount > 0:
                self.tokens_total.labels(
                    self._provider(provider), direction
                ).inc(amount)
        except Exception:
            safe_record(None, "record_usage")

    def record_cost(self, provider: str, amount: float) -> None:
        try:
            if amount > 0:
                self.cost_usd_total.labels(self._provider(provider)).inc(amount)
        except Exception:
            safe_record(None, "record_cost")

    def record_audit_queue_depth(self, depth: int) -> None:
        try:
            self.audit_queue_depth.set(max(0, depth))
        except Exception:
            safe_record(None, "record_audit_queue_depth")

    def record_audit_write_failure(self) -> None:
        self._increment(self.audit_write_failures_total)

    @staticmethod
    def _increment(counter: Counter) -> None:
        try:
            counter.inc()
        except Exception:
            safe_record(None, "increment_metric")


class ChatMetricsMiddleware:
    """Observe chat completion responses without reading request or response bodies."""

    def __init__(self, app: ASGIApp, metrics: Metrics) -> None:
        self.app = app
        self.metrics = metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") != "/v1/chat/completions":
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        status_code = 500
        try:
            async def wrapped_send(message: Message) -> None:
                nonlocal status_code
                if message["type"] == "http.response.start":
                    status_code = message["status"]
                await send(message)

            await self.app(scope, receive, wrapped_send)
        finally:
            state = scope.get("state", {})
            outcome = state.get("metrics_outcome")
            if outcome is None:
                outcome = {
                    2: "ok",
                    4: "invalid_request",
                }.get(status_code // 100, "upstream_error")
                if status_code == 401:
                    outcome = "auth_failed"
                elif status_code == 402:
                    outcome = "budget_exceeded"
                elif status_code == 429:
                    outcome = "rate_limited"
            safe_record(
                self.metrics,
                "record_request",
                status_code,
                state.get("metrics_sensitivity", "unknown"),
                state.get("metrics_provider", "none"),
                outcome,
                time.perf_counter() - started,
                bool(state.get("metrics_stream", False)),
            )
