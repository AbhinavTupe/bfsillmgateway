# Copilot Instructions

This project is a BFSI LLM Gateway with an OpenAI-compatible API.
It redacts PII, routes by sensitivity, fails over safely, rate-limits teams, and audits requests.
It is an MVP demonstrating regulated-gateway fundamentals, not a production-certified compliance product.

## Run, test, lint
- Run (PowerShell): `docker compose up --build -d`; check with `Invoke-RestMethod http://localhost:8000/health/ready`.
- Test (PowerShell): `.\.venv\Scripts\Activate.ps1; pytest`.
- Lint (PowerShell): `.\.venv\Scripts\Activate.ps1; ruff check .`.
- Install (PowerShell): `python -m venv .venv; .\.venv\Scripts\Activate.ps1; python -m pip install -e ".[dev]"`.

## Request pipeline
1. Request ID and API-key authentication.
2. Per-team rate limit and budget check.
3. Injection check on raw input (never log the raw input).
4. PII detection and redaction.
5. Classify as STANDARD or SENSITIVE.
6. Select healthy, eligible providers for the sensitivity class.
7. Execute with retries, backoff, circuit breaker, and eligible-only failover.
8. Return JSON or SSE.
9. Write metadata-only audit and metrics.

## Non-negotiable rules
- Never log or store prompt/response text, redacted or not.
- Redact before any outbound provider call or log; logs contain metadata only.
- SENSITIVE requests never reach non-local/non-approved providers, including during failover.
- Injection-checker error forces SENSITIVE and is audited; PII-checker error returns 503. Never forward unchecked requests.
- Streaming failover is allowed only before the first chunk reaches the client.
- Provider secrets come only from environment variables or Docker secrets; never log or store them in the database.

## Conventions
- Use Python 3.11+.
- Use async/await end to end.
- Keep dependencies flowing routes -> services -> repositories.
- Keep Ruff clean and add tests with every feature.
- Tests must not make paid API calls; use mocks or fakes.
- Prefer simple, readable code; comment on the why when it is not obvious.

## Workflow
- Work on feature branches.
- Never run git commit or push; the project lead handles them.
- If the spec is unclear, stop and ask instead of guessing.
- Full detail: docs/spec.md, docs/decisions.md, docs/interfaces.md
