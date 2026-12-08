"""Tests for development-only mock-control access."""

import pytest
from httpx import ASGITransport, AsyncClient

from app.config import get_settings
from app.main import create_app


@pytest.fixture(autouse=True)
def clear_settings_cache():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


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
    monkeypatch.setenv("ADMIN_TOKEN", "admin-secret")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    app = create_app()
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/mock/control",
                headers={"Authorization": "Bearer not-admin"},
            )

    assert response.status_code == 401
