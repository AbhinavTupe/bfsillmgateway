"""Authentication helpers for team and administrative routes."""

import hashlib
import hmac

from fastapi import HTTPException, Request, status

from app.config import get_settings


def _bearer_token(request: Request) -> str:
    authorization = request.headers.get("Authorization", "")
    scheme, separator, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not separator:
        return ""
    return token


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or missing credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def require_team_key(request: Request) -> str:
    """Accept only the configured team key, never the administrative token."""
    candidate = _bearer_token(request)
    settings = get_settings()
    candidate_hash = hashlib.sha256(candidate.encode()).hexdigest()
    team_matches = hmac.compare_digest(candidate_hash, settings.team_api_key_hash)
    admin_matches = hmac.compare_digest(candidate, settings.admin_token)
    if (
        not candidate
        or not settings.team_api_key_hash
        or not team_matches
        or admin_matches
    ):
        raise _unauthorized()
    return candidate


async def require_admin_token(request: Request) -> str:
    """Accept only the configured administrative token, never a team key."""
    candidate = _bearer_token(request)
    settings = get_settings()
    admin_matches = hmac.compare_digest(candidate, settings.admin_token)
    candidate_hash = hashlib.sha256(candidate.encode()).hexdigest()
    team_matches = hmac.compare_digest(candidate_hash, settings.team_api_key_hash)
    if (
        not candidate
        or not settings.admin_token
        or not admin_matches
        or team_matches
    ):
        raise _unauthorized()
    return candidate
