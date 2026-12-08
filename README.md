BFSI LLM Gateway is an async FastAPI skeleton for a privacy-conscious LLM gateway.
Day 1 includes health checks, request IDs, structured logs, and local Postgres/Redis services.

## Run with Docker Compose (PowerShell)

```powershell
docker compose up --build -d
Invoke-RestMethod http://localhost:8000/health/live
Invoke-RestMethod http://localhost:8000/health/ready
docker compose down
```

Postgres is published on port 5433 and Redis on port 6380. The ready endpoint checks both
dependencies; the live endpoint only reports that the app process is responding.
Compose runs database migrations as a one-shot service before starting the app. To apply
migrations manually, run `alembic upgrade head` from the project root after setting
`DATABASE_URL`.

## Test and lint (PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
ruff check .
pytest
```

Settings can be overridden with environment variables; `.env.example` shows the local defaults.
Set `TEAM_API_KEY_HASH` to the SHA-256 digest of a team key and `ADMIN_TOKEN` in the
environment to enable authenticated routes. The development-only `/mock/control` route
is hidden unless `ENVIRONMENT=dev`.
