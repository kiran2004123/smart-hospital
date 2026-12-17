# Patient Service

Patient registration, duplicate check, consent, contact updates.

## Run Locally
```bash
uvicorn services.patient.app.main:app --host 0.0.0.0 --port 8002
```

## Endpoints
- `/health` (liveness)
- `/ready` (readiness)
- `/metrics` (Prometheus)
- `/openapi.json` (OpenAPI 3.1 schema)
