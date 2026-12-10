# SSE streaming

`POST /v1/chat/completions` accepts `"stream": true` and returns OpenAI-style
`text/event-stream` chunks. The gateway runs authentication, rate limiting, budget admission,
injection checks, PII redaction, classification, and sensitivity-constrained routing before
opening a provider stream. Providers receive only the redacted messages. Rejections in these
stages remain normal OpenAI-shaped JSON responses.

The gateway starts each healthy, eligible provider stream and waits up to
`PROVIDER_ATTEMPT_TIMEOUT_SECONDS` for its first chunk. Retry/backoff and eligible-provider
failover are allowed only before that first chunk is obtained. If all attempts fail, the response
is a normal JSON `502`, `503`, or `504` using the provider status mapping in
[resilience.md](resilience.md). A SENSITIVE request can never expand its eligible provider set
to include a cloud provider.

Once a first chunk is available, the gateway commits to that provider and starts the SSE
response. It sends an assistant-role chunk, content deltas, a final chunk with `finish_reason`,
and `data: [DONE]`. The response includes provider, sensitivity, redaction, injection, and
attempt headers, plus `Cache-Control: no-cache` and `X-Accel-Buffering: no`. There is no
failover after stream output begins, so output from different providers is never mixed.

The `STREAM_IDLE_TIMEOUT_SECONDS` setting (default 30 seconds) bounds the wait between
upstream chunks. On an upstream error or idle timeout, the gateway emits one generic
OpenAI-shaped SSE error (`upstream_error` or `upstream_timeout`) followed by `[DONE]`; provider
exception details are never sent. The audit row uses HTTP status 200 because the response has
already started, with `error_code=stream_interrupted`. On client disconnect the gateway cancels
and closes the upstream iterator, sends no further events, and audits
`error_code=client_disconnected`.

Audit and budget updates use the existing request reservation and happen when the stream ends,
including on interruption and disconnect. Audit data contains no prompt or response text. If a
provider emits token usage in a `ProviderStreamChunk`, it is used for a completed stream;
otherwise counts are estimated as whitespace-separated words in the redacted prompt and
delivered output. This estimate is intentionally simple and can differ materially from a
provider tokenizer. Interrupted streams are charged for the prompt and only the output chunks
successfully handed to the client.

Settings:

| Environment variable | Default | Purpose |
|---|---:|---|
| `STREAM_IDLE_TIMEOUT_SECONDS` | `30` | Maximum wait between upstream chunks |
| `PROVIDER_ATTEMPT_TIMEOUT_SECONDS` | `10` | Maximum wait for the first chunk of each attempt |
| `MOCK_STREAM_CHUNK_SIZE` | `12` | Character count per mock-provider content chunk |

Development-only mock controls can demonstrate stream failures. They are available only when
`MOCK_CONTROL_ENABLED=true`, `ENVIRONMENT=dev`, and the admin token is configured:
`stream_fail_before_first_chunk`, `stream_fail_after_chunks` (set to `0` to disable),
`stream_first_chunk_delay_ms`, and `stream_chunk_delay_ms`. They do not enable failover after
the first chunk.
