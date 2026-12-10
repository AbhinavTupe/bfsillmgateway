"""Tests for development-only mock-control access."""

import logging
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from app.config import get_settings
from app.main import create_app
from app.providers.base import ChatRequest, ProviderError
from app.providers.mock import mock_local

_ADMIN_ROUTES = [
    pytest.param(("GET", "/admin/audit", None), id="audit-list"),
    pytest.param(("GET", "/admin/audit/export.csv", None), id="audit-export"),
    pytest.param(
        (
            "POST",
            "/admin/teams",
            {"name": f"auth-test-{uuid4()}", "rpm": 60, "burst": 120},
        ),
        id="create-team",
    ),
    pytest.param(("POST", f"/admin/teams/{uuid4()}/keys", None), id="create-key"),
    pytest.param(("DELETE", f"/admin/keys/{uuid4()}", None), id="revoke-key"),
    pytest.param(
        (
            "PUT",
            f"/admin/teams/{uuid4()}/limits",
            {"rpm": 60, "burst": 120},
        ),
        id="update-limits",
    ),
    pytest.param(("GET", f"/admin/teams/{uuid4()}/usage", None), id="team-usage"),
    pytest.param(("POST", "/mock/control", {}), id="mock-control"),
]


@pytest.fixture(autouse=True)
def clear_settings_cache():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.mark.parametrize("route", _ADMIN_ROUTES)
async def test_blank_admin_token_denies_every_admin_route(
    monkeypatch, route: tuple
) -> None:
    monkeypatch.setenv("ADMIN_TOKEN", "")
    monkeypatch.setenv("MOCK_CONTROL_ENABLED", "true")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    app = create_app()
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            method, path, body = route
            for admin_token in (None, "", "   "):
                if admin_token is None:
                    monkeypatch.delenv("ADMIN_TOKEN", raising=False)
                    configured_token = ""
                else:
                    monkeypatch.setenv("ADMIN_TOKEN", admin_token)
                    configured_token = admin_token
                get_settings.cache_clear()
                headers_by_kind = (
                    {},
                    {"Authorization": "Bearer "},
                    {"Authorization": f"Bearer {uuid4().hex}"},
                    {"Authorization": ""},
                    {"Authorization": f"Bearer {configured_token}"},
                )
                for headers in headers_by_kind:
                    response = await client.request(
                        method, path, headers=headers, json=body
                    )
                    assert response.status_code in (401, 403)


async def test_blank_admin_token_emits_generic_mock_control_warning(
    monkeypatch, caplog
) -> None:
    monkeypatch.setenv("ADMIN_TOKEN", "  ")
    monkeypatch.setenv("MOCK_CONTROL_ENABLED", "true")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    app = create_app()
    with caplog.at_level(logging.WARNING, logger="app.main"):
        async with app.router.lifespan_context(app):
            pass

    assert caplog.messages.count(
        "mock control enabled but admin token unset; route will reject"
    ) == 1


async def test_non_ascii_bearer_is_rejected_when_admin_token_is_blank(
    monkeypatch,
) -> None:
    monkeypatch.setenv("ADMIN_TOKEN", "")
    monkeypatch.setenv("MOCK_CONTROL_ENABLED", "true")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    app = create_app()
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/mock/control",
                headers={"Authorization": b"Bearer \xff"},
                json={},
            )

    assert response.status_code == 401


async def test_mock_control_is_disabled_by_default(monkeypatch) -> None:
    monkeypatch.setenv("ADMIN_TOKEN", uuid4().hex)
    monkeypatch.setenv("MOCK_CONTROL_ENABLED", "false")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    app = create_app()
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post("/mock/control")

    assert response.status_code == 404


async def test_mock_control_is_hidden_outside_dev(monkeypatch) -> None:
    admin_token = uuid4().hex
    monkeypatch.setenv("ADMIN_TOKEN", admin_token)
    monkeypatch.setenv("MOCK_CONTROL_ENABLED", "true")
    monkeypatch.setenv("ENVIRONMENT", "production")
    app = create_app()
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/mock/control",
                headers={"Authorization": f"Bearer {admin_token}"},
            )

    assert response.status_code == 404


