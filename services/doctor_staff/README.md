# Doctor Staff Service

Departments, doctors, schedules, availability slots.

## Run Locally
```bash
uvicorn services.doctor_staff.app.main:app --host 0.0.0.0 --port 8003
```

## Endpoints
- `/health` (liveness)
- `/ready` (readiness)
- `/metrics` (Prometheus)
- `/openapi.json` (OpenAPI 3.1 schema)
