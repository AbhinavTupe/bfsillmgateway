"""Database access for API keys, always retaining their team ownership."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ApiKey


async def create(
    session: AsyncSession,
    *,
    team_id: UUID,
    key_hash: str,
    prefix: str,
) -> ApiKey:
    api_key = ApiKey(team_id=team_id, key_hash=key_hash, prefix=prefix)
    session.add(api_key)
    await session.flush()
    return api_key


async def get_candidates_by_prefix(
    session: AsyncSession, prefix: str
) -> list[ApiKey]:
    result = await session.execute(select(ApiKey).where(ApiKey.prefix == prefix))
    return list(result.scalars())


async def get_by_id(session: AsyncSession, key_id: UUID) -> ApiKey | None:
    return await session.get(ApiKey, key_id)


async def get_for_team(
    session: AsyncSession, *, key_id: UUID, team_id: UUID
) -> ApiKey | None:
    result = await session.execute(
        select(ApiKey).where(ApiKey.id == key_id, ApiKey.team_id == team_id)
    )
    return result.scalar_one_or_none()


async def revoke_by_id(
    session: AsyncSession, *, key_id: UUID, revoked_at: datetime
) -> ApiKey | None:
    api_key = await get_by_id(session, key_id)
    if api_key is not None and api_key.revoked_at is None:
        api_key.revoked_at = revoked_at
        await session.flush()
    return api_key


async def revoke_for_team(
    session: AsyncSession,
    *,
    key_id: UUID,
    team_id: UUID,
    revoked_at: datetime,
) -> ApiKey | None:
    api_key = await get_for_team(session, key_id=key_id, team_id=team_id)
    if api_key is not None and api_key.revoked_at is None:
        api_key.revoked_at = revoked_at
        await session.flush()
    return api_key
