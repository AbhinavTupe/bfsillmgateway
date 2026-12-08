"""Metadata-only audit event queries."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AuditEventRecord


@dataclass(frozen=True)
class AuditFilters:
    team_id: UUID | None = None
    from_: datetime | None = None
    to: datetime | None = None
    sensitivity: str | None = None


def _statement(filters: AuditFilters) -> Select[tuple[AuditEventRecord]]:
    statement = select(AuditEventRecord)
    if filters.team_id is not None:
        statement = statement.where(AuditEventRecord.team_id == filters.team_id)
    if filters.from_ is not None:
        statement = statement.where(AuditEventRecord.created_at >= filters.from_)
    if filters.to is not None:
        statement = statement.where(AuditEventRecord.created_at <= filters.to)
    if filters.sensitivity is not None:
        statement = statement.where(AuditEventRecord.sensitivity == filters.sensitivity)
    return statement.order_by(AuditEventRecord.created_at.desc(), AuditEventRecord.id.desc())


async def list_events(
    session: AsyncSession,
    *,
    filters: AuditFilters,
    limit: int,
    offset: int,
) -> list[AuditEventRecord]:
    result = await session.scalars(_statement(filters).limit(limit).offset(offset))
    return list(result.all())


async def stream_events(
    session: AsyncSession,
    *,
    filters: AuditFilters,
    chunk_size: int = 100,
    limit: int | None = None,
    offset: int = 0,
) -> AsyncIterator[AuditEventRecord]:
    statement = _statement(filters).offset(offset)
    if limit is not None:
        statement = statement.limit(limit)
    result = await session.stream_scalars(
        statement.execution_options(yield_per=chunk_size)
    )
    try:
        async for event in result:
            yield event
    finally:
        await result.close()
