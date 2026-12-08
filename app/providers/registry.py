"""Provider registry and the providers available in this task."""

from app.providers.base import Provider
from app.providers.mock import mock_cloud, mock_local


class ProviderRegistry:
    def __init__(self) -> None:
        self._providers: dict[str, Provider] = {}

    def register(self, provider: Provider) -> None:
        self._providers[provider.name] = provider

    def get(self, name: str) -> Provider:
        return self._providers[name]

    def list(self) -> list[Provider]:
        return list(self._providers.values())


registry = ProviderRegistry()
registry.register(mock_cloud)
registry.register(mock_local)
