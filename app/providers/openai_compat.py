"""OpenAI-compatible chat-completions provider adapter."""

import json
from collections.abc import AsyncIterator

import httpx

from app.core.resilience.circuit_breaker import CircuitBreaker, CircuitState
from app.providers.base import ChatRequest, ChatResult, ProviderError, ProviderStreamChunk


class OpenAICompatibleProvider:
    def __init__(
        self,
        *,
        name: str,
        base_url: str,
        api_key: str,
        is_local: bool,
        approved: bool,
        models: dict[str, str],
        client: httpx.AsyncClient,
        breaker: CircuitBreaker | None = None,
    ) -> None:
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.is_local = is_local
        self.approved = approved
        self.enabled = True
        self.models = dict(models)
        self.client = client
        self.breaker = breaker

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _payload(self, req: ChatRequest, *, stream: bool) -> dict[str, object]:
        payload: dict[str, object] = {
            "model": self._model(req.model_alias),
            "messages": req.messages,
            "stream": stream,
        }
        if req.max_tokens is not None:
            payload["max_tokens"] = req.max_tokens
        if req.temperature is not None:
            payload["temperature"] = req.temperature
        if stream:
            payload["stream_options"] = {"include_usage": True}
        return payload

    def _model(self, alias: str) -> str:
        try:
            return self.models[alias]
        except KeyError:
            raise ProviderError("Provider model alias is not configured") from None

    async def complete(self, req: ChatRequest) -> ChatResult:
        try:
            response = await self.client.post(
                f"{self.base_url}/chat/completions",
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
            choice = data["choices"][0]
            usage = data.get("usage") or {}
            text = choice["message"].get("content") or ""
            return ChatResult(
                text=text,
                prompt_tokens=int(usage.get("prompt_tokens", 0)),
                completion_tokens=int(usage.get("completion_tokens", 0)),
                finish_reason=choice.get("finish_reason") or "stop",
                provider=self.name,
            )
        except (
            AttributeError,
            IndexError,
            KeyError,
            TypeError,
            ValueError,
            UnicodeDecodeError,
        ):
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
                    f"{self.base_url}/chat/completions",
                    headers=self._headers(),
                    json=self._payload(req, stream=True),
                ) as response:
                    self._raise_for_status(response)
                    async for _, data in _sse_events(response):
                        if data == "[DONE]":
                            break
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
                        usage = event.get("usage") or {}
                        if usage:
                            prompt_tokens = int(usage.get("prompt_tokens", 0))
                            completion_tokens = int(usage.get("completion_tokens", 0))
                        choices = event.get("choices") or []
                        if choices:
                            choice = choices[0]
                            delta = choice.get("delta") or {}
                            content = delta.get("content")
                            finish_reason = choice.get("finish_reason") or finish_reason
                            if content:
                                yield str(content)
                            if choice.get("finish_reason") is not None:
                                yield ProviderStreamChunk(finish_reason=finish_reason)
                        elif usage:
                            yield ProviderStreamChunk(
                                prompt_tokens=prompt_tokens,
                                completion_tokens=completion_tokens,
                            )
                if prompt_tokens is not None or completion_tokens is not None:
                    yield ProviderStreamChunk(
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens,
                        finish_reason=finish_reason,
                    )
            except httpx.TimeoutException:
                raise ProviderError(
                    "Provider stream timed out", retryable=True, status=504
                ) from None
            except httpx.RequestError:
                raise ProviderError("Provider stream connection failed", retryable=True) from None

        return chunks()

    async def healthy(self) -> bool:
        if not self.enabled:
            return False
        if self.is_local:
            root = self.base_url.removesuffix("/v1")
            try:
                response = await self.client.get(f"{root}/api/tags", timeout=2.0)
                return response.is_success
            except httpx.RequestError:
                return False
        return bool(self.api_key) and not (
            self.breaker is not None and self.breaker.state is CircuitState.OPEN
        )

    @staticmethod
    def _raise_for_status(response: httpx.Response) -> None:
        if response.is_success:
            return
        status = response.status_code
        retryable = status == 429 or status >= 500
        retry_after = _retry_after(response)
        raise ProviderError(
            "Provider request failed",
            retryable=retryable,
            status=status,
            retry_after=retry_after,
        )


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After")
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        return None


async def _sse_events(
    response: httpx.Response,
) -> AsyncIterator[tuple[str | None, str]]:
    event_name: str | None = None
    data_lines: list[str] = []
    async for line in response.aiter_lines():
        if not line:
            if data_lines:
                yield event_name, "\n".join(data_lines)
            event_name = None
            data_lines = []
        elif line.startswith("event:"):
            event_name = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
    if data_lines:
        yield event_name, "\n".join(data_lines)
