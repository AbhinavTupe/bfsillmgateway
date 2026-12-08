"""Administrative routes."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status

from app.api.auth import require_admin_token

router = APIRouter()


@router.post("/teams", status_code=status.HTTP_501_NOT_IMPLEMENTED)
async def create_team(
    _admin_token: Annotated[str, Depends(require_admin_token)],
) -> None:
    """Reserve the team-creation route until persistence is implemented."""
    raise HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail="Team administration is not implemented",
    )
