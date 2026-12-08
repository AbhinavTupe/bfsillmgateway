"""Request and response models for team and API-key administration."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field


class CreateTeamRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    rpm: int = Field(gt=0)
    burst: int = Field(gt=0)


class TeamResponse(BaseModel):
    id: UUID
    name: str
    rpm: int
    burst: int
    created_at: datetime


class CreateApiKeyResponse(BaseModel):
    id: UUID
    key: str
    prefix: str
    created_at: datetime


class WhoAmIResponse(BaseModel):
    id: UUID
    name: str
