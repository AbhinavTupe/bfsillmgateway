# Observability

Compose provisions Prometheus at [http://localhost:9090](http://localhost:9090) and Grafana at
[http://localhost:3000](http://localhost:3000). Sign in to Grafana as `admin` using
`GRAFANA_ADMIN_PASSWORD`; the Gateway dashboard is provisioned automatically.

Metrics:

- `gateway_requests_total`, `gateway_request_duration_seconds`,
  `gateway_stream_ttfb_seconds`
- `gateway_provider_attempts_total`, `gateway_failovers_total`
- `gateway_breaker_state`, `gateway_breaker_transitions_total`
- `gateway_redactions_total`, `gateway_injection_total`
- `gateway_rate_limited_total`, `gateway_budget_exceeded_total`,
  `gateway_rate_limit_fallback_total`
- `gateway_tokens_total`, `gateway_cost_usd_total`
- `gateway_audit_queue_depth`, `gateway_audit_write_failures_total`

Example PromQL:

```promql
sum by (outcome) (rate(gateway_requests_total[5m]))
histogram_quantile(0.95, sum by (le) (rate(gateway_request_duration_seconds_bucket[5m])))
sum by (provider) (rate(gateway_tokens_total[5m]))
```

Metrics labels are limited to fixed, low-cardinality categories and never contain prompts,
responses, credentials, PII values, tenant/key identifiers, or request IDs. `/metrics` is
unauthenticated for scraping; restrict it with network policy or ingress controls in production.
Set `METRICS_ENABLED=false` to disable the endpoint. The Compose Grafana password default is
for development only; set a strong `GRAFANA_ADMIN_PASSWORD` for local deployments.
