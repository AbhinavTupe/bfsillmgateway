# BFSI LLM Gateway: Project Spec

Status: v1 draft. Save as `docs/spec.md`. If it conflicts with `docs/decisions.md`, resolve the conflict on purpose and record the result in the decision log (section 16).
All numbers marked "target" are goals to be proven by the load test. Report only measured numbers on the resume.

---

## 1. Problem statement

### 1.1 Context
Banks, NBFCs and fintechs want their teams (fraud, support, research) to use LLMs. Today each team usually calls a provider directly with its own key.

### 1.2 Problem
1. **Data leakage:** staff or apps can send PAN, Aadhaar, account or card numbers to an external LLM. Regulated firms are expected to control this.
2. **No accountability:** nobody can answer "who sent what to which model, when, and at what cost?" for an audit.
3. **No cost control:** one team can burn the whole budget. Keys are duplicated and impossible to revoke cleanly.
4. **Fragility:** when one provider is down or rate-limiting, every app built on it breaks.
5. **Injection risk:** untrusted text (emails, documents, chat) can carry instructions that hijack the model.

### 1.3 Users
| User | Need |
|---|---|
| Application developer (in a team) | One OpenAI-compatible endpoint that "just works" and survives provider outages |
| Compliance / risk officer | Proof that sensitive data was masked and routed correctly; exportable audit log |
| Platform / admin engineer | Create teams and keys, set limits and budgets, see health and cost |

### 1.4 Why not an existing gateway
LiteLLM, Portkey, OpenRouter and similar tools already do routing, failover and cost tracking. This project does not compete on breadth. It is built for regulated teams: **sensitivity-aware routing that stays enforced during failover, PII redaction before anything leaves or is logged, and a compliance-grade audit trail.** It is also a deliberate exercise in infrastructure fundamentals (rate limiting, circuit breaking, streaming, observability).

### 1.5 Goals
G1 Compliance controls on every request (redact, classify, route, audit).
G2 Reliable failover without breaking those controls.
G3 Per-team limits and budgets.
G4 Visible and measurable behavior (metrics, dashboard, load-test numbers).
G5 Runs on a laptop with zero spend via `docker compose up`.

### 1.6 Non-goals (v1)
N1 Not a production-certified compliance product (no RBI/SOC2 claims).
N2 No admin web UI, no multi-region, no multi-tenant SaaS billing.
N3 No ML/NER PII detection, no semantic cache, no fine-tuning.
N4 No Gemini/other providers beyond the four listed.

### 1.7 Success criteria
- S1 Live demo: kill the primary provider under traffic; traffic shifts to the fallback with no failed non-streaming requests beyond the detection window; dashboard shows it.
- S2 Test corpus proves PII never reaches a provider or log.
- S3 Load-test report with measured overhead, throughput and failover time.
- S4 Both contributors can explain every module.

---

## 2. Scope

| In MVP | Deferred (v2) |
|---|---|
| `POST /v1/chat/completions` (non-stream + SSE) | NER-based PII, Indic-language PII |
| API-key auth, keys hashed | Semantic / response cache |
| Providers: mock (cloud-flavored and local-flavored), Ollama, OpenAI, Anthropic | More providers, admin UI |
| Retry, backoff + jitter, circuit breaker, ordered fallback | Latency-based / cost-based routing |
| Regex PII detection and redaction | Advanced injection detection (ML) |
| Sensitivity routing (local-only for sensitive) | Multi-region, HA Postgres |
| Redis token bucket per team, monthly budget | Billing, invoices |
| Audit log (Postgres) + CSV export | Audit spool/replay when Postgres is down |
| Prometheus metrics + Grafana dashboard | Distributed tracing |
| Rule-based injection blocking | |
| Docker Compose, CI, load test | Kubernetes |

Assumptions: single gateway instance for the demo (design supports multiple); provider API keys come from environment variables; one currency (USD) for cost.

---

## 3. Functional requirements

Priority: M = must (MVP), S = should (if time).

