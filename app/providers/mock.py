"""In-memory mock provider used for local development and tests."""

import asyncio
import random
from collections.abc import AsyncIterator
from dataclasses import dataclass

from app.providers.base import ChatRequest, ChatResult, ProviderError


@dataclass(frozen=True)
class MockSettings:
    latency_ms: int = 0
    error_rate: float = 0.0
    down: bool = False


class MockProvider:
    def __init__(
        self, name: str, *, is_local: bool, approved: bool = False
    ) -> None:
        self.name = name
        self.is_local = is_local
        self.approved = approved
        self.enabled = True
        self.settings = MockSettings()

    def set_settings(
        self,
        *,
        latency_ms: int | None = None,
        error_rate: float | None = None,
        down: bool | None = None,
    ) -> MockSettings:
        current = self.settings
        self.settings = MockSettings(
            latency_ms=current.latency_ms if latency_ms is None else latency_ms,
            error_rate=current.error_rate if error_rate is None else error_rate,
            down=current.down if down is None else down,
        )
        return self.settings

    async def complete(self, req: ChatRequest) -> ChatResult:
        settings = self.settings
        if settings.latency_ms:
            await asyncio.sleep(settings.latency_ms / 1000)
        if settings.down or random.random() < settings.error_rate:
            raise ProviderError("Mock provider is unavailable", retryable=True, status=503)

        last_user_message = next(
            (
                message["content"]
                for message in reversed(req.messages)
                if message["role"] == "user"
            ),
            "",
        )
        answer = f"Mock response: {last_user_message}" if last_user_message else "Mock response"
        # A word count is deterministic and sufficient for this provider-free prototype.
        prompt_tokens = sum(len(message["content"].split()) for message in req.messages)
        completion_tokens = len(answer.split())
        return ChatResult(
            text=answer,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            finish_reason="stop",
            provider=self.name,
        )

    def stream(self, req: ChatRequest) -> AsyncIterator[str]:
        raise ProviderError("Streaming is not supported by the mock provider")

    async def healthy(self) -> bool:
        return not self.settings.down


mock_cloud = MockProvider("mock-cloud", is_local=False)
mock_local = MockProvider("mock-local", is_local=True, approved=True)


def set_mock_settings(
    *,
    latency_ms: int | None = None,
    error_rate: float | None = None,
    down: bool | None = None,
) -> MockSettings:
    """Update the shared cloud mock so the dev control route takes effect immediately."""
    return mock_cloud.set_settings(
        latency_ms=latency_ms,
        error_rate=error_rate,
        down=down,
    )
