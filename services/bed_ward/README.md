# Bed Ward Service

Wards, beds (1 patient per bed), admission, discharge, occupancy metrics.

## Run Locally
```bash
uvicorn services.bed_ward.app.main:app --host 0.0.0.0 --port 8009
```

## Endpoints
- `/health` (liveness)
- `/ready` (readiness)
- `/metrics` (Prometheus)
- `/openapi.json` (OpenAPI 3.1 schema)
