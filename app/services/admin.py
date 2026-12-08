"""Team and key administration operations."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ApiKey, Team
from app.repositories import api_keys, teams
from app.services.keys import generate_api_key


async def create_team(
    session: AsyncSession, *, name: str, rpm: int, burst: int
) -> Team | None:
    try:
        if await teams.get_by_name(session, name) is not None:
            return None
        team = await teams.create(session, name=name, rpm=rpm, burst=burst)
        await session.commit()
    except IntegrityError:
        await session.rollback()
        return None
    await session.refresh(team)
    return team


async def create_api_key(
    session: AsyncSession, *, team_id: UUID
) -> tuple[ApiKey, str] | None:
    if await teams.get_by_id(session, team_id) is None:
        return None

    generated = generate_api_key()
    api_key = await api_keys.create(
        session,
        team_id=team_id,
        key_hash=generated.key_hash,
        prefix=generated.prefix,
    )
    await session.commit()
    await session.refresh(api_key)
    return api_key, generated.plaintext


async def revoke_api_key(session: AsyncSession, *, key_id: UUID) -> bool:
    api_key = await api_keys.revoke_by_id(
        session, key_id=key_id, revoked_at=datetime.now(UTC)
    )
    if api_key is None:
        await session.rollback()
        return False
    await session.commit()
    return True
