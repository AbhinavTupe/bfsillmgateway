"""In-memory mock provider used for local development and tests."""

import asyncio
import random
import threading
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Literal

from app.config import get_settings
from app.providers.base import ChatRequest, ChatResult, ProviderError, ProviderStreamChunk


@dataclass(frozen=True)
class MockSettings:
    latency_ms: int = 0
    error_rate: float = 0.0
    down: bool = False
    fail_count: int = 0
    fail_always: bool = False
    stream_fail_before_first_chunk: bool = False
    stream_fail_after_chunks: int = 0
    stream_first_chunk_delay_ms: int = 0
    stream_chunk_delay_ms: int = 0


class MockProvider:
    def __init__(
        self, name: str, *, is_local: bool, approved: bool = False
    ) -> None:
        self.name = name
        self.is_local = is_local
        self.approved = approved
        self.enabled = True
        self.settings = MockSettings()
        self._settings_lock = threading.Lock()

    def set_settings(
        self,
        *,
        latency_ms: int | None = None,
        error_rate: float | None = None,
        down: bool | None = None,
        fail_count: int | None = None,
        fail_always: bool | None = None,
        stream_fail_before_first_chunk: bool | None = None,
        stream_fail_after_chunks: int | None = None,
        stream_first_chunk_delay_ms: int | None = None,
        stream_chunk_delay_ms: int | None = None,
    ) -> MockSettings:
        with self._settings_lock:
            current = self.settings
            self.settings = MockSettings(
                latency_ms=current.latency_ms if latency_ms is None else latency_ms,
                error_rate=current.error_rate if error_rate is None else error_rate,
                down=current.down if down is None else down,
                fail_count=current.fail_count if fail_count is None else fail_count,
                fail_always=current.fail_always if fail_always is None else fail_always,
                stream_fail_before_first_chunk=(
                    current.stream_fail_before_first_chunk
                    if stream_fail_before_first_chunk is None
                    else stream_fail_before_first_chunk
                ),
                stream_fail_after_chunks=(
                    current.stream_fail_after_chunks
                    if stream_fail_after_chunks is None
                    else stream_fail_after_chunks
                ),
                stream_first_chunk_delay_ms=(
                    current.stream_first_chunk_delay_ms
                    if stream_first_chunk_delay_ms is None
                    else stream_first_chunk_delay_ms
                ),
                stream_chunk_delay_ms=(
                    current.stream_chunk_delay_ms
                    if stream_chunk_delay_ms is None
                    else stream_chunk_delay_ms
                ),
            )
            return self.settings

    async def complete(self, req: ChatRequest) -> ChatResult:
        with self._settings_lock:
            settings = self.settings
            fail_once = settings.fail_count > 0
            if fail_once:
                self.settings = MockSettings(
                    latency_ms=settings.latency_ms,
                    error_rate=settings.error_rate,
                    down=settings.down,
                    fail_count=settings.fail_count - 1,
                    fail_always=settings.fail_always,
                    stream_fail_before_first_chunk=settings.stream_fail_before_first_chunk,
                    stream_fail_after_chunks=settings.stream_fail_after_chunks,
                    stream_first_chunk_delay_ms=settings.stream_first_chunk_delay_ms,
                    stream_chunk_delay_ms=settings.stream_chunk_delay_ms,
                )
        if settings.latency_ms:
            await asyncio.sleep(settings.latency_ms / 1000)
        if (
            settings.down
            or settings.fail_always
            or fail_once
            or random.random() < settings.error_rate
        ):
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

    def stream(self, req: ChatRequest) -> AsyncIterator[str | ProviderStreamChunk]:
        with self._settings_lock:
            settings = self.settings

        async def chunks() -> AsyncIterator[str | ProviderStreamChunk]:
            if settings.latency_ms:
                await asyncio.sleep(settings.latency_ms / 1000)
            if settings.stream_first_chunk_delay_ms:
                await asyncio.sleep(settings.stream_first_chunk_delay_ms / 1000)
            if (
                settings.down
                or settings.fail_always
                or settings.stream_fail_before_first_chunk
                or random.random() < settings.error_rate
            ):
                raise ProviderError(
                    "Mock provider stream is unavailable", retryable=True, status=503
                )

            last_user_message = next(
                (
                    message["content"]
                    for message in reversed(req.messages)
                    if message["role"] == "user"
                ),
                "",
            )
            answer = f"Mock response: {last_user_message}" if last_user_message else "Mock response"
            chunk_size = get_settings().mock_stream_chunk_size
            for index, start in enumerate(range(0, len(answer), chunk_size)):
                if index and settings.stream_chunk_delay_ms:
                    await asyncio.sleep(settings.stream_chunk_delay_ms / 1000)
                yield answer[start : start + chunk_size]
                if (
                    settings.stream_fail_after_chunks > 0
                    and index + 1 >= settings.stream_fail_after_chunks
                ):
                    raise ProviderError(
                        "Mock provider stream failed", retryable=True, status=503
                    )

        return chunks()

    async def healthy(self) -> bool:
        with self._settings_lock:
            return not self.settings.down


mock_cloud = MockProvider("mock-cloud", is_local=False)
mock_local = MockProvider("mock-local", is_local=True, approved=True)
_MOCK_PROVIDERS = {"mock-cloud": mock_cloud, "mock-local": mock_local}


def set_mock_settings(
    provider: Literal["mock-cloud", "mock-local"] = "mock-cloud",
    *,
    latency_ms: int | None = None,
    error_rate: float | None = None,
    down: bool | None = None,
    fail_count: int | None = None,
    fail_always: bool | None = None,
    stream_fail_before_first_chunk: bool | None = None,
    stream_fail_after_chunks: int | None = None,
    stream_first_chunk_delay_ms: int | None = None,
    stream_chunk_delay_ms: int | None = None,
) -> MockSettings:
    """Update a named mock provider for development controls and tests."""
    return _MOCK_PROVIDERS[provider].set_settings(
        latency_ms=latency_ms,
        error_rate=error_rate,
        down=down,
        fail_count=fail_count,
        fail_always=fail_always,
        stream_fail_before_first_chunk=stream_fail_before_first_chunk,
        stream_fail_after_chunks=stream_fail_after_chunks,
        stream_first_chunk_delay_ms=stream_first_chunk_delay_ms,
        stream_chunk_delay_ms=stream_chunk_delay_ms,
    )
