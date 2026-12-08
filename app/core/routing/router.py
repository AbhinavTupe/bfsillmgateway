"""Sensitivity classification and provider eligibility rules."""

from enum import Enum

from app.providers.base import Provider
from app.providers.registry import ProviderRegistry


class Sensitivity(Enum):
    STANDARD = "standard"
    SENSITIVE = "sensitive"


def eligible_providers(
    sensitivity: Sensitivity,
    registry: ProviderRegistry,
) -> list[Provider]:
    """Return enabled providers in deterministic order for the requested sensitivity."""
    providers = {provider.name: provider for provider in registry.list()}
    if sensitivity is Sensitivity.STANDARD:
        ordered = [
            providers[name]
            for name in ("mock-cloud", "mock-local")
            if name in providers
        ]
    else:
        ordered = [
            provider
            for provider in registry.list()
            if provider.is_local or provider.approved
        ]
    return [provider for provider in ordered if provider.enabled]
