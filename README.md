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

## Create, use, and revoke a team key (PowerShell)

The key response is assigned to a variable so its plaintext is not printed to the console.
The database stores only the key hash and lookup prefix.

```powershell
$base = "http://localhost:8000"
$teamBodyFile = Join-Path $env:TEMP ("gateway-team-" + [guid]::NewGuid().ToString("N") + ".json")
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

  curl.exe -sS "$base/v1/whoami" `
    -H "Authorization: Bearer $($issued.key)"

  curl.exe -sS -o NUL -X DELETE "$base/admin/keys/$($issued.id)" `
    -H "Authorization: Bearer $env:ADMIN_TOKEN"

  $denied = curl.exe -sS "$base/v1/whoami" `
    -H "Authorization: Bearer $($issued.key)"
  $denied
}
finally {
  Remove-Item -LiteralPath $teamBodyFile -ErrorAction SilentlyContinue
}
```

The final request returns 401 with an OpenAI-style `invalid_api_key` error. Do not write
the issued key or admin token to logs, shell output, or source control.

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
