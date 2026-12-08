"""Tests for liveness and dependency readiness."""

from unittest.mock import AsyncMock

from httpx import ASGITransport, AsyncClient

from app.api import health
from app.main import create_app


async def test_live_does_not_check_dependencies(monkeypatch) -> None:
    postgres_check = AsyncMock(side_effect=AssertionError("liveness must not check Postgres"))
    redis_check = AsyncMock(side_effect=AssertionError("liveness must not check Redis"))
    monkeypatch.setattr(health, "check_postgres", postgres_check)
    monkeypatch.setattr(health, "check_redis", redis_check)

    app = create_app()
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get("/health/live")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    postgres_check.assert_not_awaited()
    redis_check.assert_not_awaited()


async def test_ready_returns_200_when_dependencies_are_healthy(monkeypatch) -> None:
    monkeypatch.setattr(health, "check_postgres", AsyncMock())
    monkeypatch.setattr(health, "check_redis", AsyncMock())

    app = create_app()
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get("/health/ready")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "dependencies": {"postgres": "ok", "redis": "ok"},
    }


async def test_ready_names_a_failed_dependency(monkeypatch) -> None:
    monkeypatch.setattr(health, "check_postgres", AsyncMock(side_effect=OSError))
    monkeypatch.setattr(health, "check_redis", AsyncMock())

    app = create_app()
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get("/health/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "error",
        "dependencies": {"postgres": "error", "redis": "ok"},
    }
