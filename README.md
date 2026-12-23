# Radiology Report API

[![CI](https://github.com/mokhaled94/radiology-report-api/actions/workflows/ci.yml/badge.svg)](https://github.com/mokhaled94/radiology-report-api/actions/workflows/ci.yml)

An API that turns free-text radiology reports into structured findings with an LLM. It includes what a model call needs in production: authentication, rate limits, caching, history and monitoring.

```mermaid
flowchart LR
    C[Client] -->|X-API-Key| A[Authenticate]
    A --> R[Rate limit]
    R --> K{Cached?}
    K -->|yes| O[Response]
    K -->|no| L[LLM, schema-checked output]
    L --> O
    A -.-> P[(PostgreSQL)]
    O -.-> P
    R & K -.-> D[(Redis)]
    M[Prometheus + Grafana] -.->|/metrics| O
```

## Run it

```bash
cp .env.example .env    # add an LLM key and choose the two passwords
docker compose up --build -d
docker compose exec api report-api-key create me
```

The last command prints your API key once. Then:

```bash
curl http://localhost:8000/predict \
  -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
  -d '{"report": "CT chest. 6 mm solid nodule in the right upper lobe. No pleural effusion."}'
```

The response has this shape:

```json
{
  "id": 1,
  "result": {
    "modality": "CT",
    "body_region": "chest",
    "findings": [
      {"description": "solid nodule", "location": "right upper lobe", "status": "present", "measurement": "6 mm"},
      {"description": "pleural effusion", "location": null, "status": "absent", "measurement": null}
    ],
    "summary": "Small solid nodule in the right upper lobe without pleural effusion.",
    "follow_up": null
  },
  "model": "anthropic:claude-haiku-5-5",
  "cached": false,
  "latency_ms": 1840.2
}
```

The values above are illustrative.

| Address | What it is |
|---|---|
| http://localhost:8000/docs | Interactive API docs |
| http://localhost:3000 | Grafana dashboard: traffic, latency, errors, cache hits (user `admin`) |
| http://localhost:9090 | Prometheus |

| Endpoint | Purpose |
|---|---|
| `POST /predict` | Structure one report |
| `GET /history` | Your own past results, newest first |
| `GET /health` | PostgreSQL and Redis status |
| `GET /metrics` | Prometheus metrics |

## Design notes

- **Report text is never stored or logged.** The database keeps a hash and the structured result. That result can still be sensitive, so send only de-identified reports.
- **Keys are stored as hashes.** SHA-256 is enough because each key is 256 random bits. Passwords would need a slow hash.
- **The rate limiter is one Lua script**, so two simultaneous requests cannot both take the last slot.
- **Redis failures are handled by cost.** A broken cache only slows a request down. A broken limiter blocks it, because every call costs money.
- **The cache key includes the model and prompt version**, so changing either cannot return old results.
- **Metrics use route templates.** Raw paths would let anyone create unlimited time series.

## Tests

```bash
pip install -e ".[dev]"
pytest
```

They run on SQLite and an in-memory Redis by default. Set `TEST_DATABASE_URL` and `TEST_REDIS_URL` to use real services, as CI does. **The tests wipe both**, so never point them at data you need.

## Before real production use

- Replace the startup `create_all` with Alembic migrations.
- Put it behind TLS and block `/metrics` from the public.
- Measure extraction quality on labelled reports. This project covers the service around the model, not clinical validation.

MIT licensed. Not a medical device.
