# Provider interface

This is the text-only provider contract from spec section 18. Implementations are intentionally
deferred.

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
    async def complete(self, req: ChatRequest) -> ChatResult: ...
    def stream(self, req: ChatRequest) -> AsyncIterator[str]: ...
    async def healthy(self) -> bool: ...
```
