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

## Test and lint (PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
ruff check .
pytest
```

Settings can be overridden with environment variables; `.env.example` shows the local defaults.