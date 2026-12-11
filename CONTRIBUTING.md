# Contributing

- Use one branch per task and open a pull request; submit only after CI is green.
- Run `ruff check .` and `pytest -q` before opening the pull request.
- Never commit `.env` files, API keys, or other secrets.
- Start the local stack with `docker compose up --build -d` and stop it with
  `docker compose down`. Run unit tests with `pytest -q`; tests needing Postgres require a
  migrated local database, as described in the README.

## Dependencies

`pyproject.toml` holds allowed version ranges; `constraints.txt` pins the exact tested runtime
and development versions. Regenerate from the repository root by freezing fresh Python 3.11
venvs on Windows and Linux, then combining platform-only pins:

```powershell
# Windows PowerShell
$temp = Join-Path $env:TEMP ("gateway-deps-" + [guid]::NewGuid().ToString("N"))
py -3.11 -m venv $temp
& "$temp\Scripts\python.exe" -m pip install -e ".[dev]"
& "$temp\Scripts\python.exe" -m pip freeze

# Linux environment (includes the uvloop runtime extra)
docker run --rm --mount "type=bind,source=$($PWD.Path),target=/workspace" `
  -w /workspace python:3.11.15-slim sh -c `
  "python -m venv /tmp/deps-env && /tmp/deps-env/bin/python -m pip install -e '.[dev]' && /tmp/deps-env/bin/python -m pip freeze"
```

Remove editable project entries, merge the platform-specific pins, sort, and replace
`constraints.txt`.
Dependabot opens weekly dependency upgrade PRs; CI must be green before merging.

## Good first tasks

1. Polish the Grafana dashboard.
2. Review the README architecture diagram.
3. Add curl and Postman examples documentation.
4. Add more PII corpus cases.
