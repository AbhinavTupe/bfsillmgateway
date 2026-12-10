"""Metadata-only audit event data."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4


@dataclass(slots=True)
class AuditEvent:
    request_id: str
    team_id: UUID
    key_prefix: str
    model_alias: str
    sensitivity: str = "SENSITIVE"
    provider: str | None = None
    redaction_count: int = 0
    redaction_types: dict[str, int] = field(default_factory=dict)
    status_code: int = 500
    error_code: str | None = "internal_error"
    latency_ms: int = 0
    prompt_tokens: int = 0
    completion_tokens: int | None = None
    cost_usd: Decimal | None = None
    streamed: bool = False
    id: UUID = field(default_factory=uuid4)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    injection_action: str = "none"
    injection_rule_ids: list[str] = field(default_factory=list)
    attempts: int = 1
    providers_tried: list[str] = field(default_factory=list)
