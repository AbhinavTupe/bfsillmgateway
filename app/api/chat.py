"""Authenticated non-streaming OpenAI-compatible chat endpoints."""

import asyncio
import json
import logging
import math
import time
from collections import Counter
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Annotated
from uuid import uuid4

import httpx
from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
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
from app.core.resilience import (
    execute_stream_with_retries,
    execute_with_retries,
    is_retryable_provider_error,
)
from app.core.resilience.retry import ProviderExecution, StreamExecution
from app.core.routing.classify import classify
from app.core.routing.router import Sensitivity, eligible_providers
from app.db.session import get_db_session
from app.metrics import safe_record
from app.providers.base import ChatRequest, ProviderError, ProviderStreamChunk
from app.providers.registry import registry
from app.schemas.errors import error_response
from app.schemas.openai import ChatCompletionRequest

router = APIRouter()
_MODEL_ALIASES = {"default", "fast"}
logger = logging.getLogger(__name__)


def _invalid_request(request: Request, message: str) -> JSONResponse:
    request.state.metrics_outcome = "invalid_request"
    body = error_response(
        message=message,
        error_type="invalid_request",
        code="invalid_request",
        request_id=request.state.request_id,
    )
    return JSONResponse(status_code=400, content=body.model_dump())


def _audit_unavailable(request: Request) -> JSONResponse:
    request.state.metrics_outcome = "audit_unavailable"
    body = error_response(
        message="Audit logging is unavailable",
        error_type="audit_unavailable",
        code="audit_unavailable",
        request_id=request.state.request_id,
    )
    return JSONResponse(status_code=503, content=body.model_dump())


def _record_provider_execution(
    request: Request,
    provider_name: str,
    execution: ProviderExecution | StreamExecution,
    *,
    succeeded: bool,
) -> None:
    if not execution.admitted:
        safe_record(
            request.app.state.metrics,
            "record_provider_attempt",
            provider_name,
            "skipped_breaker_open",
        )
        return
    if execution.attempts == 0:
        return

    metrics = request.app.state.metrics
    request.state.metrics_provider = provider_name
    if execution.attempt_results:
        for result in execution.attempt_results:
            safe_record(metrics, "record_provider_attempt", provider_name, result)
    else:
        result = "ok" if succeeded else "timeout"
        safe_record(metrics, "record_provider_attempt", provider_name, result)


def _sse_data(payload: dict[str, object] | str) -> str:
    data = payload if isinstance(payload, str) else json.dumps(payload, separators=(",", ":"))
    return f"data: {data}\n\n"


def _rate_limit_headers(burst: int, remaining: int) -> dict[str, str]:
    return {
        "X-RateLimit-Limit": str(burst),
        "X-RateLimit-Remaining": str(max(0, min(burst, math.floor(remaining)))),
    }


def _completion_chunk(
    *,
    completion_id: str,
    created: int,
    model: str,
    delta: dict[str, str],
    finish_reason: str | None = None,
) -> dict[str, object]:
    return {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }


