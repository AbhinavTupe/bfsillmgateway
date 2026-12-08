"""Team-authenticated chat endpoint."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status

from app.api.auth import require_team_key

router = APIRouter()


@router.post("/chat/completions", status_code=status.HTTP_501_NOT_IMPLEMENTED)
async def create_chat_completion(
    _team_key: Annotated[str, Depends(require_team_key)],
) -> None:
    """Reserve the OpenAI-compatible route until provider execution is implemented."""
    raise HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail="Chat completion is not implemented",
    )
