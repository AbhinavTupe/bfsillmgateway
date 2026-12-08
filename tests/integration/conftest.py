"""Fixtures for Postgres-backed integration tests."""

from collections.abc import Iterator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.config import get_settings
from app.main import create_app


@pytest.fixture
def admin_token(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    token = "integration-admin-token"
    monkeypatch.setenv("ADMIN_TOKEN", token)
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