| ID | Requirement | Acceptance criteria | Pri |
|---|---|---|---|
| FR-01 | OpenAI-compatible chat endpoint | A client using the OpenAI SDK with `base_url` changed gets a valid response; unknown fields are ignored, required fields validated (422-style error in OpenAI error format) | M |
| FR-02 | SSE streaming | `stream: true` returns `text/event-stream` chunks in OpenAI format ending with `data: [DONE]`; first chunk arrives before the full answer is generated | M |
| FR-03 | API-key auth | Missing/invalid/revoked key gives 401; the key resolves to exactly one team; only a hash is stored; the plaintext key is shown once at creation | M |
| FR-04 | Request ID | Every response has `X-Request-ID` (echoed or generated); it appears in logs, audit row and error bodies | M |
| FR-05 | PII detection | Detects PAN, Aadhaar (with checksum), card numbers (Luhn), IFSC, phone, email, and account numbers (9-18 digits with context words). On the labeled test set: recall 100% on well-formed samples; precision and recall for all types reported in the README | M |
| FR-06 | PII redaction | Each match replaced with a typed placeholder (`[PAN_1]`); the same value maps to the same placeholder inside one request; only redacted text is sent to a provider. No prompt or response text, redacted or not, is ever written to any log or the audit table; those contain metadata only (types, counts, and IDs) | M |
| FR-07 | Sensitivity classification | A request is `SENSITIVE` if any PII was found or an injection was flagged-but-allowed; else `STANDARD`. Result stored in the audit row | M |
| FR-08 | Sensitivity routing | `SENSITIVE` requests may only go to providers flagged `local` or `approved`. If none is healthy, return 503 `no_eligible_provider`. Never fall back to an ineligible provider | M |
| FR-09 | Fallback chain | Per sensitivity class an ordered provider list. On timeout, 429 or 5xx, retry once (max 2 attempts per provider: 1 initial attempt + 1 retry), then next eligible provider. 4xx client errors are not retried | M |
| FR-10 | Backoff + jitter | Retry delays follow exponential backoff with full jitter; honors `Retry-After` when present; total request deadline is enforced | M |
| FR-11 | Circuit breaker | Per provider: closed, open, half-open. Opens after the configured failure threshold; while open, the provider is skipped without a call; half-open sends one probe | M |
| FR-12 | Streaming failover rule | Fallback happens only **before the first chunk is sent to the client**. After that, a provider failure ends the stream with an error event (see 7.3). The response never mixes two providers' output | M |
| FR-13 | Rate limit | Redis token bucket per team (requests/min with burst). Over limit gives 429 with `Retry-After` | M |
| FR-14 | Budget | Monthly USD budget per team. Cost estimated from token counts and a price table. Over budget gives 402/429 `budget_exceeded`; a soft warning header at 80% | M |
| FR-15 | Injection blocking | Rule-based checks (known override phrases, role-spoofing markers, encoded-instruction patterns) run on user content. Match gives 400 `prompt_injection_blocked` and an audit row. Ruleset is a config file | S |
| FR-16 | Audit log | One row per request, including blocked and failed ones: team, key id, request id, class, PII types and counts, injection flag, providers tried, final provider, model, status, tokens, cost, latency. **No prompt or response text** | M |
| FR-17 | CSV export | `GET /admin/audit.csv?from&to&team` streams CSV; no raw PII is possible because none is stored | M |
| FR-18 | Admin API | Create team, set limits/budget, create/revoke key, list usage; protected by a separate admin token | M |
| FR-19 | Health | `/health/live`, `/health/ready` (Postgres, Redis; providers reported separately) | M |
| FR-20 | Metrics | `/metrics` exposes Prometheus metrics (section 13) | M |
| FR-21 | Mock provider | Configurable latency, error rate and failure toggle at runtime (`POST /mock/control`) so failover can be demoed and tested without keys | M |
| FR-22 | Fail-closed compliance | If PII detection or classification errors, the request is rejected with 503 `compliance_check_failed`; it is never forwarded unchecked | M |

---

## 4. Non-functional requirements

| ID | Quality | Target | How measured |
|---|---|---|---|
| NFR-01 | Gateway overhead | p95 <= 20 ms added latency at 200 req/s with a 0 ms mock provider | k6: client latency minus provider latency, plus an internal `gateway_overhead_seconds` histogram |
| NFR-02 | Throughput | >= 300 req/s sustained for 5 min, 1 container, error rate < 0.1% (stretch: 500) | k6 constant-arrival-rate |
| NFR-03 | Failover time | Provider killed under load: traffic fully on fallback in <= 3 s; failed non-streaming requests <= 1% of requests in that window | k6 + mock `/mock/control` toggle |
| NFR-04 | Availability | >= 99% of requests succeed whenever at least one eligible provider is healthy | Test with random provider failures |
| NFR-05 | PII safety | 0 raw PII values found in provider-bound payloads or log output across the test corpus | Automated test with a capturing fake provider and log capture |
| NFR-06 | Streaming | Time-to-first-token overhead <= 20 ms p95 | k6 streaming scenario |
| NFR-07 | Security | Keys hashed, no secrets in git, dependency scan in CI | CI checks, manual review |
| NFR-08 | Observability | Every request traceable by ID; per-team cost visible | Dashboard review |
| NFR-09 | Reproducibility | Fresh clone to running stack with one command in <= 5 min | Tested on a clean machine |
| NFR-10 | Maintainability | Ruff clean, >= 80% coverage on `core/` | CI |

