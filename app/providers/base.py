"""Shared provider request, result, and error interfaces."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol


@dataclass
class ChatRequest:
    messages: list[dict]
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
    def __init__(
        self,
        message: str,
        *,
        retryable: bool = False,
        status: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.status = status
        self.retry_after = retry_after


class Provider(Protocol):
    name: str
    is_local: bool
    approved: bool
    enabled: bool

    async def complete(self, req: ChatRequest) -> ChatResult: ...

    def stream(self, req: ChatRequest) -> AsyncIterator[str | ProviderStreamChunk]: ...

    async def healthy(self) -> bool: ...
