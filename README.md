BFSI LLM Gateway is an async FastAPI skeleton for a privacy-conscious LLM gateway.
It includes team-scoped API keys, health checks, request IDs, structured logs, and local
Postgres/Redis services.

## Run with Docker Compose (PowerShell)

Set `ADMIN_TOKEN` in your local environment before starting the stack. Compose waits for
Postgres, runs `alembic upgrade head` as a one-shot service, then starts the app.

```powershell
docker compose up --build -d
Invoke-RestMethod http://localhost:8000/health/live
Invoke-RestMethod http://localhost:8000/health/ready
docker compose down
```

Postgres is published on port 5433 and Redis on port 6380. The ready endpoint checks both
dependencies; the live endpoint only reports that the app process is responding.

## Create a team key and call chat completions (PowerShell)

The key response is assigned to a variable so its plaintext is not printed to the console.
The database stores only the key hash and lookup prefix.

```powershell
$base = "http://localhost:8000"
$teamBodyFile = Join-Path $env:TEMP ("gateway-team-" + [guid]::NewGuid().ToString("N") + ".json")
$chatBodyFile = Join-Path $env:TEMP ("gateway-chat-" + [guid]::NewGuid().ToString("N") + ".json")
$teamBody = @{ name = "demo-team"; rpm = 60; burst = 120 } | ConvertTo-Json -Compress
[System.IO.File]::WriteAllText(
  $teamBodyFile,
  $teamBody,
  (New-Object System.Text.UTF8Encoding -ArgumentList $false)
)

try {
  $team = curl.exe -sS -X POST "$base/admin/teams" `
    -H "Authorization: Bearer $env:ADMIN_TOKEN" `
    -H "Content-Type: application/json" `
    --data-binary "@$teamBodyFile" | ConvertFrom-Json

  $issued = curl.exe -sS -X POST "$base/admin/teams/$($team.id)/keys" `
    -H "Authorization: Bearer $env:ADMIN_TOKEN" | ConvertFrom-Json

  $chatBody = @{
    model = "default"
    messages = @(@{ role = "user"; content = "Say hello from the mock provider." })
  } | ConvertTo-Json -Depth 5 -Compress
  [System.IO.File]::WriteAllText(
    $chatBodyFile,
    $chatBody,
    (New-Object System.Text.UTF8Encoding -ArgumentList $false)
  )

  curl.exe -sS -X POST "$base/v1/chat/completions" `
    -H "Authorization: Bearer $($issued.key)" `
    -H "Content-Type: application/json" `
    --data-binary "@$chatBodyFile"
}
finally {
  Remove-Item -LiteralPath $teamBodyFile, $chatBodyFile -ErrorAction SilentlyContinue
}
```

The chat response is an OpenAI-shaped completion from `mock-cloud`. JSON is sent through a
temporary file because inline JSON quoting is fragile in Windows PowerShell. Keep the issued
key and admin token out of logs and source control.

The official OpenAI Python SDK can target the gateway by setting `base_url`:

```python
from openai import OpenAI

client = OpenAI(
    api_key="YOUR_GATEWAY_KEY",
    base_url="http://localhost:8000/v1",
)
response = client.chat.completions.create(
    model="default",
    messages=[{"role": "user", "content": "Say hello."}],
)
print(response.choices[0].message.content)
```

Install the SDK separately if using this example; it is not a gateway dependency.

## Compliance behaviour

The gateway redacts detected PII before sending messages to a provider. Any detected PII makes
the request `SENSITIVE`, so this example is routed to the local mock. The mock response shows
the placeholder rather than the PAN. Set `GATEWAY_API_KEY` to a team key without printing it.

```powershell
$bodyFile = Join-Path $env:TEMP ("gateway-pii-" + [guid]::NewGuid().ToString("N") + ".json")
$body = @{
  model = "default"
  messages = @(@{ role = "user"; content = "Please verify PAN abcph1234d." })
} | ConvertTo-Json -Depth 5 -Compress
[System.IO.File]::WriteAllText(
  $bodyFile,
  $body,
  (New-Object System.Text.UTF8Encoding -ArgumentList $false)
)
try {
  curl.exe -sS -X POST "http://localhost:8000/v1/chat/completions" `
    -H "Authorization: Bearer $env:GATEWAY_API_KEY" `
    -H "Content-Type: application/json" `
    --data-binary "@$bodyFile"
}
finally {
  Remove-Item -LiteralPath $bodyFile -ErrorAction SilentlyContinue
}
```

The response includes `X-Gateway-Sensitivity: SENSITIVE` and `X-Gateway-Redactions: 1`.
Prompt and response text are not written to gateway logs.

## Audit log

Every authenticated chat request gets a metadata-only audit event, including compliance,
routing, and provider failures. The event includes its UTC timestamp, request and team IDs,
API-key prefix, model alias, provider, sensitivity, redaction counts by type, HTTP status and
error code, latency, token counts, and streaming flag. Admins can list events with
`GET /admin/audit` or download a tenant-filtered CSV from
`GET /admin/audit/export.csv`; both endpoints accept `team_id`, `from`, `to`, `sensitivity`,
`limit`, and `offset`. JSON defaults to 100 rows; CSV exports all matching rows unless an
optional `limit` (maximum 1000) and `offset` are supplied.

```powershell
$auditFile = Join-Path $env:TEMP "gateway-audit.csv"
curl.exe -sS -G "http://localhost:8000/admin/audit/export.csv" `
  -H "Authorization: Bearer $env:ADMIN_TOKEN" `
  --data-urlencode "team_id=$($team.id)" `
  --output $auditFile
```

Audit storage and CSV never include prompt or response text, redacted content, raw PII,
matched values, API keys, or provider secrets. CSV string cells are escaped against formula
injection. Audit writes are batched asynchronously; events queued but not yet committed may be
lost if the process crashes. If the bounded queue fills or a database flush fails, new chat
requests fail closed with `503 audit_unavailable` before contacting a provider.

## Test and lint (PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
ruff check .
pytest
docker compose up --build -d postgres
alembic upgrade head
pytest -m integration
docker compose down
```

Integration tests require a migrated Postgres database at `DATABASE_URL`; unit tests run
without Docker. Settings can be overridden with environment variables; `.env.example`
shows the local defaults. `ENVIRONMENT=dev` enables the development-only mock-control route.

## PII detector corpus results

The deterministic synthetic corpus has 25 positive and 25 negative examples per type. Results
below are measured only on these examples by `pytest tests/unit/test_pii.py -q -s`; the test
asserts that every listed positive is detected.

| Type | n+ | n- | Precision | Recall |
|---|---:|---:|---:|---:|
| PAN | 25 | 25 | 100% | 100% |
| Aadhaar | 25 | 25 | 100% | 100% |
| Card | 25 | 25 | 100% | 100% |
| Account | 25 | 25 | 100% | 100% |
| IFSC | 25 | 25 | 100% | 100% |
| Phone | 25 | 25 | 100% | 100% |
| Email | 25 | 25 | 100% | 100% |

These are corpus measurements, not a production accuracy guarantee. See [docs/pii.md](docs/pii.md)
for detection rules and limitations.