The numbers are targets. If the laptop cannot meet them, report what was measured and why.

---

## 5. System architecture

```mermaid
flowchart LR
  C[Team app] -->|/v1/chat/completions| G

  subgraph G[Gateway - FastAPI]
    A[Request ID + Auth] --> RL[Rate limit + Budget]
    RL --> INJ[Injection check]
    INJ --> PII[PII detect + redact]
    PII --> CL[Sensitivity classify]
    CL --> RT[Router: eligible providers]
    RT --> EX[Executor: retry + circuit breaker]
    EX --> AUD[Audit + metrics]
  end

  EX --> P1[Anthropic Sonnet]
  EX --> P2[OpenAI]
  EX --> P3[Ollama local]
  EX --> P4[Mock cloud / Mock local]

  RL <--> R[(Redis)]
  A <--> PG[(Postgres)]
  AUD --> PG
  G -->|/metrics| PR[Prometheus] --> GR[Grafana]
```

### 5.1 Request pipeline (order matters)

1. **Request ID, auth** (hash lookup, Redis-cached) -> team.
2. **Rate limit, budget check** (Redis token bucket; spend from Postgres/Redis counter).
3. **Injection check** on raw input (before redaction so patterns are not masked).
4. **PII detect + redact** -> redacted messages + findings.
5. **Classify** -> `STANDARD` or `SENSITIVE`.
6. **Route** -> ordered list of eligible providers (class rules + health).
7. **Execute** -> retry/backoff/breaker per provider; fallback within the eligible list only.
8. **Respond** (JSON or SSE).
9. **Audit + metrics** (async, bounded queue). Contains findings metadata only.

Why this order: cheap checks (auth, limits) first so abusive traffic is dropped early; redaction before any outbound call or log; routing after classification because eligibility depends on it.

### 5.2 Components

| Component | Responsibility |
|---|---|
| `api/` | HTTP only: parse, validate, call services, shape responses |
| `services/` | Orchestrate the pipeline (`ChatService`) |
| `core/pii` | Detectors, validators, redactor |
| `core/injection` | Rule engine |
| `core/routing` | Classification, eligibility, ordering |
| `core/ratelimit` | Token bucket (Lua script in Redis) |
| `core/resilience` | Retry/backoff, circuit breaker, deadlines |
| `providers/` | Adapter per provider, common interface |
| `repositories/` | All DB/Redis access |
| `observability/` | Metrics, logging, request-ID context |

---

## 6. Key design decisions (summary; full table in section 16)

| Decision | Choice | Rejected | Reason |
|---|---|---|---|
| PII method | Regex + validators (Luhn, Verhoeff) | NER model | Deterministic, fast, explainable; NER is v2. Known limit: misses unusual formats and PII written in prose |
| Sensitive routing | Any PII found -> local/approved only | Redact then send anywhere | Redaction can miss; defense in depth |
| Compliance check failure | Fail-closed | Fail-open | A bank prefers an outage to a leak |
| Rate-limit algorithm | Token bucket in Redis (atomic Lua) | Fixed window; in-memory | Allows bursts, smooth refill, shared across instances |
| Key hashing | SHA-256 of a 256-bit random key | bcrypt/argon2 | Keys are high-entropy, so a slow hash adds latency and no safety |
| Audit content | Metadata only, no text | Store redacted text | Smallest possible leak surface |
| Streaming | Proxy chunks; failover only before first chunk | Buffer whole response | Keeps real streaming; avoids stitching two models |

---

## 7. API contract

### 7.1 Endpoints
| Method, path | Auth | Purpose |
|---|---|---|
| `POST /v1/chat/completions` | team API key | Chat (JSON or SSE) |
| `GET /v1/models` | team API key | Models the team can use |
| `POST /admin/teams` | admin token | Create team with limits, budget |
| `PUT /admin/teams/{id}/limits` | admin token | Change rate limits and monthly USD budget |
| `GET /admin/teams/{id}/usage` | admin token | Current-month spend, remaining budget, and bucket level |
| `POST /admin/teams/{id}/keys` | admin token | Create key (plaintext returned once) |
| `DELETE /admin/keys/{id}` | admin token | Revoke |
| `GET /admin/audit.csv` | admin token | CSV export |
| `POST /mock/control` | admin token, dev only | Set mock latency/error/down |
| `GET /health/live`, `/health/ready`, `/metrics` | none (internal network) | Ops |

