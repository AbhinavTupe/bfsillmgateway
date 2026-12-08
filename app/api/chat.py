"""Authenticated non-streaming OpenAI-compatible chat endpoints."""

import json
import time
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import AuthenticatedTeam, require_team_key
from app.core.pii.redactor import PIIError, redact
from app.core.routing.classify import classify
from app.core.routing.router import Sensitivity, eligible_providers
from app.db.session import get_db_session
from app.providers.base import ChatRequest, ProviderError
from app.providers.registry import registry
from app.schemas.errors import error_response
from app.schemas.openai import ChatCompletionRequest

router = APIRouter()
_MODEL_ALIASES = {"default", "fast"}


def _invalid_request(request: Request, message: str) -> JSONResponse:
    body = error_response(
        message=message,
        error_type="invalid_request",
        code="invalid_request",
        request_id=request.state.request_id,
    )
    return JSONResponse(status_code=400, content=body.model_dump())


@router.post("/chat/completions")
async def create_chat_completion(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> JSONResponse:
    try:
        raw_body = await request.body()
        payload = json.loads(raw_body)
        body = ChatCompletionRequest.model_validate(payload)
    except (json.JSONDecodeError, UnicodeDecodeError, ValidationError):
        return _invalid_request(request, "Invalid chat completion request")

    if body.stream:
        return _invalid_request(request, "streaming not supported yet")
    if body.model not in _MODEL_ALIASES:
        return _invalid_request(request, "Unknown model alias")

    # Validate the body before authentication so malformed requests are rejected first.
    await require_team_key(request, session)
    messages = [message.model_dump() for message in body.messages]
    try:
        redaction = redact(messages)
    except PIIError:
        body = error_response(
            message="The compliance check could not be completed",
            error_type="compliance_check_failed",
            code="compliance_check_failed",
            request_id=request.state.request_id,
        )
        return JSONResponse(status_code=503, content=body.model_dump())

    hint_value = request.headers.get("x-gateway-sensitivity", "").strip().lower()
    try:
        client_hint = Sensitivity(hint_value) if hint_value else None
    except ValueError:
        client_hint = None

    try:
        sensitivity = classify(redaction, injection_flagged=False, client_hint=client_hint)
    except (TypeError, ValueError):
        body = error_response(
            message="The compliance check could not be completed",
            error_type="compliance_check_failed",
            code="compliance_check_failed",
            request_id=request.state.request_id,
        )
        return JSONResponse(status_code=503, content=body.model_dump())

    eligible = eligible_providers(sensitivity, registry)
    if not eligible or not await eligible[0].healthy():
        body = error_response(
            message="No eligible provider is available",
            error_type="no_eligible_provider",
            code="no_eligible_provider",
            request_id=request.state.request_id,
        )
        return JSONResponse(
            status_code=503,
            content=body.model_dump(),
            headers={
                "X-Gateway-Sensitivity": sensitivity.value.upper(),
                "X-Gateway-Redactions": str(redaction.count),
            },
        )
    provider = eligible[0]
    chat_request = ChatRequest(
        messages=redaction.messages,
        model_alias=body.model,
        max_tokens=body.max_tokens,
        temperature=body.temperature,
        stream=False,
        request_id=request.state.request_id,
    )
    try:
        result = await provider.complete(chat_request)
    except ProviderError:
        body = error_response(
            message="The upstream provider failed",
            error_type="upstream_error",
            code="upstream_error",
            request_id=request.state.request_id,
        )
        return JSONResponse(status_code=502, content=body.model_dump())

    return JSONResponse(
        content={
            "id": f"chatcmpl-{uuid4().hex}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": body.model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": result.text},
                    "finish_reason": result.finish_reason,
                }
            ],
            "usage": {
                "prompt_tokens": result.prompt_tokens,
                "completion_tokens": result.completion_tokens,
                "total_tokens": result.prompt_tokens + result.completion_tokens,
            },
        },
        headers={
            "X-Gateway-Provider": result.provider,
            "X-Gateway-Sensitivity": sensitivity.value.upper(),
            "X-Gateway-Redactions": str(redaction.count),
        },
    )


@router.get("/models")
async def list_models(
    _: Annotated[AuthenticatedTeam, Depends(require_team_key)],
) -> dict[str, object]:
    created = int(time.time())
    return {
        "object": "list",
        "data": [
            {"id": alias, "object": "model", "created": created, "owned_by": "gateway"}
            for alias in ("default", "fast")
        ],
    }
