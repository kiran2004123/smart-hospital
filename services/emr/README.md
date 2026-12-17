# Emr Service

Encounters, vitals, clinical notes with history, allergies, lab orders, prescriptions.

## Run Locally
```bash
uvicorn services.emr.app.main:app --host 0.0.0.0 --port 8005
```

## Endpoints
- `/health` (liveness)
- `/ready` (readiness)
- `/metrics` (Prometheus)
- `/openapi.json` (OpenAPI 3.1 schema)