Provider is chosen by the gateway. `model` in the request is a logical alias (`default`, `fast`) mapped per provider. A client can pass `x-gateway-sensitivity: sensitive` to **raise** sensitivity but never lower it.

### 7.2 Error format (OpenAI-style)
```json
{ "error": { "type": "rate_limit_exceeded", "message": "Team limit reached", "code": "team_rpm", "request_id": "..." } }
```
| HTTP | `type` | When |
|---|---|---|
| 400 | `invalid_request` / `prompt_injection_blocked` | bad body; injection rule hit |
| 401 | `invalid_api_key` | missing/invalid/revoked |
| 402 | `budget_exceeded` | monthly budget used |
| 429 | `rate_limit_exceeded` | bucket empty (`Retry-After` set) |
| 503 | `no_eligible_provider` | No eligible healthy provider exists at routing time, including when all eligible providers' circuit breakers are open |
| 503 | `compliance_check_failed` | PII detection or classification failed |
| 502 | `upstream_error` | Eligible providers were attempted and all failed with non-timeout errors |
| 504 | `upstream_timeout` | Eligible providers were attempted but the request deadline was exceeded |

Response headers added: `X-Request-ID`, `X-Gateway-Provider`, `X-Gateway-Sensitivity`,
`X-Gateway-Redactions` (count only), and successful-request rate-limit headers
`X-RateLimit-Limit` and `X-RateLimit-Remaining`. `X-Budget-Warning: 80%` is added when a
configured monthly budget reaches the 80% warning threshold.

### 7.3 Streaming and failover
- Gateway opens the upstream stream only after auth, rate/budget admission, injection checks,
  redaction, classification, and eligible routing have completed.
- **Before first chunk:** per-attempt failures can retry and then fail over to another eligible
  provider. No bytes are sent to the client until the first chunk is available.
- **After first chunk:** no switching. On upstream failure the gateway sends an OpenAI-shaped
  SSE error followed by `data: [DONE]` and closes. Audit uses HTTP 200 after response start and
  `error_code=stream_interrupted`; a client disconnect uses `client_disconnected`.
- Client disconnect cancels and closes the upstream iterator.
- Token usage uses provider counts when supplied, else a documented whitespace-word estimate
  of redacted prompt text and output successfully handed to the client.

---

## 8. Data model

```mermaid
erDiagram
  TEAMS ||--o{ API_KEYS : has
  TEAMS ||--o{ REQUESTS_LOG : makes
  TEAMS ||--o{ USAGE : accrues
  TEAMS ||--|| BUDGETS : has
  PROVIDERS ||--o{ ROUTING_RULES : listed_in
  API_KEYS ||--o{ REQUESTS_LOG : used_by

  TEAMS { uuid id PK; text name UK; int rpm; int burst; timestamptz created_at }
  API_KEYS { uuid id PK; uuid team_id FK; text key_hash UK; text prefix; timestamptz created_at; timestamptz revoked_at }
  PROVIDERS { text id PK; text kind; bool is_local; bool approved; bool enabled }
  ROUTING_RULES { int id PK; text sensitivity; text provider_id FK; int priority }
  BUDGETS { uuid team_id PK; numeric monthly_limit_usd; numeric warn_pct }
  USAGE { uuid team_id; date day; bigint prompt_tokens; bigint completion_tokens; numeric cost_usd }
  REQUESTS_LOG { uuid id; timestamptz ts; uuid team_id; uuid key_id; text request_id; text sensitivity; text[] pii_types; int pii_count; bool injection_flag; jsonb attempts; text final_provider; text status; int http_status; int prompt_tokens; int completion_tokens; numeric cost_usd; int latency_ms; int overhead_ms; text blocked_reason }
```

| Table | Indexes |
|---|---|
| `api_keys` | unique `key_hash`; `team_id` |
| `routing_rules` | `(sensitivity, priority)` |
| `usage` | PK `(team_id, day)` |
| `requests_log` | partitioned by month on `ts`; `(team_id, ts)`; `request_id`; `(status, ts)` |

