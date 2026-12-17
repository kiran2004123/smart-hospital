# Lab Service

Lab orders, reference-range flagging, CriticalLabValueDetected alerts.

## Run Locally
```bash
uvicorn services.lab.app.main:app --host 0.0.0.0 --port 8006
```

## Endpoints
- `/health` (liveness)
- `/ready` (readiness)
- `/metrics` (Prometheus)
- `/openapi.json` (OpenAPI 3.1 schema)
