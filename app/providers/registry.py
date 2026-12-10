"""Provider registry and the providers available in this task."""

import httpx

from app.config import Settings
from app.core.resilience.circuit_breaker import CircuitBreakerRegistry
from app.providers.anthropic import AnthropicProvider
from app.providers.base import Provider
from app.providers.mock import mock_cloud, mock_local
from app.providers.openai_compat import OpenAICompatibleProvider


class ProviderRegistry:
    def __init__(self) -> None:
        self._providers: dict[str, Provider] = {}

    def register(self, provider: Provider) -> None:
        self._providers[provider.name] = provider

    def unregister(self, name: str) -> None:
        self._providers.pop(name, None)

    def get(self, name: str) -> Provider:
        return self._providers[name]

    def list(self) -> list[Provider]:
        return list(self._providers.values())


registry = ProviderRegistry()
registry.register(mock_cloud)
registry.register(mock_local)


def register_configured_providers(
    client: httpx.AsyncClient,
    settings: Settings,
    breakers: CircuitBreakerRegistry,
) -> None:
    """Register only real providers that are enabled and have required credentials."""
    unregister_real_providers()
    for provider in configured_providers(client, settings, breakers):
        registry.register(provider)


def configured_providers(
    client: httpx.AsyncClient,
    settings: Settings,
    breakers: CircuitBreakerRegistry | None = None,
) -> list[Provider]:
    """Create real adapters from environment-backed settings."""
    providers: list[Provider] = []
    if settings.ollama_enabled:
        providers.append(
            OpenAICompatibleProvider(
                name="ollama",
                base_url=settings.ollama_base_url,
                api_key="",
                is_local=True,
                approved=True,
                models={
                    "default": settings.ollama_model_default,
                    "fast": settings.ollama_model_fast,
                },
                client=client,
            )
        )
    if settings.openai_api_key:
        providers.append(
            OpenAICompatibleProvider(
                name="openai",
                base_url=settings.openai_base_url,
                api_key=settings.openai_api_key,
                is_local=False,
                approved=settings.openai_approved_for_sensitive,
                models={
                    "default": settings.openai_model_default,
                    "fast": settings.openai_model_fast,
                },
                client=client,
                breaker=breakers.get("openai") if breakers else None,
            )
        )
    if settings.anthropic_api_key:
        providers.append(
            AnthropicProvider(
                base_url=settings.anthropic_base_url,
                api_key=settings.anthropic_api_key,
                approved=settings.anthropic_approved_for_sensitive,
                models={
                    "default": settings.anthropic_model_default,
                    "fast": settings.anthropic_model_fast,
                },
                default_max_tokens=settings.anthropic_default_max_tokens,
                client=client,
                breaker=breakers.get("anthropic") if breakers else None,
            )
        )
    return providers


def unregister_real_providers() -> None:
    for name in ("ollama", "openai", "anthropic"):
        registry.unregister(name)