Provider secrets are **not** in the database; they come from environment variables / Docker secrets.

---

## 9. Storage split

| Data | Store | Why |
|---|---|---|
| Teams, keys (hash), providers, rules, budgets | Postgres | Durable, relational |
| Audit log | Postgres, monthly partitions | Large, append-only, query by time; drop/archive old partitions cheaply |
| Daily usage | Postgres (upsert) | Reporting |
| Token buckets | Redis | Atomic, fast, shared |
| Spend counter (current month) | Redis; process-local approximate counter when Redis is unavailable | Fast budget check |
| Key-lookup cache (hash -> team), TTL 60 s | Redis | Avoid a DB hit per request |
| Circuit-breaker state | In-process per instance (MVP) | Simple; each instance learns on its own. v2: share via Redis |

Retention: audit partitions kept 12 months by default (configurable); the retention job is a documented script, not automatic in MVP.

---

## 10. Core logic

### 10.1 PII detection
| Type | Rule | Validation |
|---|---|---|
| PAN | `[A-Z]{5}[0-9]{4}[A-Z]` | 4th char in valid entity set |
| Aadhaar | 12 digits, optional spaces/hyphens, first digit 2-9 | Verhoeff checksum |
| Card | 13-19 digits | Luhn |
| Account no. | 9-18 digits near words like "account", "a/c", "acct" | Context required (else too many false positives) |
| IFSC | `[A-Z]{4}0[A-Z0-9]{6}` | Format |
| Phone | Indian mobile patterns | Format |
| Email | Standard pattern | Format |

False positives (an order ID that looks like an account number) cause needless local-only routing: acceptable cost. False negatives (PII in odd formats, spelled-out digits, split across lines, in other languages) are the real risk. Mitigations: normalize text before scanning, sensitivity routing as a second layer, a labeled test set with reported recall, and NER on the roadmap. State the limitation plainly.

### 10.2 Routing engine
```
classify(findings, injection, client_hint) -> STANDARD | SENSITIVE
eligible = [p for p in rules[class] if p.enabled and (class==STANDARD or p.is_local or p.approved)]
ordered  = eligible filtered by breaker != OPEN, sorted by priority
if not ordered: 503 no_eligible_provider
```
Default chains: STANDARD = Sonnet, OpenAI, Ollama, mock-cloud. SENSITIVE = Ollama, mock-local. Sensitive requests may use only providers flagged `local` or `approved`; no cloud provider is flagged `approved` in the MVP.

### 10.3 Token bucket
Redis hash `{tokens, last_refill}` updated by one Lua script (atomic, no race between check and decrement). Capacity = burst, refill rate = rpm/60 per second. Returns allowed + retry-after.

### 10.4 Retry, backoff, jitter
`delay = random(0, min(cap, base * 2^attempt))` (full jitter), base 200 ms, cap 2 s, max 1 retry per provider (2 total attempts: 1 initial + 1 retry), `Retry-After` overrides when larger. Overall deadline (default 30 s) stops everything. Retry only timeouts, 429, 5xx; never 4xx.

### 10.5 Circuit breaker
Closed -> Open after 5 consecutive failures or >50% failures in the last 20 calls. Open for 10 s (target; configurable). Then half-open: allow 1 probe; success closes, failure reopens. State changes emit a metric and a log line.

### 10.6 Injection checks
Config-file rules: override phrases ("ignore previous instructions"), system-prompt extraction asks, role spoof markers, suspicious encoded blobs, tool-call spoofing. Score-based or any-match (decide in Week 3). Documented limit: rules are easy to evade; it is a tripwire, not a guarantee.

---

## 11. Concurrency model
| Topic | Choice |
|---|---|
| Model | `async`/`await` end to end; I/O-bound so one event loop handles many waits |
| HTTP client | One shared `httpx.AsyncClient` per provider, pooled, HTTP/2 off for simplicity |
| Timeouts | connect 2 s, first byte 10 s, total 30 s (configurable) |
| CPU work | Regex PII scan is fast; cap body size (e.g. 256 KB). If it grows, run in a thread pool |
| Backpressure | Global in-flight limit (semaphore); beyond it return 503 `overloaded` quickly instead of queueing forever |
| Audit writes | Bounded in-memory queue + batch inserter; full queue applies backpressure |
| Shutdown | On SIGTERM stop accepting, drain in-flight, flush audit queue |

Known limitation: a crash can lose queued audit rows. Documented; v2 adds a durable spool.

---

## 12. Failure modes

