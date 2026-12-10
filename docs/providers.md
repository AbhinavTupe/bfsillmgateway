# Real provider adapters

The gateway can use Ollama, OpenAI, and Anthropic alongside the existing mock providers.
Adapters share the gateway's existing retries, circuit breakers, request timeout, redaction,
eligibility checks, streaming response handling, and metadata-only audit behavior. Provider base
URLs and credentials come only from environment-backed settings; request data cannot select or
override them.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `OLLAMA_ENABLED` | `false` | Registers the local OpenAI-compatible Ollama endpoint |
| `OLLAMA_BASE_URL` | `http://host.docker.internal:11434/v1` | Ollama OpenAI-compatible API base URL |
| `OLLAMA_MODEL_DEFAULT` / `OLLAMA_MODEL_FAST` | `llama3.2:1b` | Actual model selected for each gateway alias |
| `OPENAI_API_KEY` | blank | Registers OpenAI only when a key is present |
| `OPENAI_BASE_URL` | `https://api.openai.com/v1` | OpenAI-compatible API base URL |
| `OPENAI_MODEL_DEFAULT` / `OPENAI_MODEL_FAST` | `gpt-4o-mini` | Actual model selected for each gateway alias |
| `OPENAI_APPROVED_FOR_SENSITIVE` | `false` | Explicit policy approval for sensitive requests |
| `ANTHROPIC_API_KEY` | blank | Registers Anthropic only when a key is present |
| `ANTHROPIC_BASE_URL` | `https://api.anthropic.com/v1` | Anthropic Messages API base URL |
| `ANTHROPIC_MODEL_DEFAULT` / `ANTHROPIC_MODEL_FAST` | `claude-3-5-haiku-latest` | Actual model selected for each gateway alias |
| `ANTHROPIC_APPROVED_FOR_SENSITIVE` | `false` | Explicit policy approval for sensitive requests |
| `ANTHROPIC_DEFAULT_MAX_TOKENS` | `256` | Required Anthropic `max_tokens` fallback when the request omits it |
| `PROVIDER_PREFERENCE` | `ollama,openai,anthropic,mock-cloud,mock-local` | Comma-separated standard and sensitive provider ordering |
| `PROVIDER_ATTEMPT_TIMEOUT_SECONDS` | `10` | Existing per-attempt timeout applied around provider requests |

OpenAI and Anthropic have no separate enabled switch: a non-empty key registers the adapter.
Missing keys simply leave the adapter unregistered. All real providers are therefore absent by
default; the mock chain remains available. Compose passes blank key values when unset. Keep API
keys in process environment or a secret manager, not in Compose defaults, `.env.example`, source
control, or request data.

The app's Compose service maps `host.docker.internal` to the host gateway. Ollama must be running
on the host and the configured model must already be pulled.

## Eligibility and routing

Ollama is local and approved for SENSITIVE requests. OpenAI and Anthropic are cloud providers and
are not eligible for SENSITIVE requests by default, even when a key is configured. Enable their
individual `*_APPROVED_FOR_SENSITIVE=true` setting only after the data-handling policy explicitly
approves that provider. Requests still use the existing redaction and routing safeguards.

`PROVIDER_PREFERENCE` determines provider order; absent entries are considered after configured
ones in registry order. When no real provider is configured, the existing `mock-cloud`,
`mock-local` behavior remains the default. Cloud health checks only verify that credentials are
configured and the provider breaker is not open; they never make billable health requests.
Ollama health checks use `GET /api/tags` with a short timeout.

## Errors and privacy

| Upstream condition | Retryable |
|---|---|
| Timeout, connect/read failure | Yes |
| HTTP 429 or 5xx | Yes |
| Other HTTP 4xx, including 400/401/403 | No |

Adapters map errors to generic `ProviderError` messages and do not retain upstream bodies,
headers, or exception text in those messages. Client errors and logs never include credentials or
prompt text. HTTP client/core debug logging is disabled below WARNING. The shared `httpx`
asynchronous client is created during app lifespan and closed at shutdown; the existing per-attempt
timeout remains the request bound.

OpenAI-compatible streaming requests include `stream_options: {"include_usage": true}`. Anthropic
streaming handles `message_start`, `content_block_delta`, `message_delta`, and `message_stop`.
Both map content, finish reason, and available token usage to the existing `ProviderStreamChunk`
contract; gateway-side failover and audit rules are unchanged.

## Pricing and budgets

The budget estimator uses static rates for the default and fast model aliases: OpenAI
`gpt-4o-mini` is estimated at `$0.00015` input and `$0.0006` output per 1K tokens; Anthropic
Haiku is estimated at `$0.0008` input and `$0.004` output per 1K tokens. Ollama is zero-cost.
Rates are estimates and should be updated alongside configured model changes. Unknown provider /
alias pairs use a deliberately conservative fallback of `$0.01` input and `$0.03` output per 1K
tokens.

## Local setup (PowerShell)

Install Ollama only if it is not already present, then pull the configured default model:

```powershell
winget install Ollama.Ollama
ollama pull llama3.2:1b
$env:OLLAMA_ENABLED = "true"
$env:OLLAMA_MODEL_DEFAULT = "llama3.2:1b"
docker compose up --build -d
```

The setup above uses no provider key. For OpenAI or Anthropic, set the key in the current
PowerShell process without echoing it, then start Compose:

```powershell
$env:OPENAI_API_KEY = Read-Host "OpenAI API key"
# or: $env:ANTHROPIC_API_KEY = Read-Host "Anthropic API key"
docker compose up --build -d
```

Real-provider smoke tests are intentionally opt-in and excluded from normal pytest runs. Set the
provider's `LIVE_*_PROVIDER=true` flag (and `OLLAMA_ENABLED=true` or the cloud API key) before
running `pytest -m live_provider -q`. Cloud smoke tests make real, potentially billable calls with
a maximum of 16 completion tokens. The direct host-side Ollama test converts the Compose
`host.docker.internal` default to `localhost`; set `LIVE_OLLAMA_BASE_URL` to override it. CI must
not enable these flags.
