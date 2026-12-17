# Notification Service

Idempotent mock SMS/email reminders and critical alert notifications.

## Run Locally
```bash
uvicorn services.notification.app.main:app --host 0.0.0.0 --port 8010
```

## Endpoints
- `/health` (liveness)
- `/ready` (readiness)
- `/metrics` (Prometheus)
- `/openapi.json` (OpenAPI 3.1 schema)