| Failure | Behavior | Closed/Open |
|---|---|---|
| Provider timeout / 429 / 5xx | Retry, then fallback within eligible list; breaker counts it | n/a |
| No eligible healthy provider at routing time (including all eligible breakers open) | 503 `no_eligible_provider` | Closed for sensitive |
| Eligible providers attempted and all fail | 502 `upstream_error` for non-timeout failures; 504 `upstream_timeout` when the request deadline is exceeded | n/a |
| Ollama down | Sensitive requests: 503 (never go to cloud). Standard requests unaffected | Closed |
| Redis down | Rate limit: degrade to a stricter per-instance in-memory limiter; budget spend uses an approximate per-process counter that is not shared across instances | Open with degraded limits |
| Postgres down | Auth cache may serve known keys briefly, but audit cannot be written: **reject requests (503)** because no audit means no service | Closed |
| PII detector error | Reject with 503 `compliance_check_failed` | Closed |
| Injection checker error | Do not reject; force `SENSITIVE` and audit metadata about the checker error. If no eligible healthy provider exists, return 503 `no_eligible_provider` | Closed (safe side) |
| Injection rule match | Reject with 400 `prompt_injection_blocked` and write an audit row | Closed |
| Client disconnects mid-stream | Cancel upstream, log `client_disconnected` | n/a |
| Audit queue full | 503 `overloaded` | Closed |
| Provider returns malformed data | Count as failure, try next | n/a |

---

## 13. Security

| Area | Control |
|---|---|
| Auth | Random 256-bit keys, format `gw_live_<prefix>_<secret>`, SHA-256 hash stored, constant-time compare, prefix for lookup and display |
| Admin | Separate admin token from env; not reusable as a team key |
| Provider secrets | Env vars / Docker secrets, never in DB, never logged; `.env` ignored by git; secret-scan in CI |
| Tenant isolation | Every query filters by `team_id` from the authenticated key; tests that team A cannot read team B's audit or usage |
| Redacted data | Redact before outbound calls. Never log or store prompt or response text, redacted or not; the logger has no request-body fields and the audit table stores metadata only. Test with a capturing fake provider and log capture asserting no prompt or response text |
| Input limits | Max body size, max messages, max tokens |
| Output | Error messages never include upstream raw bodies |
| Transport | TLS terminated in front in real deployments (documented, not built) |
| SSRF | Provider base URLs from config only; clients cannot supply URLs |

---

## 14. Observability

Metrics (Prometheus):
| Metric | Labels |
|---|---|
| `gateway_requests_total` | team, status, provider, sensitivity |
| `gateway_request_duration_seconds` (histogram) | provider, stream |
| `gateway_overhead_seconds` (histogram) | none |
| `provider_attempts_total` | provider, outcome |
| `circuit_breaker_state` | provider (0 closed, 1 half-open, 2 open) |
| `ratelimit_rejections_total` | team |
| `pii_detections_total` | type |
| `injection_blocks_total` | rule |
| `tokens_total`, `cost_usd_total` | team, provider, direction |
| `audit_queue_depth` | none |

Grafana panels (aim for these 8): request rate, error rate, p50/p95/p99 latency, gateway overhead p95, traffic share by provider (the failover panel), breaker state, cost per team, PII detections and blocks.
Logs: JSON, with `request_id`, `team_id`, no bodies. Keep label cardinality low (no request IDs as labels).

---

## 15. Testing

| Level | What | Tools |
|---|---|---|
| Unit | PII detectors/validators, redactor, classifier, router, token bucket (fake clock), backoff math, breaker state machine, injection rules | pytest |
| Integration | Full app with mock provider + real Redis/Postgres (compose or testcontainers): auth, limits, fallback, SSE, audit rows, CSV | pytest, httpx |
| Compliance suite | Corpus of PII samples through the full stack: capturing fake provider and log capture must contain no raw values; sensitive requests never reach cloud providers, including during failover | pytest |
| Failure injection | Toggle mock down/slow/429; kill Redis; kill Postgres; assert behaviors in section 12 | pytest + compose |
| Load | k6 scenarios: (1) steady 200 req/s, (2) ramp to find the limit, (3) provider killed mid-run, (4) streaming, (5) mixed PII and non-PII traffic | k6 |

Numbers to report: p50/p95/p99 client latency, gateway overhead p95, max sustainable req/s at <0.1% errors, failover time (kill to 100% on fallback), error count during failover, CPU/memory. Always state the machine (CPU, RAM) and that the provider was a mock, so the number is gateway overhead, not LLM speed.

