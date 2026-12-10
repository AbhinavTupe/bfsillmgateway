"""FastAPI application factory and process entry point."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from redis.asyncio import Redis

from app.api.admin import router as admin_router
from app.api.chat import router as chat_router
from app.api.health import router as health_router
from app.api.mock_control import router as mock_control_router
from app.audit import AuditWriter
from app.config import get_settings
from app.core.ratelimit import BudgetStore, TokenBucketLimiter
from app.core.resilience import CircuitBreakerRegistry
from app.db.session import async_session, engine
from app.logging_setup import configure_logging
from app.middleware import RequestIdMiddleware
from app.providers.registry import (
    register_configured_providers,
    registry,
    unregister_real_providers,
)
from app.schemas.errors import AuthenticationError, error_response

logger = logging.getLogger(__name__)


def create_app() -> FastAPI:
    """Build the app so tests can create an isolated instance."""
    settings = get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if settings.mock_control_enabled and not settings.admin_token.strip():
            logger.warning(
                "mock control enabled but admin token unset; route will reject"
            )
        app.state.redis = Redis.from_url(settings.redis_url, decode_responses=True)
        app.state.rate_limiter = TokenBucketLimiter(
            app.state.redis, fallback_factor=settings.fallback_factor
        )
        app.state.budget_store = BudgetStore(app.state.redis)
        app.state.provider_http_client = httpx.AsyncClient(timeout=None)
        register_configured_providers(
            app.state.provider_http_client, settings, app.state.circuit_breakers
        )
        try:
            await app.state.audit_writer.start()
            yield
        finally:
            try:
                await app.state.audit_writer.stop()
            finally:
                try:
                    unregister_real_providers()
                    await app.state.provider_http_client.aclose()
                finally:
                    try:
                        await app.state.redis.aclose()
                    finally:
                        await engine.dispose()

    app = FastAPI(title="BFSI LLM Gateway", lifespan=lifespan)
    app.state.audit_writer = AuditWriter(
        async_session,
        queue_size=settings.audit_queue_size,
        batch_size=settings.audit_batch_size,
        flush_interval_seconds=settings.audit_flush_interval_seconds,
    )
    app.state.circuit_breakers = CircuitBreakerRegistry(
        failure_threshold=settings.provider_breaker_failure_threshold,
        cooldown_seconds=settings.provider_breaker_cooldown_seconds,
        providers=registry.list(),
    )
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
    app.include_router(chat_router, prefix="/v1", tags=["chat"])
    app.include_router(admin_router, prefix="/admin", tags=["admin"])
    if settings.mock_control_enabled:
        app.include_router(mock_control_router, tags=["mock"])
    return app


app = create_app()
