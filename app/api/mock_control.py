"""Development-only mock-provider control route."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import ValidationError

from app.api.auth import require_admin_token
from app.config import get_settings
from app.providers.mock import set_mock_settings
from app.schemas.openai import MockControlRequest

router = APIRouter()


@router.post("/mock/control")
async def control_mock(
    request: Request,
    _: Annotated[None, Depends(require_admin_token)],
) -> dict[str, int | float | bool | str]:
    """Expose mock controls only in development."""
    if get_settings().environment.lower() != "dev":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    try:
        body = MockControlRequest.model_validate(await request.json())
    except (ValueError, ValidationError):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid settings")

    settings = set_mock_settings(
        provider=body.provider,
        **body.model_dump(exclude={"provider", "reset_breaker"}, exclude_unset=True),
    )
    if body.reset_breaker:
        request.app.state.circuit_breakers.reset(body.provider)
    return {
        "provider": body.provider,
        "latency_ms": settings.latency_ms,
        "error_rate": settings.error_rate,
        "down": settings.down,
        "fail_count": settings.fail_count,
        "fail_always": settings.fail_always,
        "breaker_reset": body.reset_breaker,
    }
