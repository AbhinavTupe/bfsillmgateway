"""Database access for teams."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Team


async def create(
    session: AsyncSession, *, name: str, rpm: int, burst: int
) -> Team:
    team = Team(name=name, rpm=rpm, burst=burst)
    session.add(team)
    await session.flush()
    return team


async def get_by_id(session: AsyncSession, team_id: UUID) -> Team | None:
    return await session.get(Team, team_id)


async def get_by_name(session: AsyncSession, name: str) -> Team | None:
    result = await session.execute(select(Team).where(Team.name == name))
    return result.scalar_one_or_none()
