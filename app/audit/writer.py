"""Bounded asynchronous batched audit persistence."""

import asyncio
import logging
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.audit.events import AuditEvent
from app.db.models import AuditEventRecord
from app.metrics import safe_record

logger = logging.getLogger(__name__)


class AuditUnavailableError(Exception):
    """Raised when an audit event cannot be guaranteed a queue slot."""


@dataclass(slots=True)
class AuditReservation:
    event: AuditEvent
    completed: bool = False


class AuditWriter:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        queue_size: int,
        batch_size: int,
        flush_interval_seconds: float,
        metrics: object | None = None,
    ) -> None:
        if queue_size < 1 or batch_size < 1 or flush_interval_seconds <= 0:
            raise ValueError("Audit writer limits must be positive")
        self._session_factory = session_factory
        self._metrics = metrics
        self._batch_size = batch_size
        self._flush_interval_seconds = flush_interval_seconds
        self._queue: asyncio.Queue[AuditEvent] = asyncio.Queue(maxsize=queue_size)
        self._reserved_count = 0
        self._failed = False
        self._stopping = False
        self._task: asyncio.Task[None] | None = None
        safe_record(self._metrics, "record_audit_queue_depth", 0)

    @property
    def last_flush_failed(self) -> bool:
        return self._failed

    @property
    def available(self) -> bool:
        return (
            self._task is not None
            and not self._task.done()
            and not self._failed
            and not self._stopping
        )

    def reserve(self, event: AuditEvent) -> AuditReservation:
        if not self.available or self._reserved_count >= self._queue.maxsize:
            raise AuditUnavailableError
        self._reserved_count += 1
        safe_record(self._metrics, "record_audit_queue_depth", self._reserved_count)
        return AuditReservation(event)

    def complete(self, reservation: AuditReservation) -> None:
        if reservation.completed:
            return
        reservation.completed = True
        self._queue.put_nowait(reservation.event)
        safe_record(self._metrics, "record_audit_queue_depth", self._reserved_count)

    async def start(self) -> None:
        if self._task is not None:
            raise RuntimeError("Audit writer is already started")
        self._stopping = False
        try:
            async with self._session_factory() as session:
                await session.execute(text("SELECT 1"))
        except (SQLAlchemyError, OSError):
            self._failed = True
            safe_record(self._metrics, "record_audit_write_failure")
            logger.exception("Audit database health check failed")
        self._task = asyncio.create_task(self._run(), name="audit-writer")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._stopping = True
        await self._task
        self._task = None

    async def _run(self) -> None:
        while True:
            if self._stopping and self._reserved_count == 0 and self._queue.empty():
                return
            try:
                first = await asyncio.wait_for(
                    self._queue.get(), timeout=min(self._flush_interval_seconds, 0.1)
                )
            except TimeoutError:
                if self._stopping and self._reserved_count == 0 and self._queue.empty():
                    return
                continue

            batch = [first]
            deadline = asyncio.get_running_loop().time() + self._flush_interval_seconds
            while len(batch) < self._batch_size:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    break
                try:
                    batch.append(
                        await asyncio.wait_for(
                            self._queue.get(), timeout=min(remaining, 0.1)
                        )
                    )
                except TimeoutError:
                    if self._stopping or asyncio.get_running_loop().time() >= deadline:
                        break

            try:
                await self._flush(batch)
            except (SQLAlchemyError, OSError):
                self._failed = True
                safe_record(self._metrics, "record_audit_write_failure")
                logger.exception("Audit batch flush failed")
                return
            self._reserved_count -= len(batch)
            safe_record(self._metrics, "record_audit_queue_depth", self._reserved_count)

    async def _flush(self, events: list[AuditEvent]) -> None:
        async with self._session_factory() as session:
            session.add_all(
                [
                    AuditEventRecord(
                        id=event.id,
                        created_at=event.created_at,
                        request_id=event.request_id,
                        team_id=event.team_id,
                        key_prefix=event.key_prefix,
                        model_alias=event.model_alias,
                        provider=event.provider,
                        sensitivity=event.sensitivity,
                        redaction_count=event.redaction_count,
                        redaction_types=event.redaction_types,
                        status_code=event.status_code,
                        error_code=event.error_code,
                        latency_ms=event.latency_ms,
                        prompt_tokens=event.prompt_tokens,
                        completion_tokens=event.completion_tokens,
                        streamed=event.streamed,
                        cost_usd=event.cost_usd,
                        injection_action=event.injection_action,
                        injection_rule_ids=event.injection_rule_ids,
                        attempts=event.attempts,
                        providers_tried=event.providers_tried,
                    )
                    for event in events
                ]
            )
            await session.commit()
