"""Fixtures for Postgres-backed integration tests."""

import asyncio
from collections.abc import Iterator
from urllib.parse import urlsplit

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.config import get_settings
from app.main import create_app


@pytest.fixture(scope="session", autouse=True)
def require_redis() -> None:
    redis_url = get_settings().redis_url
    address = urlsplit(redis_url)
    host_port = f"{address.hostname or 'localhost'}:{address.port or 6379}"

    async def ping_redis() -> None:
        redis = Redis.from_url(redis_url, decode_responses=True)
        try:
            await redis.ping()
        except (RedisError, OSError, TimeoutError):
            pytest.fail(
                f"Redis not reachable at {host_port}; run docker compose up -d redis",
                pytrace=False,
            )
        finally:
            await redis.aclose()

    asyncio.run(ping_redis())


@pytest.fixture
def admin_token(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    token = "integration-admin-token"
    monkeypatch.setenv("ADMIN_TOKEN", token)
    monkeypatch.setenv("OLLAMA_ENABLED", "false")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    get_settings.cache_clear()
    yield token
    get_settings.cache_clear()


@pytest_asyncio.fixture
async def client(admin_token: str):
    app = create_app()
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as test_client:
            yield test_client
