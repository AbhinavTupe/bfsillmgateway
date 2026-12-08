"""Development-only mock-provider control route."""

from fastapi import APIRouter, HTTPException, Request, status

from app.api.auth import require_admin_token
from app.config import get_settings

router = APIRouter()


@router.post("/mock/control", status_code=status.HTTP_501_NOT_IMPLEMENTED)
async def control_mock(request: Request) -> None:
    """Expose mock controls only in development, once a mock provider exists."""
    if get_settings().environment.lower() != "dev":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    await require_admin_token(request)
    raise HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail="Mock-provider control is not implemented",
    )
