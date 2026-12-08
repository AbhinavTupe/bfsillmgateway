"""Tests for request correlation IDs."""

import logging

from httpx import ASGITransport, AsyncClient

from app.main import create_app


async def test_request_id_is_generated_and_logged(caplog) -> None:
    app = create_app()
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            with caplog.at_level(logging.INFO):
                response = await client.get("/health/live")

    request_id = response.headers["X-Request-ID"]
    assert request_id
    assert any(
        record.getMessage() == "request.completed"
        and getattr(record, "request_id", None) == request_id
        for record in caplog.records
    )


async def test_request_id_is_echoed_when_supplied() -> None:
    supplied_id = "client-request-123"
    app = create_app()
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get("/health/live", headers={"X-Request-ID": supplied_id})

    assert response.headers["X-Request-ID"] == supplied_id
