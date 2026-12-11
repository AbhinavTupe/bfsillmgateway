# Local load-test measurements

These are reproducible local measurements, not production capacity estimates or comparisons
with LiteLLM or any other gateway. They were collected on December 11, 2026, with the Compose
stack running on one Windows 11 laptop. Each scenario ran three times; table values are the
median of the three run-level measurements.

## Method

- k6 ran in the pinned `grafana/k6:0.55.0` Docker image and reached the app at
  `host.docker.internal:8000`. No local k6 installation was used.
- Only `mock-local` and `mock-cloud` were selectable during the test, so no request could incur
  a real-provider charge. The runner temporarily set provider order to local-first for baseline
  and cloud-first for the other scenarios, then restored the previous process environment.
- Mock controls supplied fixed latency through `/mock/control`: baseline used 100 ms local
  latency; mixed used 100 ms for both mocks; streaming used 100 ms plus a 75 ms first-chunk
  delay and 25 ms between chunks; rate-limit and failure used zero configured latency.
- Baseline, mixed, and streaming ran for 20 seconds per repetition. Rate-limit pressure ran for
  15 seconds alongside a separate team at 1 request/second. Failure used 12-second cloud-down,
  local-down, and recovery phases, with a 12-second breaker-cooldown wait before recovery.
- The dedicated test team had 100,000 RPM / burst limits outside the rate-limit scenario.
  The rate-limit team used 6 RPM / burst 2; the independent team used 600 RPM / burst 1,000.
- Postgres audit storage and Redis rate limiting remained enabled. The app ran one Uvicorn
  worker, matching the Compose command. No source configuration was changed to tune the
  measured numbers.
- `http_req_failed` includes expected rejection statuses. In particular, mixed includes the
  expected injection `400`s, rate-limit includes expected `429`s, and the local-down failure
  phase deliberately expects `503 no_eligible_provider`. The failure timing row below is the
  cloud-down phase; staged failure assertions are reported separately.

Machine: Windows 11 Home Single Language; Intel Core Ultra 7 155U; 14 logical processors;
15.5 GiB RAM; Docker Engine 29.4.2 (Docker Desktop); one Uvicorn worker.

## Results

| Scenario | RPS | p50 ms | p95 ms | p99 ms | HTTP error % | Mock latency ms | p50 minus mock ms | Safety outcome |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| Baseline | 46.54 | 127.5 | 138.0 | 182.3 | 0.00% | 100 | 27.5 | All responses used `mock-local`. |
| Mixed | 38.35 | 112.4 | 124.2 | 136.9 | 9.33% | 100 | 12.4 | Injection requests were blocked; PAN requests used `mock-local`. |
| Streaming | 12.45 | 319.5 | 328.3 | 352.6 | 0.00% | 100 | 219.5 | `[DONE]` was present in 100% of responses. |
| Rate-limit | 11.86 | 8.7 | 12.8 | 14.1 | 90.40% | 0 | 8.7 | 99.39% of pressured-team requests were `429`; all had `Retry-After`. The independent team's success rate was 100%. |
| Failure (cloud down) | 131.33 | 14.0 | 19.6 | 26.9 | 0.00% | 0 | 14.0 | STANDARD traffic failed over to `mock-local`; sensitive routing remained local-only. |

Overhead is reported exactly as requested: gateway p50 minus configured mock latency. Streaming's
value includes the configured first-chunk and inter-chunk delays, and the rate-limit value is
dominated by fast, expected rejections; these are not isolated gateway CPU costs.

For the mixed scenario, median clean-request p95 was **127.14 ms** and median PAN-request p95
was **127.11 ms** (PAN minus clean: **-0.03 ms**). The runs do not show a measurable positive
redaction cost at this latency and sample size; that small negative difference is within normal
run-to-run noise, not evidence that redaction is faster. The observed traffic mix per run was
69.4–70.8% clean, 18.9–21.3% PAN, and 7.9–10.3% injection.

### Failure and tenant-isolation checks

- During cloud-down, STANDARD requests used `mock-local`; `/metrics` recorded a median of **4
  failovers** and **3 breaker transitions** per repetition.
- With both mocks down, SENSITIVE requests returned `503 no_eligible_provider` in all measured
  cases. `gateway_requests_total{sensitivity="sensitive",provider="mock-cloud"}` was absent or
  zero; its observed total and increase were **0** for every repetition. k6 also checked the
  selected provider response header.
- After the cooldown, STANDARD recovery succeeded for more than 99% of requests. Each recovery
  repetition had one request that did not satisfy the expected recovered-provider check
  (about 99.94% success); breaker metrics recorded **2 transitions** per recovery phase. The
  load test does not identify the cause of that isolated response, so treat zero-error recovery
  as not established by this run.
- The app log scan found **0** ERROR/traceback lines and **0** audit queue-full warnings.

## Reproduce

Start the local Compose stack, provide `ADMIN_TOKEN` through the process environment or the
project `.env`, then run:

```powershell
docker compose up --build -d
.\loadtest\run.ps1
```

The helper creates dedicated teams and short-lived keys through the admin API, raises the
ordinary team limits, applies the rate-limit test limits only during that scenario, and revokes
the issued keys on exit. The team records remain in the database. It never writes tokens,
prompts, or request bodies to result files. k6 summary JSON and the aggregate machine/results
report are written to `loadtest/results/`, which is git-ignored.

## Limitations

These are short synthetic runs on one laptop with Docker Desktop, one application worker,
Postgres-backed audit writes, and Redis enabled. They do not predict multi-host scaling,
production traffic shape, real-provider latency, model quality, or another machine's
performance. Mock-provider latency is deterministic but does not model network or inference
cost. The mixed p95 comparison is too close to distinguish the cost of PII redaction. No
comparative claims are made against other gateways.
