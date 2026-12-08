"""Unit tests for non-streaming chat completions and the mock provider."""

import asyncio
from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.api.auth import AuthenticatedTeam, require_team_key
from app.config import get_settings
from app.main import create_app
from app.providers.mock import set_mock_settings


@pytest_asyncio.fixture
async def chat_client(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[AsyncClient]:
    monkeypatch.setenv("ADMIN_TOKEN", "test-admin-token")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    get_settings.cache_clear()
    set_mock_settings(latency_ms=0, error_rate=0, down=False)
    app = create_app()

    async def authenticated_team() -> AuthenticatedTeam:
        return AuthenticatedTeam(id=uuid4(), name="unit-test")

    app.dependency_overrides[require_team_key] = authenticated_team
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield client
    app.dependency_overrides.clear()
    set_mock_settings(latency_ms=0, error_rate=0, down=False)
    get_settings.cache_clear()


@pytest.mark.parametrize("model", ["default", "fast"])
async def test_chat_completion_shape_and_model_alias(chat_client, model: str) -> None:
    response = await chat_client.post(
        "/v1/chat/completions",
        json={
            "model": model,
            "messages": [{"role": "user", "content": "hello there"}],
            "ignored_option": True,
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["id"].startswith("chatcmpl-")
    assert body["object"] == "chat.completion"
    assert body["model"] == model
    assert body["choices"] == [
        {
            "index": 0,
            "message": {"role": "assistant", "content": "Mock response: hello there"},
            "finish_reason": "stop",
        }
    ]
    assert body["usage"]["prompt_tokens"] == 2
    assert body["usage"]["completion_tokens"] == 4
    assert body["usage"]["total_tokens"] == 6
    assert response.headers["X-Gateway-Provider"] == "mock-cloud"


async def test_streaming_is_rejected_with_openai_error(chat_client) -> None:
    response = await chat_client.post(
        "/v1/chat/completions",
        json={
            "model": "default",
            "messages": [{"role": "user", "content": "hello"}],
            "stream": True,
        },
    )

    assert response.status_code == 400
    assert response.json()["error"]["type"] == "invalid_request"
    assert response.json()["error"]["request_id"] == response.headers["X-Request-ID"]


@pytest.mark.parametrize(
    "content",
    [
        b'{"model":"default","messages":[]}',
        b'{"model":"default","messages":[{"role":"invalid","content":"hello"}]}',
        b"not-json",
    ],
)
async def test_invalid_body_returns_openai_error(chat_client, content: bytes) -> None:
    response = await chat_client.post(
        "/v1/chat/completions",
        content=content,
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 400
    assert response.json()["error"]["type"] == "invalid_request"
    assert response.json()["error"]["request_id"] == response.headers["X-Request-ID"]


async def test_unknown_model_alias_returns_invalid_request(chat_client) -> None:
    response = await chat_client.post(
        "/v1/chat/completions",
        json={"model": "other", "messages": [{"role": "user", "content": "hello"}]},
    )

    assert response.status_code == 400
    assert response.json()["error"]["type"] == "invalid_request"


async def test_models_returns_logical_aliases(chat_client) -> None:
    response = await chat_client.get("/v1/models")

    assert response.status_code == 200
    assert [model["id"] for model in response.json()["data"]] == ["default", "fast"]


async def test_mock_failure_toggle_returns_upstream_error(chat_client) -> None:
    control = await chat_client.post(
        "/mock/control",
        headers={"Authorization": "Bearer test-admin-token"},
        json={"down": True},
    )
    response = await chat_client.post(
        "/v1/chat/completions",
        json={"model": "default", "messages": [{"role": "user", "content": "hello"}]},
    )

    assert control.status_code == 200
    assert control.json()["down"] is True
    assert response.status_code == 502
    assert response.json()["error"]["type"] == "upstream_error"
    assert response.json()["error"]["request_id"] == response.headers["X-Request-ID"]


async def test_mock_latency_setting_is_applied(chat_client) -> None:
    control = await chat_client.post(
        "/mock/control",
        headers={"Authorization": "Bearer test-admin-token"},
        json={"latency_ms": 40},
    )
    started = asyncio.get_running_loop().time()
    response = await chat_client.post(
        "/v1/chat/completions",
        json={"model": "default", "messages": [{"role": "user", "content": "hello"}]},
    )
    elapsed = asyncio.get_running_loop().time() - started

    assert control.status_code == 200
    assert response.status_code == 200
    assert elapsed >= 0.035


async def test_chat_rejects_missing_and_wrong_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ADMIN_TOKEN", "test-admin-token")
    get_settings.cache_clear()
    app = create_app()
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            for headers in ({}, {"Authorization": "Bearer wrong-key"}):
                response = await client.post(
                    "/v1/chat/completions",
                    headers=headers,
                    json={
                        "model": "default",
                        "messages": [{"role": "user", "content": "hello"}],
                    },
                )
                assert response.status_code == 401
                assert response.json()["error"]["type"] == "invalid_api_key"
                assert response.json()["error"]["request_id"] == response.headers["X-Request-ID"]
    get_settings.cache_clear()
