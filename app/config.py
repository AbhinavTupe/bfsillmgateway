"""Environment-backed application settings."""

from decimal import Decimal
from functools import lru_cache
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PRICE_TABLE: dict[tuple[str, str], tuple[Decimal, Decimal]] = {
    ("mock-cloud", "default"): (Decimal("0.10"), Decimal("0.20")),
    ("mock-cloud", "fast"): (Decimal("0.05"), Decimal("0.10")),
    ("mock-local", "default"): (Decimal("0.01"), Decimal("0.02")),
    ("mock-local", "fast"): (Decimal("0.005"), Decimal("0.01")),
    ("ollama", "default"): (Decimal("0"), Decimal("0")),
    ("ollama", "fast"): (Decimal("0"), Decimal("0")),
    ("openai", "default"): (Decimal("0.00015"), Decimal("0.0006")),
    ("openai", "fast"): (Decimal("0.00015"), Decimal("0.0006")),
    ("anthropic", "default"): (Decimal("0.0008"), Decimal("0.004")),
    ("anthropic", "fast"): (Decimal("0.0008"), Decimal("0.004")),
}
UNKNOWN_MODEL_PRICE = (Decimal("0.01"), Decimal("0.03"))


class Settings(BaseSettings):
    """Settings are environment-overridable and have local development defaults."""

    database_url: str = "postgresql+asyncpg://gateway:gateway@localhost:5433/gateway"
    redis_url: str = "redis://localhost:6380/0"
    log_level: str = "INFO"
    environment: str = "production"
    metrics_enabled: bool = True
    admin_token: str = ""
    mock_control_enabled: bool = False
    audit_queue_size: int = 1000
    audit_batch_size: int = 100
    audit_flush_interval_seconds: float = 1.0
    fallback_factor: float = Field(default=0.5, gt=0, lt=1)
    injection_mode: Literal["off", "flag", "block"] = "block"
    injection_flag_threshold: int = Field(default=3, ge=1)
    injection_block_threshold: int = Field(default=8, ge=1)
    injection_max_message_chars: int = Field(default=8192, ge=1, le=1_000_000)
    provider_max_attempts: int = Field(default=2, ge=1, le=2)
    provider_backoff_base_seconds: float = Field(default=0.2, ge=0)
    provider_backoff_cap_seconds: float = Field(default=2.0, gt=0)
    provider_attempt_timeout_seconds: float = Field(default=10.0, gt=0)
    provider_request_deadline_seconds: float = Field(default=30.0, gt=0)
    provider_breaker_failure_threshold: int = Field(default=5, ge=1)
    provider_breaker_cooldown_seconds: float = Field(default=10.0, gt=0)
    breaker_window_seconds: int = Field(default=30, ge=1)
    breaker_min_requests: int = Field(default=20, ge=1)
    breaker_failure_rate: float = Field(default=0.5, ge=0, le=1)
    stream_idle_timeout_seconds: float = Field(default=30.0, gt=0)
    mock_stream_chunk_size: int = Field(default=12, ge=1)
    ollama_enabled: bool = False
    ollama_base_url: str = "http://host.docker.internal:11434/v1"
    ollama_model_default: str = "llama3.2:1b"
    ollama_model_fast: str = "llama3.2:1b"
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    openai_approved_for_sensitive: bool = False
    openai_model_default: str = "gpt-4o-mini"
    openai_model_fast: str = "gpt-4o-mini"
    anthropic_api_key: str = ""
    anthropic_base_url: str = "https://api.anthropic.com/v1"
    anthropic_approved_for_sensitive: bool = False
    anthropic_model_default: str = "claude-3-5-haiku-latest"
    anthropic_model_fast: str = "claude-3-5-haiku-latest"
    anthropic_default_max_tokens: int = Field(default=256, ge=1)
    provider_preference: str = "ollama,openai,anthropic,mock-cloud,mock-local"

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    @model_validator(mode="after")
    def validate_injection_thresholds(self) -> "Settings":
        if self.injection_block_threshold < self.injection_flag_threshold:
            raise ValueError("Injection block threshold must be at least the flag threshold")
        return self


@lru_cache
def get_settings() -> Settings:
    """Reuse one settings object for the process."""
    return Settings()
