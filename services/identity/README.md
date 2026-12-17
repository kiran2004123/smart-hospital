# Identity Service

Authentication, JWT tokens, RBAC roles, sign-in audit.

## Run Locally
```bash
uvicorn services.identity.app.main:app --host 0.0.0.0 --port 8001
```

## Endpoints
- `/health` (liveness)
- `/ready` (readiness)
- `/metrics` (Prometheus)
- `/openapi.json` (OpenAPI 3.1 schema)