---

## 16. Decision log (starter; extend as you decide)

| Decision | Choice | Alternative | Reason |
|---|---|---|---|
| Framework | FastAPI | Flask, Go | Async, typed, fast to build |
| Rate limiter store | Redis token bucket (Lua) | In-memory; fixed window | Multi-instance, atomic, burst-friendly |
| DB | Postgres | SQLite, Mongo | Relational data, partitioning, strong consistency for audit |
| Key hash | SHA-256 | bcrypt | High-entropy keys; per-request speed |
| PII | Regex + checksums | NER | Predictable, testable; NER later |
| Sensitive handling | Local/approved only | Redact and send anywhere | Defense in depth |
| Check failure | Fail-closed | Fail-open | Compliance over availability |
| Streaming failover | Before first chunk only | Buffer and retry | Preserves streaming UX |
| Breaker state | Per-instance | Shared in Redis | Simplicity for MVP |
| Audit | Metadata only | Store redacted text | Smaller leak surface |
| Audit writes | Async batch queue | Synchronous insert | Keeps overhead low; documented loss window |
| Metrics | Prometheus + Grafana | Datadog | Free, standard |
| Load tool | k6 | Locust | Good scenarios, simple thresholds |
| Repo model | Monorepo, feature branches + PRs | Direct pushes | Two contributors, review habit |

---

## 17. Folder structure

```
bfsillmgateway/
  app/
    main.py
    config.py
    logging_setup.py
    middleware.py
    api/            chat.py  models.py  admin.py  health.py  metrics.py  mock_control.py
    schemas/        openai.py  errors.py  admin.py
    services/       chat_service.py  admin_service.py  audit_service.py
    repositories/   teams.py  keys.py  usage.py  audit.py  redis_store.py
    core/
      pii/          detectors.py  validators.py  redactor.py
      injection/    rules.py  engine.py
      routing/      classify.py  router.py
      ratelimit/    token_bucket.py  token_bucket.lua
      resilience/   retry.py  breaker.py  deadline.py
    providers/      base.py  mock.py  ollama.py  openai.py  anthropic.py  registry.py
    db/             session.py  models.py  migrations/ (alembic)
    observability/  metrics.py  request_context.py
  config/           injection_rules.yaml  prices.yaml  routing.yaml
  tests/            unit/  integration/  compliance/  failure/  fixtures/pii_corpus/
  loadtest/         steady.js  ramp.js  failover.js  streaming.js  mixed.js  README.md
  infra/            prometheus/prometheus.yml  grafana/dashboards/  grafana/provisioning/
  scripts/          create_team.py  seed.py  export_audit.py
  docs/             spec.md  decisions.md  interfaces.md  architecture.md  runbook.md
  docker/           Dockerfile
  docker-compose.yml  Makefile  pyproject.toml  .github/copilot-instructions.md  README.md  .env.example
  .github/          workflows/ci.yml  pull_request_template.md
```

---

## 18. Interfaces between contributors

Agree these in Week 1, put them in `docs/interfaces.md`, and change them only by PR with both approving.

```python
# providers/base.py  (Contributor A)
@dataclass
class ChatRequest:
    messages: list[dict]          # already redacted
    model_alias: str
    max_tokens: int | None
    temperature: float | None
    stream: bool
    request_id: str

@dataclass
class ChatResult:
    text: str
    prompt_tokens: int
    completion_tokens: int
    finish_reason: str
    provider: str

class ProviderError(Exception):
    retryable: bool
    status: int | None
    retry_after: float | None

class Provider(Protocol):
    name: str
    is_local: bool
    approved: bool
    async def complete(self, req: ChatRequest) -> ChatResult: ...
    def stream(self, req: ChatRequest) -> AsyncIterator[str]: ...   # raises ProviderError before first chunk if it fails to start
    async def healthy(self) -> bool: ...
```
```python
# core/pii/redactor.py  (Contributor B)
@dataclass
class Finding:
    type: str          # PAN, AADHAAR, CARD, ACCOUNT, IFSC, PHONE, EMAIL
    start: int
    end: int
    placeholder: str   # never contains the original value

@dataclass
class RedactionResult:
    messages: list[dict]       # redacted copy
    findings: list[Finding]
    types: list[str]
    count: int

def redact(messages: list[dict]) -> RedactionResult: ...   # raises PIIError on internal failure (caller fails closed)
```
```python
# core/routing/router.py  (shared seam)
class Sensitivity(Enum): STANDARD = "standard"; SENSITIVE = "sensitive"

def classify(result: RedactionResult, injection_flagged: bool, client_hint: Sensitivity | None) -> Sensitivity: ...

def eligible_providers(sensitivity: Sensitivity, registry: ProviderRegistry, breakers: BreakerSet) -> list[Provider]: ...
```
```python
# core/ratelimit/token_bucket.py  (Contributor B)
@dataclass
class LimitDecision:
    allowed: bool
    retry_after: float

async def check(team_id: UUID, rpm: int, burst: int) -> LimitDecision: ...
```

