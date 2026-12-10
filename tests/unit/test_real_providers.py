"""Contract, safety, and opt-in live tests for real provider adapters."""

import json
import logging
import os
from collections.abc import AsyncIterator

import httpx
import pytest

from app.config import Settings, get_settings
from app.core.resilience import CircuitBreakerRegistry
from app.core.routing.router import Sensitivity, eligible_providers
from app.providers.anthropic import AnthropicProvider
from app.providers.base import ChatRequest, ChatResult, ProviderError, ProviderStreamChunk
from app.providers.mock import MockProvider
from app.providers.openai_compat import OpenAICompatibleProvider
from app.providers.registry import (
    ProviderRegistry,
    register_configured_providers,
)

_REQUEST = ChatRequest(
    messages=[{"role": "user", "content": "hello"}],
    model_alias="default",
    max_tokens=16,
    temperature=None,
    stream=False,
    request_id="provider-test",
)

_OPENAI_STREAM = (
    b'data: {"choices":[{"delta":{"content":"Hi"},"finish_reason":null}]}\n\n'
    b'data: {"choices":[{"delta":{"content":"!"},"finish_reason":null}]}\n\n'
    b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
    b'data: {"choices":[],"usage":{"prompt_tokens":3,"completion_tokens":2}}\n\n'
    b"data: [DONE]\n\n"
)

_ANTHROPIC_STREAM = (
    b'event: message_start\n'
    b'data: {"type":"message_start","message":{"usage":{"input_tokens":3}}}\n\n'
    b'event: content_block_delta\n'
    b'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"Hi"}}\n\n'
    b'event: content_block_delta\n'
    b'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"!"}}\n\n'
    b'event: message_delta\n'
    b'data: {"type":"message_delta","delta":{"stop_reason":"end_turn"},'
    b'"usage":{"output_tokens":2}}\n\n'
    b'event: message_stop\n'
    b'data: {"type":"message_stop"}\n\n'
)


class FragmentedStream(httpx.AsyncByteStream):
    def __init__(self, value: bytes) -> None:
        self.value = value

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for offset in range(0, len(self.value), 7):
            yield self.value[offset : offset + 7]

    async def aclose(self) -> None:
        return


def _adapter(kind: str, client: httpx.AsyncClient):
    if kind == "openai":
        return OpenAICompatibleProvider(
            name="openai",
            base_url="https://provider.test/v1",
            api_key="openai-test-secret",
            is_local=False,
            approved=False,
            models={"default": "gpt-test"},
            client=client,
        )
    return AnthropicProvider(
        base_url="https://provider.test/v1",
        api_key="anthropic-test-secret",
        approved=False,
        models={"default": "claude-test"},
        default_max_tokens=64,
        client=client,
    )


