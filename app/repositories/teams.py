"""Database access for teams."""

from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Team


async def create(
    session: AsyncSession,
    *,
    name: str,
    rpm: int,
    burst: int,
    monthly_budget_usd: Decimal | None = None,
) -> Team:
    team = Team(
        name=name,
        rpm=rpm,
        burst=burst,
        monthly_budget_usd=monthly_budget_usd,
    )
    session.add(team)
    await session.flush()
    return team


async def get_by_id(session: AsyncSession, team_id: UUID) -> Team | None:
    return await session.get(Team, team_id)


async def get_by_name(session: AsyncSession, name: str) -> Team | None:
    result = await session.execute(select(Team).where(Team.name == name))
    return result.scalar_one_or_none()


async def update_limits(
    session: AsyncSession,
    *,
    team_id: UUID,
    rpm: int,
    burst: int,
    monthly_budget_usd: Decimal | None,
) -> Team | None:
    team = await get_by_id(session, team_id)
    if team is None:
        return None
    team.rpm = rpm
    team.burst = burst
    team.monthly_budget_usd = monthly_budget_usd
    await session.commit()
    await session.refresh(team)
    return team