Suggested split: **A** = auth, providers, fallback/retry/breaker, streaming, load test. **B** = PII, classification, audit and CSV, rate limit and budget, injection rules. **Shared** = routing seam, Prometheus/Grafana, README, decision log. Each person reviews the other's PRs.

---

## 19. Plan and definition of done

### Day 1 (one person)
Skeleton, compose with Postgres and Redis, `/health/*`, request ID, logging, CI, `.github/copilot-instructions.md`, PR template, `docs/interfaces.md` placeholders.
Done when: `docker compose up` gives ready=200; CI green on a PR; both contributors can clone and run.

### Week 1: foundation and the happy path
- A: auth (hashed keys), admin create team/key, provider interface, mock provider, non-streaming proxy, `/v1/models`.
- B: PII detectors + validators + redactor with corpus tests; classifier; DB models + migrations; audit table + writer.
- Shared: agree interfaces; metrics skeleton.
- **Done when:** FR-01, 03, 04, 05, 06, 07, 19, 21 pass their acceptance tests; a request with a PAN is redacted before it reaches the mock provider (proved by the capturing-provider test); an audit row exists for it with no text.

### Week 2: resilience and routing
- A: retry + backoff + jitter, circuit breaker, fallback chain, SSE streaming and the failover rule, Ollama adapter, OpenAI and Anthropic adapters (can be written and tested against recorded fakes; no spend needed).
- B: sensitivity routing wired in, Redis token bucket (Lua), budgets and usage, CSV export, injection rules.
- **Done when:** FR-02, 08, 09, 10, 11, 12, 13, 14, 15, 16, 17, 22 pass; killing the mock primary shifts traffic and sensitive traffic never reaches a cloud provider during that failover; unit tests for breaker and bucket pass.

### Week 3: prove it
- Prometheus metrics, Grafana dashboard (8 panels), failure-injection tests (Redis, Postgres, Ollama), k6 scenarios, tune, run on a clean machine, final README with architecture diagram, measured results table, limitations, "why not LiteLLM", demo script and a recorded demo; add real-provider run with a few dollars of credit.
- **Done when:** NFR-01 to NFR-05 measured and reported honestly; fresh clone runs in <= 5 min; both contributors can explain every module; resume bullets use only measured numbers.

### Cut order if behind
1. Grafana polish, 2. injection rules (keep simple list), 3. Anthropic/OpenAI live runs, 4. admin extras. **Never cut:** tests, load test, redaction, failover.

---

## 20. Risks

| Risk | Impact | Mitigation |
|---|---|---|
| Scope too large for 3 weeks | Half-built project | Weekly cut order above; MVP-first |
| Code generated but not understood | Fails interview | PR template "I can explain this"; each person reviews the other's work; explain-back sessions |
| Regex PII misses cases | False sense of safety | Sensitivity routing, labeled corpus, state recall, NER roadmap |
| Laptop cannot hit target req/s | Weak numbers | Report measured numbers and the hardware; tune workers; target is not a claim |
| Streaming edge cases | Bugs in demo | Dedicated tests; the "before first chunk" rule keeps it simple |
| Ollama too heavy on the laptop | Demo blocked | Use a small model; `mock-local` stands in |
| Two contributors conflicting | Merge pain | Branch per task, small PRs, agreed interfaces |
| Overclaiming | Credibility loss | Call it "built to demonstrate gateway fundamentals for regulated teams", not production-ready |

---

## 21. Resolved and open questions
1. **Resolved:** Sensitive requests go only to providers flagged `local` or `approved`; no cloud provider is flagged `approved` in the MVP.
2. **Resolved:** Reject requests when audit cannot be written; a local spool is deferred.
3. **Resolved:** Use USD with a static price table.
4. **Open:** Which of you owns which half (section 18 is a suggestion)?
5. **Resolved:** CI uses mocks only; real-provider runs are manual and opt-in.
