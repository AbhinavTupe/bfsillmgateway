"""Administrative routes for teams and API keys."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_admin_token
from app.db.models import Team
from app.db.session import get_db_session
from app.schemas.admin import CreateApiKeyResponse, CreateTeamRequest, TeamResponse
from app.services import admin

router = APIRouter()
AdminAccess = Annotated[None, Depends(require_admin_token)]
DatabaseSession = Annotated[AsyncSession, Depends(get_db_session)]


@router.post("/teams", response_model=TeamResponse, status_code=status.HTTP_201_CREATED)
async def create_team(
    body: CreateTeamRequest,
    _: AdminAccess,
    session: DatabaseSession,
) -> Team:
    team = await admin.create_team(session, **body.model_dump())
    if team is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Team name exists")
    return team


@router.post(
    "/teams/{team_id}/keys",
    response_model=CreateApiKeyResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_api_key(
    team_id: UUID,
    _: AdminAccess,
    session: DatabaseSession,
) -> CreateApiKeyResponse:
    created = await admin.create_api_key(session, team_id=team_id)
    if created is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Team not found")
    api_key, plaintext = created
    return CreateApiKeyResponse(
        id=api_key.id,
        key=plaintext,
        prefix=api_key.prefix,
        created_at=api_key.created_at,
    )


@router.delete("/keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_api_key(
    key_id: UUID,
    _: AdminAccess,
    session: DatabaseSession,
) -> Response:
    revoked = await admin.revoke_api_key(session, key_id=key_id)
    if not revoked:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
