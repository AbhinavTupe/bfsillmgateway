# Decision Log (ADR)

Status: starter ADR updated with the project-lead rulings recorded below.

Format: decision | choice | alternative rejected | reason. Add a row whenever you decide something new.

## Decisions

| # | Decision | Choice | Alternative rejected | Reason |
|---|---|---|---|---|
| 1 | Framework | FastAPI (async) | Flask, Go | Async fits I/O-bound proxying; typed; quick to build |
| 2 | Rate limiter store | Redis token bucket (Lua script) | In-memory; fixed window | Shared across instances; atomic; allows bursts |
| 3 | Database | Postgres | SQLite, Mongo | Relational data, partitioning, strong consistency for audit |
| 4 | API key hashing | SHA-256 of a random 256-bit key | bcrypt/argon2 | Keys are high-entropy, so a slow hash adds latency but no safety |
| 5 | PII detection | Regex plus validators (Luhn, Verhoeff) | NER model | Predictable, fast, testable; NER is v2. Known limit: misses odd formats |
| 6 | Sensitive data handling | Any PII found means local/approved providers only | Redact, then send anywhere | Defense in depth, since redaction can miss |
| 7 | Compliance check failure | Fail-closed (reject with 503) | Fail-open | A regulated team prefers an outage to a leak |
| 8 | Streaming failover | Only before the first chunk reaches the client | Buffer whole response and retry | Keeps real streaming; never mixes two providers' output |
| 9 | Circuit breaker state | Per instance, in memory | Shared in Redis | Simplicity for the MVP |
| 10 | Audit content | Metadata only, no prompt or response text | Store redacted text | Smallest possible leak surface |
| 11 | Audit writes | Async batch queue | Synchronous insert | Keeps overhead low; documented loss window on crash |
| 12 | Postgres down | Reject requests (503) | Serve without audit | No audit means no service |
| 13 | Redis down | Stricter per-instance in-memory limiter | Block everything | Availability with degraded limits |
| 14 | Metrics | Prometheus and Grafana | Datadog | Free, standard |
| 15 | Load testing | k6 | Locust | Good scenarios and thresholds |
| 16 | Repo model | One repo, feature branches and PRs | Direct pushes to main | Two contributors; review habit |
| 17 | Prompt and response text | Never write prompt or response text, redacted or not, to logs or the audit table; store metadata only | Store redacted text | Prevent sensitive content from persisting in logs or audit storage |
| 18 | Provider attempts | Maximum 2 attempts per provider: 1 initial attempt and 1 retry | 2 retries per provider | Keep retry limits consistent and bound request latency |
| 19 | Provider failure status | Return 503 when no eligible healthy provider exists at routing time; return 502 for attempted non-timeout failures and 504 when the deadline is exceeded | Return 503 for all provider failures | Distinguish routing unavailability from failures after provider attempts |
| 20 | Injection checker error | Force SENSITIVE and audit metadata; do not reject solely for checker error. A rule match returns 400 | Reject all injection-check errors | Preserve service when safe routing remains possible; never treat an error as a clean check |
| 21 | Sensitive provider eligibility | Only providers flagged local or approved; no cloud provider is flagged approved in the MVP | Allow any cloud provider after redaction | Redaction may miss PII; enforce defense in depth |
| 22 | Audit unavailable | Reject requests when audit cannot be written; defer a local spool | Serve without audit or add an MVP spool | No audit means no service; keep the MVP smaller |
| 23 | Budget unit | USD using a static price table | Token-only budget | Match the MVP's cost-estimation and monthly-budget requirements |
| 24 | Real-provider tests | CI uses mocks only; real-provider runs are manual and opt-in | Paid real-provider calls in CI | Keep CI deterministic and avoid paid calls |
| 25 | Audit batching defaults | Queue 1000 events; batch 100; flush at 1 second | Unbounded queue or per-request writes | Bound memory and keep audit latency low while making load behavior configurable |
| 26 | Initial prompt-injection detector | Deterministic, bounded rule-based checks | Network service or ML classifier | Keep the MVP auditable, predictable, and dependency-free; this is a heuristic first line, not a guarantee |
| 27 | Injection response policy | Default to `block` at the configured score; support `flag` and `off` modes | Always block every match or always allow matches | Separate strong combined signals from lower-confidence matches; flagged requests remain SENSITIVE |
| 28 | Injection checker failure | Force SENSITIVE routing, audit generic metadata, and do not reject solely for checker failure | Treat failure as clean or automatically block | Preserve availability only through local/approved providers; never fail open to cloud |
| 29 | Breaker failure policy | Open after the configured consecutive-failure count or when the rolling window reaches its minimum attempts and failure-rate threshold; defaults: 30-second window, 20 attempts, 0.5 failure rate | Consecutive failures only | Detect sustained intermittent failures while retaining the existing fast consecutive-failure path; fixed one-second count buckets bound memory. A rate of 0 disables this rule; 1.0 requires all counted attempts to fail. |
| 30 | Final provider-attempt timeout | Return 504 `upstream_timeout` after the final attempt times out | Return 502 unless the overall request deadline expires | Treat a provider timeout as an upstream timeout while preserving the stable API error code |
| 31 | Retry backoff | Exponential full jitter: `random(0, min(cap, base * 2^n))` | Fixed or equal-jitter delay | Spread retry load and follow the spec formula |
| 32 | Resilience breaker scope | One in-memory breaker registry per application instance; development-only reset for mock providers | Shared state or a production reset endpoint | Keep MVP state local and constrain operational controls to development |
| 33 | Streaming failover boundary | Retry and eligible-provider failover only until the first upstream chunk is acquired; commit to that provider thereafter | Buffer all output before responding or switch providers mid-stream | Preserve streaming latency while preventing mixed-provider output |
| 34 | Streaming usage fallback | Use provider token counts when supplied; otherwise estimate with whitespace-separated words and charge only delivered output | Guess tokenizer-specific counts or charge the full answer after disconnect | Keep budget/audit accounting explicit without claiming tokenizer accuracy |
| 35 | Streaming interruption audit | Record HTTP 200 after SSE headers start, with `stream_interrupted` or `client_disconnected` error code | Rewrite the already-sent HTTP status or omit interrupted requests | Preserve actual HTTP status and retain the terminal stream outcome |
| 36 | OpenAI-compatible adapters | Use one adapter for Ollama and OpenAI | Maintain separate nearly identical chat-completions clients | Share request, usage, SSE, and error mapping while configuring names, URLs, credentials, and models independently |
| 37 | Cloud sensitive eligibility | OpenAI and Anthropic are unapproved for SENSITIVE requests unless explicitly approved by environment configuration | Treat redaction as sufficient approval | Keep the fail-closed eligibility rule for external providers |
| 38 | Provider secrets | Load provider API keys from environment only; examples and Compose defaults stay blank | Commit or embed API keys in config or Compose | Keep credentials out of source, logs, request data, and default configuration |
| 39 | Metrics endpoint access | Expose `/metrics` without application authentication; labels use only bounded, non-sensitive values, and production deployments must restrict access by network policy or ingress | Require an application API key or admin token | Scraping should not depend on gateway credentials, and metrics must never contain prompt/response text, secrets, PII values, team/key identifiers, or request IDs |

## Resolved questions (from spec section 21)

1. Sensitive requests use only providers flagged `local` or `approved`; no cloud provider is flagged `approved` in the MVP.
2. Reject requests when audit cannot be written; defer a local spool.
3. Use USD with a static price table.
5. CI uses mocks only; real-provider runs are manual and opt-in.

## Open questions

4. Which contributor owns which half? (Spec section 18 suggests a split.)
