"""FastAPI application factory and process entry point."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from redis.asyncio import Redis

from app.api.admin import router as admin_router
from app.api.health import router as health_router
from app.api.mock_control import router as mock_control_router
from app.api.whoami import router as whoami_router
from app.config import get_settings
from app.db.session import engine
from app.logging_setup import configure_logging
from app.middleware import RequestIdMiddleware
from app.schemas.errors import AuthenticationError, error_response


def create_app() -> FastAPI:
    """Build the app so tests can create an isolated instance."""
    settings = get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.redis = Redis.from_url(settings.redis_url, decode_responses=True)
        try:
            yield
        finally:
            try:
                await app.state.redis.aclose()
            finally:
                await engine.dispose()

    app = FastAPI(title="BFSI LLM Gateway", lifespan=lifespan)
    app.add_middleware(RequestIdMiddleware)

    @app.exception_handler(AuthenticationError)
    async def authentication_error(
        request: Request, error: AuthenticationError
    ) -> JSONResponse:
        request_id = getattr(request.state, "request_id", "unknown")
        body = error_response(
            message=error.message,
            error_type=error.error_type,
            code=error.code,
            request_id=request_id,
        )
        return JSONResponse(
            status_code=401,
            content=body.model_dump(),
            headers={"WWW-Authenticate": "Bearer"},
        )

    app.include_router(health_router, prefix="/health", tags=["health"])
    app.include_router(whoami_router, prefix="/v1", tags=["identity"])
    app.include_router(admin_router, prefix="/admin", tags=["admin"])
    app.include_router(mock_control_router, tags=["mock"])
    return app


app = create_app()
