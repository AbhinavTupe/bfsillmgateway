"""Temporary team-authenticated endpoint for validating key ownership."""

from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.auth import AuthenticatedTeam, require_team_key
from app.schemas.admin import WhoAmIResponse

router = APIRouter()


@router.get("/whoami", response_model=WhoAmIResponse)
async def whoami(
    team: Annotated[AuthenticatedTeam, Depends(require_team_key)],
) -> WhoAmIResponse:
    return WhoAmIResponse(id=team.id, name=team.name)
