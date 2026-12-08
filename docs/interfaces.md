# Contributor interfaces

The provider interface below is implemented from spec section 18. Streaming remains part of the
provider contract but is not exposed by the current chat endpoint. The remaining contracts are
proposals and are outside this task.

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
) -> list[Provider]: ...
```

`eligible_providers` skips disabled providers and preserves the standard ordering
`mock-cloud`, then `mock-local`. Sensitive requests include only providers marked local or
approved. The chat endpoint currently checks health and calls only the first eligible provider;
it does not retry or fall back.

## `core/ratelimit/token_bucket.py` (Contributor B)

```python
@dataclass
class LimitDecision:
    allowed: bool
    retry_after: float

async def check(team_id: UUID, rpm: int, burst: int) -> LimitDecision: ...
```
