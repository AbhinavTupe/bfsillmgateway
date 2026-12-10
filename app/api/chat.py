"""Authenticated non-streaming OpenAI-compatible chat endpoints."""

import asyncio
import json
import logging
import math
import time
from collections import Counter
from decimal import Decimal
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import AuthenticatedTeam, require_team_key
from app.audit import AuditEvent, AuditUnavailableError
from app.config import get_settings
from app.core.injection import InjectionResult
from app.core.injection import check as check_injection
from app.core.pii.redactor import PIIError, redact
from app.core.ratelimit import estimate_cost
from app.core.resilience import execute_with_retries, is_retryable_provider_error
from app.core.routing.classify import classify
from app.core.routing.router import Sensitivity, eligible_providers
from app.db.session import get_db_session
from app.providers.base import ChatRequest, ProviderError
from app.providers.registry import registry
from app.schemas.errors import error_response
from app.schemas.openai import ChatCompletionRequest

router = APIRouter()
_MODEL_ALIASES = {"default", "fast"}
logger = logging.getLogger(__name__)


def _invalid_request(request: Request, message: str) -> JSONResponse:
    body = error_response(
        message=message,
        error_type="invalid_request",
        code="invalid_request",
        request_id=request.state.request_id,
    )
    return JSONResponse(status_code=400, content=body.model_dump())


def _audit_unavailable(request: Request) -> JSONResponse:
    body = error_response(
        message="Audit logging is unavailable",
        error_type="audit_unavailable",
        code="audit_unavailable",
        request_id=request.state.request_id,
    )
    return JSONResponse(status_code=503, content=body.model_dump())


