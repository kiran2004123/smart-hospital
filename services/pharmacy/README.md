# Pharmacy Service

Verification queue, dispense, stock decrement, reorder alerts.

## Run Locally
```bash
uvicorn services.pharmacy.app.main:app --host 0.0.0.0 --port 8007
```

## Endpoints
- `/health` (liveness)
- `/ready` (readiness)
- `/metrics` (Prometheus)
- `/openapi.json` (OpenAPI 3.1 schema)
