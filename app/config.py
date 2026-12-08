"""Environment-backed application settings."""

from decimal import Decimal
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PRICE_TABLE: dict[tuple[str, str], tuple[Decimal, Decimal]] = {
    ("mock-cloud", "default"): (Decimal("0.10"), Decimal("0.20")),
    ("mock-cloud", "fast"): (Decimal("0.05"), Decimal("0.10")),
    ("mock-local", "default"): (Decimal("0.01"), Decimal("0.02")),
    ("mock-local", "fast"): (Decimal("0.005"), Decimal("0.01")),
    ("ollama", "default"): (Decimal("0"), Decimal("0")),
    ("ollama", "fast"): (Decimal("0"), Decimal("0")),
}


class Settings(BaseSettings):
    """Settings are environment-overridable and have local development defaults."""

    database_url: str = "postgresql+asyncpg://gateway:gateway@localhost:5433/gateway"
    redis_url: str = "redis://localhost:6380/0"
    log_level: str = "INFO"
    environment: str = "production"
    admin_token: str = ""
    audit_queue_size: int = 1000
    audit_batch_size: int = 100
    audit_flush_interval_seconds: float = 1.0
    fallback_factor: float = Field(default=0.5, gt=0, lt=1)

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")


@lru_cache
def get_settings() -> Settings:
    """Reuse one settings object for the process."""
    return Settings()