async def test_mock_control_requires_admin_token_when_enabled(monkeypatch) -> None:
    monkeypatch.setenv("ADMIN_TOKEN", uuid4().hex)
    monkeypatch.setenv("MOCK_CONTROL_ENABLED", "true")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    app = create_app()
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post("/mock/control")

    assert response.status_code == 401


async def test_mock_control_rejects_non_mock_provider(monkeypatch) -> None:
    admin_token = uuid4().hex
    monkeypatch.setenv("ADMIN_TOKEN", admin_token)
    monkeypatch.setenv("MOCK_CONTROL_ENABLED", "true")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    app = create_app()
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/mock/control",
                headers={"Authorization": f"Bearer {admin_token}"},
                json={"provider": "ollama", "fail_always": True},
            )

    assert response.status_code == 400


async def test_nonblank_admin_token_accepts_only_matching_bearer(monkeypatch) -> None:
    admin_token = uuid4().hex
    wrong_token = uuid4().hex
    monkeypatch.setenv("ADMIN_TOKEN", admin_token)
    monkeypatch.setenv("MOCK_CONTROL_ENABLED", "true")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    app = create_app()
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            accepted = await client.post(
                "/mock/control",
                headers={"Authorization": f"Bearer {admin_token}"},
                json={},
            )
            rejected = await client.post(
                "/mock/control",
                headers={"Authorization": f"Bearer {wrong_token}"},
                json={},
            )

    assert accepted.status_code == 200
    assert rejected.status_code == 401


async def test_named_mock_control_injects_failures_and_resets_breaker(
    monkeypatch,
) -> None:
    admin_token = uuid4().hex
    monkeypatch.setenv("ADMIN_TOKEN", admin_token)
    monkeypatch.setenv("MOCK_CONTROL_ENABLED", "true")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    app = create_app()
    breaker = app.state.circuit_breakers.get("mock-local")
    for _ in range(breaker.failure_threshold):
        breaker.record_failure()
    request = ChatRequest(
        messages=[{"role": "user", "content": "hello"}],
        model_alias="default",
        max_tokens=None,
        temperature=None,
        stream=False,
        request_id="mock-control-test",
    )
    mock_local.set_settings(
        latency_ms=0,
        error_rate=0,
        down=False,
        fail_count=0,
        fail_always=False,
    )
    try:
        async with app.router.lifespan_context(app):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.post(
                    "/mock/control",
                    headers={"Authorization": f"Bearer {admin_token}"},
                    json={
                        "provider": "mock-local",
                        "fail_count": 1,
                        "fail_always": False,
                        "stream_fail_before_first_chunk": True,
                        "stream_fail_after_chunks": 2,
                        "stream_first_chunk_delay_ms": 10,
                        "stream_chunk_delay_ms": 20,
                        "reset_breaker": True,
                    },
                )
                assert response.status_code == 200
                assert response.json()["provider"] == "mock-local"
                assert response.json()["breaker_reset"] is True
                assert response.json()["stream_fail_before_first_chunk"] is True
                assert response.json()["stream_fail_after_chunks"] == 2
                assert response.json()["stream_first_chunk_delay_ms"] == 10
                assert response.json()["stream_chunk_delay_ms"] == 20
                assert breaker.state == "closed"
                with pytest.raises(ProviderError):
                    await mock_local.complete(request)
                assert (await mock_local.complete(request)).provider == "mock-local"
    finally:
        mock_local.set_settings(
            latency_ms=0,
            error_rate=0,
            down=False,
            fail_count=0,
            fail_always=False,
            stream_fail_before_first_chunk=False,
            stream_fail_after_chunks=0,
            stream_first_chunk_delay_ms=0,
            stream_chunk_delay_ms=0,
        )