@router.post("/chat/completions")
async def create_chat_completion(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> Response:
    started = time.perf_counter()
    request.state.metrics_sensitivity = "unknown"
    request.state.metrics_provider = "none"
    request.state.metrics_stream = False
    try:
        raw_body = await request.body()
        payload = json.loads(raw_body)
        body = ChatCompletionRequest.model_validate(payload)
    except (json.JSONDecodeError, UnicodeDecodeError, ValidationError):
        return _invalid_request(request, "Invalid chat completion request")

    if body.model not in _MODEL_ALIASES:
        return _invalid_request(request, "Unknown model alias")
    request.state.metrics_stream = body.stream

    try:
        team = await require_team_key(request, session)
    except (SQLAlchemyError, OSError):
        return _audit_unavailable(request)
    audit_event = AuditEvent(
        request_id=request.state.request_id,
        team_id=team.id,
        key_prefix=team.key_prefix,
        model_alias=body.model,
        streamed=body.stream,
    )
    writer = request.app.state.audit_writer
    try:
        reservation = writer.reserve(audit_event)
    except AuditUnavailableError:
        return _audit_unavailable(request)

    defer_audit = False
    try:
        rate_decision = await request.app.state.rate_limiter.check(
            team.id, team.rpm, team.burst
        )
        if rate_decision.degraded:
            safe_record(request.app.state.metrics, "record_rate_limit_fallback")
        if not rate_decision.allowed:
            request.state.metrics_outcome = "rate_limited"
            safe_record(request.app.state.metrics, "record_rate_limited")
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
                    **_rate_limit_headers(team.burst, rate_decision.remaining),
                },
            )

        budget_store = request.app.state.budget_store
        if team.monthly_budget_usd is not None:
            spend, _ = await budget_store.get_spend(team.id)
            if spend >= team.monthly_budget_usd:
                request.state.metrics_outcome = "budget_exceeded"
                safe_record(request.app.state.metrics, "record_budget_exceeded")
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
        safe_record(
            request.app.state.metrics, "record_injection", injection_result.action
        )
        if injection_result.action == "blocked":
            request.state.metrics_outcome = "injection_blocked"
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
            request.state.metrics_outcome = "compliance_check_failed"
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
        safe_record(
            request.app.state.metrics,
            "record_redactions",
            [finding.type for finding in redaction.findings],
        )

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
            request.state.metrics_outcome = "compliance_check_failed"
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
        request.state.metrics_sensitivity = (
            "sensitive"
            if sensitivity is Sensitivity.SENSITIVE
            else "normal"
        )
        settings = get_settings()
        breakers = request.app.state.circuit_breakers
        deadline = time.monotonic() + settings.provider_request_deadline_seconds
        eligible = eligible_providers(
            sensitivity,
            registry,
            breakers,
            on_breaker_open=lambda provider: safe_record(
                request.app.state.metrics,
                "record_provider_attempt",
                provider.name,
                "skipped_breaker_open",
            ),
        )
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
            request.state.metrics_outcome = error_code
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
            stream=body.stream,
            request_id=request.state.request_id,
        )
        if body.stream:
            attempts = 0
            providers_tried: list[str] = []
            selected_provider = None
            selected_iterator = None
            first_chunk: str | ProviderStreamChunk | None = None
            last_error: ProviderError | None = None
            deadline_exceeded = False
            last_timed_out = False
            last_attempted_provider: str | None = None
            for provider in healthy_eligible:
                execution = await execute_stream_with_retries(
                    provider,
                    chat_request,
                    breakers.get(provider.name),
                    max_attempts=settings.provider_max_attempts,
                    backoff_base_seconds=settings.provider_backoff_base_seconds,
                    backoff_cap_seconds=settings.provider_backoff_cap_seconds,
                    per_attempt_timeout_seconds=settings.provider_attempt_timeout_seconds,
                    deadline=deadline,
                )
                _record_provider_execution(
                    request,
                    provider.name,
                    execution,
                    succeeded=execution.iterator is not None,
                )
                if execution.attempts:
                    if last_attempted_provider is not None:
                        safe_record(
                            request.app.state.metrics,
                            "record_failover",
                            last_attempted_provider,
                            provider.name,
                        )
                    last_attempted_provider = provider.name
                if not execution.admitted:
                    continue
                attempts += execution.attempts
                if execution.attempts and provider.name not in providers_tried:
                    providers_tried.append(provider.name)
                audit_event.provider = provider.name
                if execution.iterator is not None:
                    selected_provider = provider
                    selected_iterator = execution.iterator
                    first_chunk = execution.first_chunk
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
            if selected_provider is None or selected_iterator is None:
                if deadline_exceeded or last_timed_out:
                    status_code = 504
                    error_code = "upstream_timeout"
                    message = "The upstream provider timed out"
                    request.state.metrics_outcome = "upstream_timeout"
                elif attempts == 0:
                    status_code = 503
                    error_code = "no_eligible_provider"
                    message = "No eligible provider is available"
                    request.state.metrics_outcome = "no_eligible_provider"
                else:
                    status_code = 502
                    error_code = "upstream_error"
                    message = "The upstream provider failed"
                    request.state.metrics_outcome = "upstream_error"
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

            provider_name = selected_provider.name
            completion_id = f"chatcmpl-{uuid4().hex}"
            created = int(time.time())
            prompt_estimate = sum(
                len(message["content"].split())
                for message in redaction.messages
                if isinstance(message.get("content"), str)
            )
            audit_event.status_code = 200
            audit_event.error_code = None
            audit_event.provider = provider_name
            request.state.metrics_provider = provider_name
            request.state.metrics_outcome = "ok"
            stream_breaker = breakers.get(provider_name)
            response_headers = {
                "X-Gateway-Provider": provider_name,
                "X-Gateway-Attempts": str(attempts),
                "X-Gateway-Sensitivity": sensitivity.value.upper(),
                "X-Gateway-Redactions": str(redaction.count),
                "X-Gateway-Injection": injection_header,
                **_rate_limit_headers(team.burst, rate_decision.remaining),
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            }

            async def stream_response() -> AsyncIterator[str]:
                emitted_text = ""
                provider_prompt_tokens: int | None = None
                provider_completion_tokens: int | None = None
                finish_reason = "stop"
                stream_error: tuple[str, str] | None = None
                completed = False
                first_content_seen = False
                try:
                    yield _sse_data(
                        _completion_chunk(
                            completion_id=completion_id,
                            created=created,
                            model=body.model,
                            delta={"role": "assistant"},
                        )
                    )
                    current_chunk = first_chunk
                    while True:
                        if isinstance(current_chunk, ProviderStreamChunk):
                            content = current_chunk.content
                            if current_chunk.prompt_tokens is not None:
                                provider_prompt_tokens = current_chunk.prompt_tokens
                            if current_chunk.completion_tokens is not None:
                                provider_completion_tokens = current_chunk.completion_tokens
                            if current_chunk.finish_reason is not None:
                                finish_reason = current_chunk.finish_reason
                        else:
                            content = current_chunk
                        if content:
                            if not first_content_seen:
                                safe_record(
                                    request.app.state.metrics,
                                    "observe_stream_ttfb",
                                    time.perf_counter() - started,
                                )
                                first_content_seen = True
                            yield _sse_data(
                                _completion_chunk(
                                    completion_id=completion_id,
                                    created=created,
                                    model=body.model,
                                    delta={"content": content},
                                )
                            )
                            emitted_text += content

                        try:
                            current_chunk = await asyncio.wait_for(
                                anext(selected_iterator),
                                timeout=settings.stream_idle_timeout_seconds,
                            )
                        except StopAsyncIteration:
                            completed = True
                            break
                        except (TimeoutError, httpx.TimeoutException):
                            stream_error = (
                                "upstream_timeout",
                                "The upstream provider timed out while streaming",
                            )
                            stream_breaker.record_failure()
                            break
                        except ProviderError:
                            stream_error = (
                                "upstream_error",
                                "The upstream provider failed while streaming",
                            )
                            stream_breaker.record_failure()
                            break
                        except (ConnectionError, OSError, httpx.NetworkError):
                            stream_error = (
                                "upstream_error",
                                "The upstream provider failed while streaming",
                            )
                            stream_breaker.record_failure()
                            break
                        except Exception:
                            logger.warning(
                                "provider.stream.failed", extra={"provider": provider_name}
                            )
                            stream_error = (
                                "upstream_error",
                                "The upstream provider failed while streaming",
                            )
                            stream_breaker.record_failure()
                            break

                    if completed:
                        stream_breaker.record_success()
                        yield _sse_data(
                            _completion_chunk(
                                completion_id=completion_id,
                                created=created,
                                model=body.model,
                                delta={},
                                finish_reason=finish_reason,
                            )
                        )
                    else:
                        error_code, message = stream_error or (
                            "upstream_error",
                            "The upstream provider failed while streaming",
                        )
                        audit_event.error_code = "stream_interrupted"
                        request.state.metrics_outcome = "stream_interrupted"
                        yield _sse_data(
                            {
                                "error": {
                                    "message": message,
                                    "type": error_code,
                                    "code": error_code,
                                    "request_id": request.state.request_id,
                                }
                            }
                        )
                    yield _sse_data("[DONE]")
                except asyncio.CancelledError:
                    audit_event.error_code = "client_disconnected"
                    request.state.metrics_outcome = "client_disconnected"
                    stream_breaker.abandon()
                finally:
                    try:
                        closer = getattr(selected_iterator, "aclose", None)
                        if closer is not None:
                            await closer()
                    except (RuntimeError, OSError, ProviderError):
                        logger.warning(
                            "provider.stream.close_failed", extra={"provider": provider_name}
                        )
                    try:
                        prompt_tokens = (
                            provider_prompt_tokens
                            if provider_prompt_tokens is not None
                            else prompt_estimate
                        )
                        completion_tokens = (
                            provider_completion_tokens
                            if provider_completion_tokens is not None and completed
                            else len(emitted_text.split())
                        )
                        audit_event.prompt_tokens = prompt_tokens
                        audit_event.completion_tokens = completion_tokens
                        audit_event.cost_usd = estimate_cost(
                            provider_name,
                            body.model,
                            prompt_tokens,
                            completion_tokens,
                        )
                        safe_record(
                            request.app.state.metrics,
                            "record_usage",
                            provider_name,
                            "prompt",
                            prompt_tokens,
                        )
                        safe_record(
                            request.app.state.metrics,
                            "record_usage",
                            provider_name,
                            "completion",
                            completion_tokens,
                        )
                        safe_record(
                            request.app.state.metrics,
                            "record_cost",
                            provider_name,
                            float(audit_event.cost_usd),
                        )
                        await budget_store.add_spend(team.id, audit_event.cost_usd)
                    finally:
                        audit_event.latency_ms = max(
                            0, round((time.perf_counter() - started) * 1000)
                        )
                        writer.complete(reservation)

            defer_audit = True
            return StreamingResponse(
                stream_response(),
                media_type="text/event-stream",
                headers=response_headers,
            )

        attempts = 0
        providers_tried: list[str] = []
        result = None
        last_error: ProviderError | None = None
        deadline_exceeded = False
        last_timed_out = False
        last_attempted_provider = None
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
            _record_provider_execution(
                request,
                provider.name,
                execution,
                succeeded=execution.result is not None,
            )
            if execution.attempts:
                if last_attempted_provider is not None:
                    safe_record(
                        request.app.state.metrics,
                        "record_failover",
                        last_attempted_provider,
                        provider.name,
                    )
                last_attempted_provider = provider.name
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
                request.state.metrics_outcome = "upstream_timeout"
            elif attempts == 0:
                status_code = 503
                error_code = "no_eligible_provider"
                message = "No eligible provider is available"
                request.state.metrics_outcome = "no_eligible_provider"
            else:
                status_code = 502
                error_code = "upstream_error"
                message = "The upstream provider failed"
                request.state.metrics_outcome = "upstream_error"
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
        request.state.metrics_provider = result.provider
        request.state.metrics_outcome = "ok"
        audit_event.prompt_tokens = result.prompt_tokens
        audit_event.completion_tokens = result.completion_tokens
        audit_event.cost_usd = estimate_cost(
            result.provider,
            body.model,
            result.prompt_tokens,
            result.completion_tokens,
        )
        safe_record(
            request.app.state.metrics,
            "record_usage",
            result.provider,
            "prompt",
            result.prompt_tokens,
        )
        safe_record(
            request.app.state.metrics,
            "record_usage",
            result.provider,
            "completion",
            result.completion_tokens,
        )
        safe_record(
            request.app.state.metrics,
            "record_cost",
            result.provider,
            float(audit_event.cost_usd),
        )
        current_spend, _ = await budget_store.add_spend(team.id, audit_event.cost_usd)
        response_headers = {
            "X-Gateway-Provider": result.provider,
            "X-Gateway-Attempts": str(attempts),
            "X-Gateway-Sensitivity": sensitivity.value.upper(),
            "X-Gateway-Redactions": str(redaction.count),
            "X-Gateway-Injection": injection_header,
            **_rate_limit_headers(team.burst, rate_decision.remaining),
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
        if not defer_audit:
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
