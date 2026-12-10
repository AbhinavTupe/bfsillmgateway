"""Anthropic Messages API provider adapter."""

import json
from collections.abc import AsyncIterator

import httpx

from app.core.resilience.circuit_breaker import CircuitBreaker, CircuitState
from app.providers.base import ChatRequest, ChatResult, ProviderError, ProviderStreamChunk
from app.providers.openai_compat import _retry_after, _sse_events


class AnthropicProvider:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        approved: bool,
        models: dict[str, str],
        default_max_tokens: int,
        client: httpx.AsyncClient,
        breaker: CircuitBreaker | None = None,
    ) -> None:
        self.name = "anthropic"
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.is_local = False
        self.approved = approved
        self.enabled = True
        self.models = dict(models)
        self.default_max_tokens = default_max_tokens
        self.client = client
        self.breaker = breaker

    def _payload(self, req: ChatRequest, *, stream: bool) -> dict[str, object]:
        system = [
            str(message["content"])
            for message in req.messages
            if message.get("role") == "system" and isinstance(message.get("content"), str)
        ]
        messages = [
            message
            for message in req.messages
            if message.get("role") != "system"
        ]
        payload: dict[str, object] = {
            "model": self._model(req.model_alias),
            "messages": messages,
            "max_tokens": (
                req.max_tokens if req.max_tokens is not None else self.default_max_tokens
            ),
            "stream": stream,
        }
        if system:
            payload["system"] = "\n".join(system)
        if req.temperature is not None:
            payload["temperature"] = req.temperature
        return payload

    def _model(self, alias: str) -> str:
        try:
            return self.models[alias]
        except KeyError:
            raise ProviderError("Provider model alias is not configured") from None

    def _headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
        }

    async def complete(self, req: ChatRequest) -> ChatResult:
        try:
            response = await self.client.post(
                f"{self.base_url}/messages",
                headers=self._headers(),
                json=self._payload(req, stream=False),
            )
        except httpx.TimeoutException:
            raise ProviderError("Provider request timed out", retryable=True) from None
        except httpx.RequestError:
            raise ProviderError("Provider connection failed", retryable=True) from None
        self._raise_for_status(response)
        try:
            data = response.json()
            text = "".join(
                block.get("text", "")
                for block in data["content"]
                if block.get("type") == "text"
            )
            usage = data.get("usage") or {}
            return ChatResult(
                text=text,
                prompt_tokens=int(usage.get("input_tokens", 0)),
                completion_tokens=int(usage.get("output_tokens", 0)),
                finish_reason=data.get("stop_reason") or "stop",
                provider=self.name,
            )
        except (AttributeError, KeyError, TypeError, ValueError, UnicodeDecodeError):
            raise ProviderError(
                "Provider returned an invalid response", status=502
            ) from None

    def stream(self, req: ChatRequest) -> AsyncIterator[str | ProviderStreamChunk]:
        async def chunks() -> AsyncIterator[str | ProviderStreamChunk]:
            prompt_tokens: int | None = None
            completion_tokens: int | None = None
            finish_reason: str | None = None
            try:
                async with self.client.stream(
                    "POST",
                    f"{self.base_url}/messages",
                    headers=self._headers(),
                    json=self._payload(req, stream=True),
                ) as response:
                    self._raise_for_status(response)
                    async for event_name, data in _sse_events(response):
                        try:
                            event = json.loads(data)
                        except json.JSONDecodeError:
                            raise ProviderError(
                                "Provider returned an invalid stream", status=502
                            ) from None
                        if not isinstance(event, dict):
                            raise ProviderError(
                                "Provider returned an invalid stream", status=502
                            )
                        event_type = event.get("type") or event_name
                        if event_type == "message_start":
                            usage = event.get("message", {}).get("usage", {})
                            if "input_tokens" in usage:
                                prompt_tokens = int(usage["input_tokens"])
                        elif event_type == "content_block_delta":
                            delta = event.get("delta", {})
                            if delta.get("type") == "text_delta" and delta.get("text"):
                                yield str(delta["text"])
                        elif event_type == "message_delta":
                            delta = event.get("delta", {})
                            finish_reason = delta.get("stop_reason") or finish_reason
                            usage = event.get("usage", {})
                            if "output_tokens" in usage:
                                completion_tokens = int(usage["output_tokens"])
                        elif event_type == "message_stop":
                            yield ProviderStreamChunk(
                                finish_reason=finish_reason or "stop",
                                prompt_tokens=prompt_tokens,
                                completion_tokens=completion_tokens,
                            )
                if (
                    prompt_tokens is not None
                    or completion_tokens is not None
                    or finish_reason is not None
                ):
                    yield ProviderStreamChunk(
                        finish_reason=finish_reason or "stop",
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens,
                    )
            except httpx.TimeoutException:
                raise ProviderError(
                    "Provider stream timed out", retryable=True, status=504
                ) from None
            except httpx.RequestError:
                raise ProviderError("Provider stream connection failed", retryable=True) from None

        return chunks()

    async def healthy(self) -> bool:
        return self.enabled and bool(self.api_key) and not (
            self.breaker is not None and self.breaker.state is CircuitState.OPEN
        )

    @staticmethod
    def _raise_for_status(response: httpx.Response) -> None:
        if response.is_success:
            return
        status = response.status_code
        raise ProviderError(
            "Provider request failed",
            retryable=status == 429 or status >= 500,
            status=status,
            retry_after=_retry_after(response),
        )
