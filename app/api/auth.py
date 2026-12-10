"""Authentication dependencies for team and administrative routes."""

import hmac
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import Team
from app.db.session import get_db_session
from app.repositories import teams
from app.schemas.errors import AuthenticationError
from app.services.keys import find_active_key


@dataclass(frozen=True)
class AuthenticatedTeam:
    id: UUID
    name: str
    key_prefix: str = ""
    rpm: int = 60
    burst: int = 60
    monthly_budget_usd: Decimal | None = None


def _bearer_token(request: Request) -> str:
    authorization = request.headers.get("Authorization", "")
    scheme, separator, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not separator:
        return ""
    return token


def _raise_authentication_error(*, admin: bool) -> None:
    if admin:
        raise AuthenticationError(
            error_type="invalid_admin_token",
            message="Invalid or missing admin token",
            code="invalid_admin_token",
        )
    raise AuthenticationError(
        error_type="invalid_api_key",
        message="Invalid or missing API key",
        code="invalid_api_key",
    )


async def require_admin_token(request: Request) -> None:
    """Keep generated team credentials out of the admin authentication path."""
    candidate = _bearer_token(request)
    configured_token = get_settings().admin_token
    token_matches = hmac.compare_digest(
        candidate.encode("utf-8"), configured_token.encode("utf-8")
    )
    token_is_configured = bool(configured_token.strip())
    is_team_key_format = candidate.startswith("gw_live_")
    if not candidate or not token_is_configured or not token_matches or is_team_key_format:
        _raise_authentication_error(admin=True)


async def require_team_key(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> AuthenticatedTeam:
    candidate = _bearer_token(request)
    admin_token_matches = hmac.compare_digest(candidate, get_settings().admin_token)
    if not candidate or admin_token_matches:
        _raise_authentication_error(admin=False)

    api_key = await find_active_key(session, candidate)
    if api_key is None:
        _raise_authentication_error(admin=False)

    team: Team | None = await teams.get_by_id(session, api_key.team_id)
    if team is None:
        _raise_authentication_error(admin=False)
    return AuthenticatedTeam(
        id=team.id,
        name=team.name,
        key_prefix=api_key.prefix,
        rpm=team.rpm,
        burst=team.burst,
        monthly_budget_usd=team.monthly_budget_usd,
    )
