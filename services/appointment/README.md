# Appointment Service

Slot search, concurrency-safe booking (409 on race), reschedule/cancel, check-in, waiting list.

## Run Locally
```bash
uvicorn services.appointment.app.main:app --host 0.0.0.0 --port 8004
```

## Endpoints
- `/health` (liveness)
- `/ready` (readiness)
- `/metrics` (Prometheus)
- `/openapi.json` (OpenAPI 3.1 schema)
