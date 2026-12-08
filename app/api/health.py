"""Liveness and dependency readiness endpoints."""

import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy import text

from app.db.session import engine

logger = logging.getLogger(__name__)
router = APIRouter()


async def check_postgres() -> None:
    """Verify that Postgres can execute a trivial query."""
    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))


async def check_redis(redis_client: Redis) -> None:
    """Verify Redis responds to PING."""
    await redis_client.ping()


@router.get("/live")
async def live() -> dict[str, str]:
    """Report process liveness without checking external services."""
    return {"status": "ok"}


@router.get("/ready")
async def ready(request: Request) -> JSONResponse:
    """Check each required dependency and identify failures without leaking details."""
    checks = {
        "postgres": check_postgres,
        "redis": lambda: check_redis(request.app.state.redis),
    }
    dependencies: dict[str, str] = {}
    for name, check in checks.items():
        try:
            await check()
        except Exception:
            dependencies[name] = "error"
            logger.warning("readiness check failed", extra={"dependency": name})
        else:
            dependencies[name] = "ok"

    is_ready = all(status == "ok" for status in dependencies.values())
    return JSONResponse(
        status_code=200 if is_ready else 503,
        content={
            "status": "ok" if is_ready else "error",
            "dependencies": dependencies,
        },
    )
