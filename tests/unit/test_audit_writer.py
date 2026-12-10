"""Unit tests for bounded audit batching."""

import asyncio
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import SQLAlchemyError

from app.api import chat as chat_api
from app.api.auth import AuthenticatedTeam
from app.audit import AuditEvent, AuditUnavailableError, AuditWriter
from app.config import get_settings
from app.main import create_app
from app.providers.mock import set_mock_settings


class FakeSession:
    def __init__(self, factory: "FakeSessionFactory") -> None:
        self.factory = factory
        self.rows = []

    async def __aenter__(self) -> "FakeSession":
        return self

    async def __aexit__(self, *_args) -> None:
        return

    def add_all(self, rows) -> None:
        self.rows.extend(rows)

    async def execute(self, _statement) -> None:
        return

    async def commit(self) -> None:
        if self.factory.fail:
            raise SQLAlchemyError("database unavailable")
        self.factory.batches.append(self.rows)
        self.factory.flushed.set()


class FakeSessionFactory:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.batches = []
        self.flushed = asyncio.Event()

    def __call__(self) -> FakeSession:
        return FakeSession(self)


def _event() -> AuditEvent:
    return AuditEvent(
        request_id="request-id",
        team_id=uuid4(),
        key_prefix="gw_test",
        model_alias="default",
    )


def _writer(
    factory: FakeSessionFactory, *, size: int = 10, interval: float = 1.0, queue: int = 10
) -> AuditWriter:
    return AuditWriter(
        factory,
        queue_size=queue,
        batch_size=size,
        flush_interval_seconds=interval,
    )


async def test_audit_writer_flushes_when_batch_is_full() -> None:
    factory = FakeSessionFactory()
    writer = _writer(factory, size=2, interval=10)
    await writer.start()

    for _ in range(2):
        reservation = writer.reserve(_event())
        writer.complete(reservation)

    await asyncio.wait_for(factory.flushed.wait(), timeout=1)
    assert len(factory.batches) == 1
    assert len(factory.batches[0]) == 2
    await writer.stop()


async def test_audit_writer_persists_provider_attempt_metadata() -> None:
    factory = FakeSessionFactory()
    writer = _writer(factory, size=1, interval=1)
    await writer.start()
    event = _event()
    event.attempts = 3
    event.providers_tried = ["mock-cloud", "mock-cloud", "mock-local"]
    writer.complete(writer.reserve(event))

    await asyncio.wait_for(factory.flushed.wait(), timeout=1)
    record = factory.batches[0][0]
    assert record.attempts == 3
    assert record.providers_tried == ["mock-cloud", "mock-cloud", "mock-local"]
    await writer.stop()


async def test_audit_writer_flushes_on_timer() -> None:
    factory = FakeSessionFactory()
    writer = _writer(factory, size=10, interval=0.02)
    await writer.start()
    writer.complete(writer.reserve(_event()))

    await asyncio.wait_for(factory.flushed.wait(), timeout=1)
    assert len(factory.batches) == 1
    assert len(factory.batches[0]) == 1
    await writer.stop()


async def test_audit_writer_flushes_on_shutdown() -> None:
    factory = FakeSessionFactory()
    writer = _writer(factory, size=10, interval=30)
    await writer.start()
    writer.complete(writer.reserve(_event()))

    await asyncio.wait_for(writer.stop(), timeout=1)
    assert len(factory.batches) == 1
    assert len(factory.batches[0]) == 1


async def test_audit_writer_failure_marks_it_unavailable() -> None:
    factory = FakeSessionFactory(fail=True)
    writer = _writer(factory, size=1, interval=1)
    await writer.start()
    writer.complete(writer.reserve(_event()))

    async def wait_for_failed_flush() -> None:
        while not writer.last_flush_failed:
            await asyncio.sleep(0)

    await asyncio.wait_for(wait_for_failed_flush(), timeout=1)
    assert not writer.available
    with pytest.raises(AuditUnavailableError):
        writer.reserve(_event())
    await writer.stop()


async def test_audit_writer_queue_capacity_includes_reserved_events() -> None:
    factory = FakeSessionFactory()
    writer = _writer(factory, queue=1, size=10, interval=0.01)
    await writer.start()
    reservation = writer.reserve(_event())
    with pytest.raises(AuditUnavailableError):
        writer.reserve(_event())
    writer.complete(reservation)
    await asyncio.wait_for(factory.flushed.wait(), timeout=1)
    await writer.stop()


async def test_failed_flush_after_provider_does_not_change_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENVIRONMENT", "dev")
    get_settings.cache_clear()
    factory = FakeSessionFactory(fail=True)
    writer = _writer(factory, size=1, interval=0.01)
    app = create_app()
    app.state.audit_writer = writer
    set_mock_settings(latency_ms=0, error_rate=0, down=False)

    async def authenticate(_request, _session) -> AuthenticatedTeam:
        return AuthenticatedTeam(uuid4(), "audit-test", "gw_test")

    monkeypatch.setattr(chat_api, "require_team_key", authenticate)
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/v1/chat/completions",
                json={
                    "model": "default",
                    "messages": [{"role": "user", "content": "hello"}],
                },
            )
            assert response.status_code == 200
            assert response.json()["choices"][0]["message"]["content"] == (
                "Mock response: hello"
            )

            async def wait_for_failed_flush() -> None:
                while not writer.last_flush_failed:
                    await asyncio.sleep(0)

            await asyncio.wait_for(wait_for_failed_flush(), timeout=1)
    get_settings.cache_clear()