@pytest.mark.parametrize("kind", ["mock", "openai", "anthropic"])
async def test_provider_contract_complete_and_stream_usage(kind: str) -> None:
    if kind == "mock":
        provider = MockProvider("mock-contract", is_local=False)
        result = await provider.complete(_REQUEST)
        assert isinstance(result, ChatResult)
        assert result.provider == "mock-contract"
        assert result.prompt_tokens > 0
        assert result.completion_tokens > 0
        assert result.finish_reason == "stop"
        chunks = [chunk async for chunk in provider.stream(_REQUEST)]
        assert "".join(item for item in chunks if isinstance(item, str)).startswith(
            "Mock response:"
        )
        return

    stream_body = _OPENAI_STREAM if kind == "openai" else _ANTHROPIC_STREAM

    async def handler(request: httpx.Request) -> httpx.Response:
        if json.loads(request.content).get("stream"):
            return httpx.Response(200, stream=FragmentedStream(stream_body))
        if kind == "openai":
            payload = {
                "choices": [
                    {
                        "message": {"content": "Hi!"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2},
            }
        else:
            payload = {
                "content": [{"type": "text", "text": "Hi!"}],
                "usage": {"input_tokens": 3, "output_tokens": 2},
                "stop_reason": "end_turn",
            }
        return httpx.Response(200, json=payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = _adapter(kind, client)
        result = await provider.complete(_REQUEST)
        assert result == ChatResult(
            text="Hi!",
            prompt_tokens=3,
            completion_tokens=2,
            finish_reason="stop" if kind == "openai" else "end_turn",
            provider=kind,
        )

        streamed = [chunk async for chunk in provider.stream(_REQUEST)]
    content = [chunk for chunk in streamed if isinstance(chunk, str)]
    assert content == ["Hi", "!"]
    metadata = [
        chunk for chunk in streamed if isinstance(chunk, ProviderStreamChunk)
    ]
    assert metadata[-1] == ProviderStreamChunk(
        finish_reason="stop" if kind == "openai" else "end_turn",
        prompt_tokens=3,
        completion_tokens=2,
    )


@pytest.mark.parametrize("kind", ["openai", "anthropic"])
@pytest.mark.parametrize(
    ("failure", "retryable", "status"),
    [
        ("timeout", True, None),
        ("connect", True, None),
        (429, True, 429),
        (500, True, 500),
        (400, False, 400),
        (401, False, 401),
    ],
)
async def test_provider_error_mapping_is_generic_and_not_logged(
    kind: str,
    failure: int | str,
    retryable: bool,
    status: int | None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = "upstream-body-key-and-prompt"

    async def handler(request: httpx.Request) -> httpx.Response:
        if failure == "timeout":
            raise httpx.ReadTimeout(secret, request=request)
        if failure == "connect":
            raise httpx.ConnectError(secret, request=request)
        return httpx.Response(
            int(failure),
            text=secret,
            headers={"Retry-After": "1"} if failure == 429 else None,
        )

    caplog.set_level(logging.DEBUG)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = _adapter(kind, client)
        with pytest.raises(ProviderError) as caught:
            await provider.complete(_REQUEST)

    assert caught.value.retryable is retryable
    assert caught.value.status == status
    assert secret not in str(caught.value)
    assert secret not in caplog.text
    if failure == 429:
        assert caught.value.retry_after == 1


async def test_provider_auth_headers_are_sent_but_not_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    observed: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        observed.append(request)
        if request.url.path.endswith("/messages"):
            return httpx.Response(
                200,
                json={
                    "content": [{"type": "text", "text": "ok"}],
                    "usage": {"input_tokens": 1, "output_tokens": 1},
                    "stop_reason": "end_turn",
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": "ok"}, "finish_reason": "stop"}
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            },
        )

    caplog.set_level(logging.DEBUG)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await _adapter("openai", client).complete(_REQUEST)
        await _adapter("anthropic", client).complete(_REQUEST)

    assert observed[0].headers["Authorization"] == "Bearer openai-test-secret"
    assert observed[1].headers["x-api-key"] == "anthropic-test-secret"
    assert observed[1].headers["anthropic-version"] == "2023-06-01"
    assert "openai-test-secret" not in caplog.text
    assert "anthropic-test-secret" not in caplog.text


async def test_anthropic_maps_system_message_and_requires_default_max_tokens() -> None:
    observed: list[dict] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        observed.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "content": [{"type": "text", "text": "ok"}],
                "usage": {"input_tokens": 1, "output_tokens": 1},
                "stop_reason": "end_turn",
            },
        )

    request = ChatRequest(
        messages=[
            {"role": "system", "content": "system guidance"},
            {"role": "user", "content": "hello"},
        ],
        model_alias="default",
        max_tokens=None,
        temperature=None,
        stream=False,
        request_id="system-map",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await _adapter("anthropic", client).complete(request)

    assert observed == [
        {
            "model": "claude-test",
            "messages": [{"role": "user", "content": "hello"}],
            "system": "system guidance",
            "max_tokens": 64,
            "stream": False,
        }
    ]


async def test_provider_registration_and_sensitive_eligibility(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    breakers = CircuitBreakerRegistry(failure_threshold=5, cooldown_seconds=10)
    registry = ProviderRegistry()
    monkeypatch.setattr("app.providers.registry.registry", registry)
    no_secrets = Settings(ollama_enabled=False, openai_api_key="", anthropic_api_key="")
    register_configured_providers(client, no_secrets, breakers)
    assert registry.list() == []

    configured = Settings(
        ollama_enabled=True,
        openai_api_key="test-openai-key",
        anthropic_api_key="test-anthropic-key",
    )
    register_configured_providers(client, configured, breakers)
    by_name = {provider.name: provider for provider in registry.list()}
    assert set(by_name) == {"ollama", "openai", "anthropic"}
    assert by_name["ollama"].approved
    assert by_name["ollama"].is_local
    assert not by_name["openai"].approved
    assert not by_name["anthropic"].approved
    assert [p.name for p in eligible_providers(Sensitivity.SENSITIVE, registry)] == [
        "ollama"
    ]
    assert {p.name for p in eligible_providers(Sensitivity.STANDARD, registry)} == set(
        by_name
    )

    approved = Settings(
        openai_api_key="test-openai-key",
        anthropic_api_key="test-anthropic-key",
        openai_approved_for_sensitive=True,
        anthropic_approved_for_sensitive=True,
    )
    register_configured_providers(client, approved, breakers)
    approved_providers = registry
    assert {
        p.name for p in eligible_providers(Sensitivity.SENSITIVE, approved_providers)
    } == {"openai", "anthropic"}
    await client.aclose()


def _live_request() -> ChatRequest:
    return ChatRequest(
        messages=[{"role": "user", "content": "Reply with one word: hello"}],
        model_alias="default",
        max_tokens=16,
        temperature=0,
        stream=False,
        request_id="live-provider-test",
    )


@pytest.mark.live_provider
@pytest.mark.skipif(
    os.getenv("LIVE_OLLAMA_PROVIDER") != "true" or os.getenv("OLLAMA_ENABLED") != "true",
    reason="set LIVE_OLLAMA_PROVIDER=true and OLLAMA_ENABLED=true to call Ollama",
)
async def test_live_ollama_provider() -> None:
    settings = get_settings()
    async with httpx.AsyncClient(timeout=30) as client:
        provider = OpenAICompatibleProvider(
            name="ollama",
            base_url=os.getenv(
                "LIVE_OLLAMA_BASE_URL",
                settings.ollama_base_url.replace("host.docker.internal", "localhost"),
            ),
            api_key="",
            is_local=True,
            approved=True,
            models={"default": settings.ollama_model_default},
            client=client,
        )
        result = await provider.complete(_live_request())
    assert result.text


@pytest.mark.live_provider
@pytest.mark.skipif(
    not os.getenv("OPENAI_API_KEY") or os.getenv("LIVE_OPENAI_PROVIDER") != "true",
    reason="set OPENAI_API_KEY and LIVE_OPENAI_PROVIDER=true to call OpenAI",
)
async def test_live_openai_provider() -> None:
    settings = get_settings()
    async with httpx.AsyncClient(timeout=30) as client:
        provider = OpenAICompatibleProvider(
            name="openai",
            base_url=settings.openai_base_url,
            api_key=settings.openai_api_key,
            is_local=False,
            approved=False,
            models={"default": settings.openai_model_default},
            client=client,
        )
        result = await provider.complete(_live_request())
    assert result.text


@pytest.mark.live_provider
@pytest.mark.skipif(
    not os.getenv("ANTHROPIC_API_KEY")
    or os.getenv("LIVE_ANTHROPIC_PROVIDER") != "true",
    reason="set ANTHROPIC_API_KEY and LIVE_ANTHROPIC_PROVIDER=true to call Anthropic",
)
async def test_live_anthropic_provider() -> None:
    settings = get_settings()
    async with httpx.AsyncClient(timeout=30) as client:
        provider = AnthropicProvider(
            base_url=settings.anthropic_base_url,
            api_key=settings.anthropic_api_key,
            approved=False,
            models={"default": settings.anthropic_model_default},
            default_max_tokens=16,
            client=client,
        )
        result = await provider.complete(_live_request())
    assert result.text