@router.post("/chat/completions")
async def create_chat_completion(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> JSONResponse:
    started = time.perf_counter()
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

    try:
        team = await require_team_key(request, session)
    except (SQLAlchemyError, OSError):
        return _audit_unavailable(request)
    audit_event = AuditEvent(
        request_id=request.state.request_id,
        team_id=team.id,
        key_prefix=team.key_prefix,
        model_alias=body.model,
    )
    writer = request.app.state.audit_writer
    try:
        reservation = writer.reserve(audit_event)
    except AuditUnavailableError:
        return _audit_unavailable(request)

    try:
        rate_decision = await request.app.state.rate_limiter.check(
            team.id, team.rpm, team.burst
        )
        if not rate_decision.allowed:
            audit_event.status_code = 429
            audit_event.error_code = "team_rpm"
            body = error_response(
                message="Team limit reached",
                error_type="rate_limit_exceeded",
                code="team_rpm",
                request_id=request.state.request_id,
            )
            return JSONResponse(
                status_code=429,
                content=body.model_dump(),
                headers={
                    "Retry-After": str(max(1, math.ceil(rate_decision.retry_after))),
                    "X-Gateway-Injection": "none",
                },
            )

        budget_store = request.app.state.budget_store
        if team.monthly_budget_usd is not None:
            spend, _ = await budget_store.get_spend(team.id)
            if spend >= team.monthly_budget_usd:
                audit_event.status_code = 402
                audit_event.error_code = "budget_exceeded"
                body = error_response(
                    message="Monthly team budget reached",
                    error_type="budget_exceeded",
                    code="budget_exceeded",
                    request_id=request.state.request_id,
                )
                return JSONResponse(
                    status_code=402,
                    content=body.model_dump(),
                    headers={"X-Gateway-Injection": "none"},
                )

        messages = [message.model_dump() for message in body.messages]
        try:
            injection_result = check_injection(messages)
            injection_flagged = injection_result.action == "flagged"
        except Exception:
            logger.warning("Prompt-injection check failed; forcing sensitive routing")
            injection_result = InjectionResult(action="flagged", rule_ids=[], score=0)
            injection_flagged = True
        audit_event.injection_action = injection_result.action
        audit_event.injection_rule_ids = list(injection_result.rule_ids)
        if injection_result.action == "blocked":
            audit_event.status_code = 400
            audit_event.error_code = "prompt_injection_blocked"
            body = error_response(
                message="Request blocked by prompt-injection policy",
                error_type="invalid_request",
                code="prompt_injection_blocked",
                request_id=request.state.request_id,
            )
            return JSONResponse(status_code=400, content=body.model_dump())

        injection_header = "flagged" if injection_flagged else "none"
        try:
            redaction = redact(messages)
        except PIIError:
            audit_event.status_code = 503
            audit_event.error_code = "compliance_check_failed"
            body = error_response(
                message="The compliance check could not be completed",
                error_type="compliance_check_failed",
                code="compliance_check_failed",
                request_id=request.state.request_id,
            )
            return JSONResponse(
                status_code=503,
                content=body.model_dump(),
                headers={"X-Gateway-Injection": injection_header},
            )

        audit_event.redaction_count = redaction.count
        audit_event.redaction_types = dict(Counter(finding.type for finding in redaction.findings))

        hint_value = request.headers.get("x-gateway-sensitivity", "").strip().lower()
        try:
            client_hint = Sensitivity(hint_value) if hint_value else None
        except ValueError:
            client_hint = None

        try:
            sensitivity = classify(
                redaction,
                injection_flagged=injection_flagged,
                client_hint=client_hint,
            )
        except (TypeError, ValueError):
            audit_event.status_code = 503
            audit_event.error_code = "compliance_check_failed"
            body = error_response(
                message="The compliance check could not be completed",
                error_type="compliance_check_failed",
                code="compliance_check_failed",
                request_id=request.state.request_id,
            )
            return JSONResponse(
                status_code=503,
                content=body.model_dump(),
                headers={"X-Gateway-Injection": injection_header},
            )

        audit_event.sensitivity = sensitivity.value.upper()
        settings = get_settings()
        breakers = request.app.state.circuit_breakers
        deadline = time.monotonic() + settings.provider_request_deadline_seconds
        eligible = eligible_providers(sensitivity, registry, breakers)
        healthy_eligible = []
        health_timeout = False
        for candidate in eligible:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                health_timeout = True
                break
            try:
                healthy = await asyncio.wait_for(candidate.healthy(), timeout=remaining)
            except TimeoutError:
                health_timeout = True
                break
            if healthy:
                healthy_eligible.append(candidate)

        if not healthy_eligible:
            status_code = 504 if health_timeout else 503
            error_code = "upstream_timeout" if health_timeout else "no_eligible_provider"
            message = (
                "The upstream provider timed out"
                if health_timeout
                else "No eligible provider is available"
            )
            audit_event.status_code = status_code
            audit_event.error_code = error_code
            audit_event.attempts = 0
            audit_event.providers_tried = []
            body = error_response(
                message=message,
                error_type=error_code,
                code=error_code,
                request_id=request.state.request_id,
            )
            return JSONResponse(
                status_code=status_code,
                content=body.model_dump(),
                headers={
                    "X-Gateway-Sensitivity": sensitivity.value.upper(),
                    "X-Gateway-Redactions": str(redaction.count),
                    "X-Gateway-Injection": injection_header,
                },
            )

        chat_request = ChatRequest(
            messages=redaction.messages,
            model_alias=body.model,
            max_tokens=body.max_tokens,
            temperature=body.temperature,
            stream=False,
            request_id=request.state.request_id,
        )
        attempts = 0
        providers_tried: list[str] = []
        result = None
        last_error: ProviderError | None = None
        deadline_exceeded = False
        last_timed_out = False
        for provider in healthy_eligible:
            execution = await execute_with_retries(
                provider,
                chat_request,
                breakers.get(provider.name),
                max_attempts=settings.provider_max_attempts,
                backoff_base_seconds=settings.provider_backoff_base_seconds,
                backoff_cap_seconds=settings.provider_backoff_cap_seconds,
                per_attempt_timeout_seconds=settings.provider_attempt_timeout_seconds,
                deadline=deadline,
            )
            if not execution.admitted:
                continue
            attempts += execution.attempts
            if execution.attempts and provider.name not in providers_tried:
                providers_tried.append(provider.name)
            audit_event.provider = provider.name
            if execution.result is not None:
                result = execution.result
                break
            last_error = execution.error
            deadline_exceeded = execution.deadline_exceeded
            last_timed_out = execution.timed_out
            if deadline_exceeded or last_error is None:
                break
            if not is_retryable_provider_error(last_error):
                break

        audit_event.attempts = attempts
        audit_event.providers_tried = providers_tried
        if result is None:
            if deadline_exceeded or last_timed_out:
                status_code = 504
                error_code = "upstream_timeout"
                message = "The upstream provider timed out"
            elif attempts == 0:
                status_code = 503
                error_code = "no_eligible_provider"
                message = "No eligible provider is available"
            else:
                status_code = 502
                error_code = "upstream_error"
                message = "The upstream provider failed"
            audit_event.status_code = status_code
            audit_event.error_code = error_code
            body = error_response(
                message=message,
                error_type=error_code,
                code=error_code,
                request_id=request.state.request_id,
            )
            return JSONResponse(
                status_code=status_code,
                content=body.model_dump(),
                headers={"X-Gateway-Injection": injection_header},
            )

        audit_event.status_code = 200
        audit_event.error_code = None
        audit_event.provider = result.provider
        audit_event.prompt_tokens = result.prompt_tokens
        audit_event.completion_tokens = result.completion_tokens
        audit_event.cost_usd = estimate_cost(
            result.provider,
            body.model,
            result.prompt_tokens,
            result.completion_tokens,
        )
        current_spend, _ = await budget_store.add_spend(team.id, audit_event.cost_usd)
        response_headers = {
            "X-Gateway-Provider": result.provider,
            "X-Gateway-Attempts": str(attempts),
            "X-Gateway-Sensitivity": sensitivity.value.upper(),
            "X-Gateway-Redactions": str(redaction.count),
            "X-Gateway-Injection": injection_header,
            "X-RateLimit-Limit": str(team.rpm),
            "X-RateLimit-Remaining": str(rate_decision.remaining),
        }
        if (
            team.monthly_budget_usd is not None
            and current_spend >= team.monthly_budget_usd * Decimal("0.8")
        ):
            response_headers["X-Budget-Warning"] = "80%"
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
            headers=response_headers,
        )
    finally:
        audit_event.latency_ms = max(0, round((time.perf_counter() - started) * 1000))
        writer.complete(reservation)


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
