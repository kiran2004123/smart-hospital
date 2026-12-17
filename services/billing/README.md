# Billing Service

Event-driven charges, itemised invoices, mock claim pre-check.

## Run Locally
```bash
uvicorn services.billing.app.main:app --host 0.0.0.0 --port 8008
```

## Endpoints
- `/health` (liveness)
- `/ready` (readiness)
- `/metrics` (Prometheus)
- `/openapi.json` (OpenAPI 3.1 schema)
