"""Administrative routes for teams and API keys."""

import csv
import io
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import StreamingResponse

from app.api.auth import require_admin_token
from app.db.models import AuditEventRecord, Team
from app.db.session import async_session, get_db_session
from app.repositories import audit_events
from app.repositories.audit_events import AuditFilters
from app.schemas.admin import (
    CreateApiKeyResponse,
    CreateTeamRequest,
    TeamLimitsRequest,
    TeamResponse,
)
from app.services import admin

router = APIRouter()
AdminAccess = Annotated[None, Depends(require_admin_token)]
DatabaseSession = Annotated[AsyncSession, Depends(get_db_session)]
_AUDIT_COLUMNS = (
    "id",
    "created_at",
    "request_id",
    "team_id",
    "key_prefix",
    "model_alias",
    "provider",
    "sensitivity",
    "redaction_count",
    "redaction_types",
    "status_code",
    "error_code",
    "latency_ms",
    "prompt_tokens",
    "completion_tokens",
    "streamed",
    "cost_usd",
    "injection_action",
    "injection_rule_ids",
    "attempts",
    "providers_tried",
)


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _parse_audit_filters(
    team_id: UUID | None = Query(default=None),
    from_value: datetime | None = Query(default=None, alias="from"),
    to_value: datetime | None = Query(default=None, alias="to"),
    sensitivity: str | None = Query(default=None),
) -> AuditFilters:
    normalized_sensitivity = sensitivity.upper() if sensitivity else None
    if normalized_sensitivity not in (None, "STANDARD", "SENSITIVE"):
        raise HTTPException(status_code=422, detail="Invalid sensitivity filter")
    from_utc = _utc(from_value) if from_value is not None else None
    to_utc = _utc(to_value) if to_value is not None else None
    if from_utc is not None and to_utc is not None and from_utc > to_utc:
        raise HTTPException(status_code=422, detail="'from' must not be after 'to'")
    return AuditFilters(
        team_id=team_id,
        from_=from_utc,
        to=to_utc,
        sensitivity=normalized_sensitivity,
    )


def _event_data(event: AuditEventRecord) -> dict[str, object]:
    created_at = event.created_at
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=UTC)
    return {
        "id": str(event.id),
        "created_at": created_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        "request_id": event.request_id,
        "team_id": str(event.team_id),
        "key_prefix": event.key_prefix,
        "model_alias": event.model_alias,
        "provider": event.provider,
        "sensitivity": event.sensitivity,
        "redaction_count": event.redaction_count,
        "redaction_types": event.redaction_types,
        "status_code": event.status_code,
        "error_code": event.error_code,
        "latency_ms": event.latency_ms,
        "prompt_tokens": event.prompt_tokens,
        "completion_tokens": event.completion_tokens,
        "streamed": event.streamed,
        "cost_usd": float(event.cost_usd) if event.cost_usd is not None else None,
        "injection_action": event.injection_action,
        "injection_rule_ids": event.injection_rule_ids,
        "attempts": event.attempts,
        "providers_tried": event.providers_tried,
    }


def _csv_safe(value: object) -> object:
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
        return f"'{value}"
    return value


@router.get("/audit")
async def list_audit_events(
    _: AdminAccess,
    session: DatabaseSession,
    filters: Annotated[AuditFilters, Depends(_parse_audit_filters)],
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
) -> dict[str, object]:
    events = await audit_events.list_events(
        session, filters=filters, limit=limit, offset=offset
    )
    return {"data": [_event_data(event) for event in events]}


@router.get("/audit/export.csv")
async def export_audit_events(
    _: AdminAccess,
    filters: Annotated[AuditFilters, Depends(_parse_audit_filters)],
    limit: int | None = Query(default=None, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
) -> StreamingResponse:
    async def content() -> AsyncIterator[str]:
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\r\n")
        writer.writerow(_AUDIT_COLUMNS)
        yield buffer.getvalue()
        buffer.seek(0)
        buffer.truncate(0)

        async with async_session() as session:
            count = 0
            async for event in audit_events.stream_events(
                session, filters=filters, limit=limit, offset=offset
            ):
                values = _event_data(event)
                row = [
                    json.dumps(values[column], sort_keys=True, separators=(",", ":"))
                    if column in ("redaction_types", "injection_rule_ids", "providers_tried")
                    else values[column]
                    for column in _AUDIT_COLUMNS
                ]
                writer.writerow([_csv_safe(value) for value in row])
                count += 1
                if count % 100 == 0:
                    yield buffer.getvalue()
                    buffer.seek(0)
                    buffer.truncate(0)
            if buffer.tell():
                yield buffer.getvalue()

    return StreamingResponse(
        content(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="audit.csv"'},
    )


@router.post("/teams", response_model=TeamResponse, status_code=status.HTTP_201_CREATED)
async def create_team(
    body: CreateTeamRequest,
    _: AdminAccess,
    session: DatabaseSession,
) -> Team:
    team = await admin.create_team(session, **body.model_dump())
    if team is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Team name exists")
    return team


@router.post(
    "/teams/{team_id}/keys",
    response_model=CreateApiKeyResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_api_key(
    team_id: UUID,
    _: AdminAccess,
    session: DatabaseSession,
) -> CreateApiKeyResponse:
    created = await admin.create_api_key(session, team_id=team_id)
    if created is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Team not found")
    api_key, plaintext = created
    return CreateApiKeyResponse(
        id=api_key.id,
        key=plaintext,
        prefix=api_key.prefix,
        created_at=api_key.created_at,
    )


@router.delete("/keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_api_key(
    key_id: UUID,
    _: AdminAccess,
    session: DatabaseSession,
) -> Response:
    revoked = await admin.revoke_api_key(session, key_id=key_id)
    if not revoked:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put("/teams/{team_id}/limits")
async def update_team_limits(
    team_id: UUID,
    body: TeamLimitsRequest,
    _: AdminAccess,
    session: DatabaseSession,
) -> dict[str, object]:
    team = await admin.update_team_limits(session, team_id=team_id, **body.model_dump())
    if team is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Team not found")
    return {
        "id": str(team.id),
        "rpm": team.rpm,
        "burst": team.burst,
        "monthly_budget_usd": (
            float(team.monthly_budget_usd) if team.monthly_budget_usd is not None else None
        ),
    }


@router.get("/teams/{team_id}/usage")
async def get_team_usage(
    team_id: UUID,
    request: Request,
    _: AdminAccess,
    session: DatabaseSession,
) -> dict[str, object]:
    team = await session.get(Team, team_id)
    if team is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Team not found")
    spend, degraded = await request.app.state.budget_store.get_spend(team_id)
    remaining = (
        max(Decimal("0"), team.monthly_budget_usd - spend)
        if team.monthly_budget_usd is not None
        else None
    )
    bucket_level = await request.app.state.rate_limiter.bucket_level(
        team_id, team.rpm, team.burst
    )
    return {
        "team_id": str(team.id),
        "month": datetime.now(UTC).strftime("%Y%m"),
        "spend_usd": float(spend),
        "budget_usd": (
            float(team.monthly_budget_usd) if team.monthly_budget_usd is not None else None
        ),
        "remaining_budget_usd": float(remaining) if remaining is not None else None,
        "bucket_level": bucket_level,
        "degraded": degraded,
    }
