"""Sensitivity classification and provider eligibility rules."""

from enum import Enum

from app.config import get_settings
from app.core.resilience.circuit_breaker import CircuitBreakerRegistry
from app.providers.base import Provider
from app.providers.registry import ProviderRegistry


class Sensitivity(Enum):
    STANDARD = "standard"
    SENSITIVE = "sensitive"


def eligible_providers(
    sensitivity: Sensitivity,
    registry: ProviderRegistry,
    breakers: CircuitBreakerRegistry | None = None,
) -> list[Provider]:
    """Return enabled providers in deterministic order for the requested sensitivity."""
    candidates = registry.list()
    if sensitivity is Sensitivity.SENSITIVE:
        candidates = [
            provider for provider in candidates if provider.is_local or provider.approved
        ]
    preference = [
        name.strip()
        for name in get_settings().provider_preference.split(",")
        if name.strip()
    ]
    ranks = {name: index for index, name in enumerate(preference)}
    ordered = [
        provider
        for _, provider in sorted(
            enumerate(candidates),
            key=lambda item: (
                ranks.get(item[1].name, len(ranks)),
                item[0],
            ),
        )
    ]
    return [
        provider
        for provider in ordered
        if provider.enabled
        and (breakers is None or not breakers.is_open(provider.name))
    ]
