"""Request and response models for team and API-key administration."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, Field


class CreateTeamRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    rpm: int = Field(gt=0, le=1_000_000)
    burst: int = Field(gt=0, le=1_000_000)
    monthly_budget_usd: Decimal | None = Field(default=None, gt=0, le=1_000_000)


class TeamLimitsRequest(BaseModel):
    rpm: int = Field(gt=0, le=1_000_000)
    burst: int = Field(gt=0, le=1_000_000)
    monthly_budget_usd: Decimal | None = Field(default=None, gt=0, le=1_000_000)


class TeamResponse(BaseModel):
    id: UUID
    name: str
    rpm: int
    burst: int
    monthly_budget_usd: Decimal | None = None
    created_at: datetime


class CreateApiKeyResponse(BaseModel):
    id: UUID
    key: str
    prefix: str
    created_at: datetime


