# Provider interface

This is the provider contract from spec section 18.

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

@dataclass
class ProviderStreamChunk:
    content: str = ""
    finish_reason: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None

class ProviderError(Exception):
    retryable: bool
    status: int | None
    retry_after: float | None

class Provider(Protocol):
    name: str
    is_local: bool
    approved: bool
    async def complete(self, req: ChatRequest) -> ChatResult: ...
    # Strings are content deltas; structured chunks may also provide finish/usage metadata.
    def stream(self, req: ChatRequest) -> AsyncIterator[str | ProviderStreamChunk]: ...
    async def healthy(self) -> bool: ...
```
