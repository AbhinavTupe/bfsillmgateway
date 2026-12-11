# Contributing

- Use one branch per task and open a pull request; submit only after CI is green.
- Run `ruff check .` and `pytest -q` before opening the pull request.
- Never commit `.env` files, API keys, or other secrets.
- Start the local stack with `docker compose up --build -d` and stop it with
  `docker compose down`. Run unit tests with `pytest -q`; tests needing Postgres require a
  migrated local database, as described in the README.

## Good first tasks

1. Polish the Grafana dashboard.
2. Review the README architecture diagram.
3. Add curl and Postman examples documentation.
4. Add more PII corpus cases.
