"""Tests for separation between team and administrative credentials."""

import hashlib

import pytest
from httpx import ASGITransport, AsyncClient

from app.config import get_settings
from app.main import create_app


@pytest.fixture(autouse=True)
def clear_settings_cache():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


async def test_team_key_is_rejected_on_admin_route(monkeypatch) -> None:
    team_key_hash = hashlib.sha256(b"team-secret").hexdigest()
    monkeypatch.setenv("TEAM_API_KEY_HASH", team_key_hash)
    monkeypatch.setenv("ADMIN_TOKEN", "admin-secret")
    app = create_app()
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/admin/teams",
                headers={"Authorization": "Bearer team-secret"},
            )

    assert response.status_code == 401


async def test_admin_token_is_rejected_on_chat_route(monkeypatch) -> None:
    team_key_hash = hashlib.sha256(b"team-secret").hexdigest()
    monkeypatch.setenv("TEAM_API_KEY_HASH", team_key_hash)
    monkeypatch.setenv("ADMIN_TOKEN", "admin-secret")
    app = create_app()
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/v1/chat/completions",
                headers={"Authorization": "Bearer admin-secret"},
            )

    assert response.status_code == 401


async def test_mock_control_is_hidden_outside_dev(monkeypatch) -> None:
    monkeypatch.setenv("ADMIN_TOKEN", "admin-secret")
    monkeypatch.setenv("ENVIRONMENT", "production")
    app = create_app()
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/mock/control",
                headers={"Authorization": "Bearer admin-secret"},
            )

    assert response.status_code == 404


async def test_mock_control_requires_admin_token_in_dev(monkeypatch) -> None:
    team_key_hash = hashlib.sha256(b"team-secret").hexdigest()
    monkeypatch.setenv("TEAM_API_KEY_HASH", team_key_hash)
    monkeypatch.setenv("ADMIN_TOKEN", "admin-secret")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    app = create_app()
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/mock/control",
                headers={"Authorization": "Bearer team-secret"},
            )

    assert response.status_code == 401
