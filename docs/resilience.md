# Provider resilience

The non-streaming chat execute step retries one provider at most once (two attempts total).
It retries only `ProviderError` failures marked retryable whose status is a timeout, 429, 5xx,
or absent for a connection failure. Provider 4xx and authentication failures are not retried.
Retries use the same already-redacted chat request and do not repeat routing, compliance checks,
rate limiting, or budget checks. Cost is recorded only for a successful completion.

## Backoff and deadline

For retry number `n` starting at zero:

```text
delay = random(0, min(cap, base * 2^n))
```

This is full jitter. Defaults are a 200 ms base, 2 s cap, 10 s per-attempt timeout, and 30 s
overall provider-execution deadline. A provider's `Retry-After` value overrides the jitter
delay when it is larger. The overall deadline covers health checks, attempts, retries, and
eligible-provider failover.

Settings are environment-overridable: `PROVIDER_MAX_ATTEMPTS`,
`PROVIDER_BACKOFF_BASE_SECONDS`, `PROVIDER_BACKOFF_CAP_SECONDS`,
`PROVIDER_ATTEMPT_TIMEOUT_SECONDS`, `PROVIDER_REQUEST_DEADLINE_SECONDS`,
`PROVIDER_BREAKER_FAILURE_THRESHOLD`, and `PROVIDER_BREAKER_COOLDOWN_SECONDS`.

## Circuit breaker

Each provider has an in-memory breaker scoped to one application instance:

```text
CLOSED -- configured consecutive failures --> OPEN
OPEN -- cooldown elapsed --> HALF_OPEN
HALF_OPEN -- one concurrent probe succeeds --> CLOSED
HALF_OPEN -- that probe fails --> OPEN (cooldown restarts)
HALF_OPEN -- another concurrent request --> skipped as open
```

Defaults are five consecutive failed attempts and a 10-second cooldown. State changes are
logged; breaker metrics are not currently exposed. The spec's additional rolling failure-rate
rule is deferred; the implementation uses the configured consecutive-failure threshold.
Each failed provider attempt counts separately, including a failed retry; a successful attempt
resets the consecutive-failure count. A request skipped because its breaker is open is not an
attempt and does not count. With a threshold of 3 and 2 attempts per request, two failed attempts
in the first request leave the breaker closed, then the first failed attempt in the second
request opens it. Thus it takes two all-failing requests to open the breaker; the retry in the
second request is not admitted once the breaker opens.

## Eligible-only failover

Candidates come only from `eligible_providers` for the classified sensitivity, after disabled,
unhealthy, and open-breaker providers are removed. A retryable provider failure advances to
the next candidate only after that provider's retries are exhausted. The candidate list never
widens: SENSITIVE requests can only reach local or approved providers, including when all such
providers fail or their breakers are open.

| Outcome | HTTP | Error code |
|---|---:|---|
| No eligible healthy provider is available | 503 | `no_eligible_provider` |
| Eligible providers were attempted and failed | 502 | `upstream_error` |
| Provider attempt timed out or the overall deadline expired | 504 | `upstream_timeout` |

Error responses are OpenAI-shaped and contain no prompt or provider exception details.
Audit events store provider names, attempt counts, final status, and error code only—never
prompt or response text.

## Limits

Breaker state is per application instance and is not shared across replicas. The development
mock-control endpoint can reset a named mock provider's breaker; it is mounted only when
`MOCK_CONTROL_ENABLED=true`, requires the admin token, and also requires `ENVIRONMENT=dev`.
There are no breaker metrics yet. Streaming requests use the same eligible candidate list, breaker admission, retry count,
backoff, and status mapping while acquiring the first upstream chunk. Failover is prohibited
after that first chunk; see [streaming.md](streaming.md) for SSE interruption, disconnect,
and accounting behavior.
