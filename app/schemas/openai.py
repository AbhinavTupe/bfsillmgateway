"""Request and response schemas for the initial OpenAI-compatible API."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ChatMessage(BaseModel):
    role: Literal["system", "developer", "user", "assistant", "tool", "function"]
    content: str


class ChatCompletionRequest(BaseModel):
    model: str = Field(min_length=1)
    messages: list[ChatMessage] = Field(min_length=1)
    max_tokens: int | None = Field(default=None, gt=0)
    temperature: float | None = Field(default=None, ge=0, le=2)
    stream: bool = False

    model_config = ConfigDict(extra="ignore")


class MockControlRequest(BaseModel):
    provider: Literal["mock-cloud", "mock-local"] = "mock-cloud"
    latency_ms: int | None = Field(default=None, ge=0)
    error_rate: float | None = Field(default=None, ge=0, le=1)
    down: bool | None = None
    fail_count: int | None = Field(default=None, ge=0)
    fail_always: bool | None = None
    stream_fail_before_first_chunk: bool | None = None
    stream_fail_after_chunks: int | None = Field(default=None, ge=0)
    stream_first_chunk_delay_ms: int | None = Field(default=None, ge=0)
    stream_chunk_delay_ms: int | None = Field(default=None, ge=0)
    reset_breaker: bool = False

    model_config = ConfigDict(extra="forbid")
