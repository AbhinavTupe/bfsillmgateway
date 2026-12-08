"""Environment-backed application settings."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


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

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")


@lru_cache
def get_settings() -> Settings:
    """Reuse one settings object for the process."""
    return Settings()
