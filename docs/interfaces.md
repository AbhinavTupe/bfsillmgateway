# Contributor interfaces

The provider interface below is implemented from spec section 18. Streaming remains part of the
provider contract but is not exposed by the current chat endpoint. Rate limiting and monthly spend
tracking are also implemented; the other contracts remain proposals.

## `providers/base.py` (Contributor A)

```python
@dataclass
class ChatRequest:
    messages: list[dict]  # already redacted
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
    enabled: bool
    async def complete(self, req: ChatRequest) -> ChatResult: ...
    def stream(self, req: ChatRequest) -> AsyncIterator[str]: ...
    async def healthy(self) -> bool: ...
```

Real provider adapters are configured from environment-backed settings and registered during
application lifespan. Ollama and OpenAI share the OpenAI-compatible adapter; Anthropic uses the
Messages API adapter. The provider registry retains both mock providers when real providers are
absent. Cloud providers require an API key and are not approved for SENSITIVE requests unless
their explicit approval flag is enabled; Ollama is local and approved.

Streaming adapters emit string content deltas followed by a `ProviderStreamChunk` carrying
available usage and finish-reason metadata. Adapter HTTP failures become generic `ProviderError`
instances: timeouts, connection failures, 429, and 5xx are retryable; other 4xx responses are not.

## `core/pii/redactor.py` (Contributor B)

```python
@dataclass
class Finding:
    type: str  # PAN, AADHAAR, CARD, ACCOUNT, IFSC, PHONE, EMAIL
    start: int
    end: int
    placeholder: str  # never contains the original value

@dataclass
class RedactionResult:
    messages: list[dict]  # redacted copy
    findings: list[Finding]
    types: list[str]
    count: int

def redact(messages: list[dict]) -> RedactionResult: ...
```

## `core/routing/router.py` (shared seam)

```python
class Sensitivity(Enum):
    STANDARD = "standard"
    SENSITIVE = "sensitive"

def classify(
    result: RedactionResult,
    injection_flagged: bool,
    client_hint: Sensitivity | None,
) -> Sensitivity: ...

def eligible_providers(
    sensitivity: Sensitivity,
    registry: ProviderRegistry,
    breakers: CircuitBreakerRegistry,
) -> list[Provider]: ...
```

`eligible_providers` skips disabled providers and open breakers and preserves the standard
ordering `mock-cloud`, then `mock-local`. Sensitive requests include only providers marked
local or approved. Chat checks health, executes with bounded retries, and fails over only within
that returned eligible list. A half-open breaker admits one concurrent probe.

`core/injection.check(messages)` returns an `InjectionResult` with action (`none`, `flagged`, or
`blocked`), stable `rule_ids`, and weighted `score`. The chat endpoint runs it after rate-limit
and budget checks but before redaction; `flagged` is supplied as `injection_flagged=True` to
`classify` and therefore forces SENSITIVE routing. A checker exception is treated the same way
for routing, with no exception details recorded. `blocked` is rejected before classification or
provider selection.

## Audit logging

`app.audit.AuditEvent` contains metadata only: event ID/time, request and team IDs, API-key
prefix, model alias, provider, sensitivity, redaction counts by type, final status/error code,
latency, token counts, estimated `cost_usd`, streaming state, total `attempts`, and ordered
`providers_tried` names (each provider listed once, even when retried). It deliberately has no prompt,
response, or matched PII fields. `AuditWriter.reserve(event)` reserves bounded capacity after
authentication and before routing/provider calls; `complete(reservation)` queues the finalized
event. The writer persists asynchronously in batches and stops after a failed batch, causing
subsequent chat requests to fail closed with `503 audit_unavailable`.

Admins use `GET /admin/audit` for paginated JSON and `GET /admin/audit/export.csv` for a
chunked CSV export. Both accept `team_id`, `from`, `to`, `sensitivity`, `limit` (maximum 1000),
and `offset`; CSV exports all matching rows unless `limit` is supplied. Admin routes require
the admin bearer token and never accept team API keys. The final audit columns are `injection_action`, `injection_rule_ids`, `attempts`, and
`providers_tried`, after the existing `cost_usd` column. Neither prompt text nor matched
fragments are stored.

## `core/ratelimit/token_bucket.py` (Contributor B)

```python
@dataclass
class LimitDecision:
    allowed: bool
    remaining: int
    retry_after: float
    degraded: bool = False

async def check(team_id: UUID, rpm: int, burst: int) -> LimitDecision: ...
```

Chat responses report `X-RateLimit-Limit` as the bucket `burst` capacity and
`X-RateLimit-Remaining` as floored whole tokens left (bounded to `0..Limit`); 429 responses retain
`Retry-After`.
