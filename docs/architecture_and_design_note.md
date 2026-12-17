# Architecture, Security & Design Note (Section 6, 12.1 & Phase 18)

## 1. Service Boundaries & Data Ownership
- **10 Independent Microservices + API Gateway:** `identity`, `patient`, `doctor_staff`, `appointment`, `emr`, `lab`, `pharmacy`, `billing`, `bed_ward`, `notification`.
- **Database per Service:** Zero cross-service SQL joins (`docker-compose.yml` provisions 10 isolated PostgreSQL 16 databases via `infra/postgres-init.sql`; `infra/alembic/` provides schema migration tracking).
- **Events for Facts, APIs for Questions:** State changes write atomically to `outbox_events` and publish past-tense events (`AppointmentBooked`, `CriticalLabValueDetected`, `PatientDischarged`, `InvoiceGenerated`). Consumers enforce idempotency via `processed_events`.

## 2. Security, Privacy & Regulatory Alignment (DPDPA / HIPAA Awareness)
- **Zero-Trust Ingress:** Only `api-gateway` is externally exposed; all 10 business microservices and `orchestrator-agent` use internal ingress and re-validate JWT roles & patient scope (`defence in depth`).
- **Telemetry & Audit Privacy:** Operational telemetry pseudonymises patient identifiers via HMAC (`patient_ref = p_<hex>`) and omits names, phones, and clinical free text. Every restricted PHI read/write/403 denial emits an `AuditRecord`.

## 3. Trade-Offs & Azure Environment Notes
- **Messaging:** `common/events.py` implements the transactional Outbox, a background relay, idempotent consumers and a DLQ on three interchangeable transports:
  - **Azure Service Bus** (`SERVICEBUS_CONNECTION_STRING` or `SERVICEBUS_NAMESPACE` with managed identity): topic `hospital-events`, one subscription per service; Service Bus counts deliveries and the consumer dead-letters after 3.
  - **Redis Streams** (local `docker compose`): one consumer group per service, so events published while a consumer is down wait and are read when it returns; unacknowledged entries are reclaimed and retried with backoff; after 3 deliveries they go to `sh:dlq:<event>` and `failed_work`.
  - **In-memory** (tests): same retry and dead-letter rules.
  - Service Bus was not provisioned on the shared training subscription (`Microsoft.ServiceBus` not registered), so Azure runs the in-process transport; setting the `SERVICEBUS_*` variables switches it on with no code change.
  - A row is marked `sent` only after the broker accepted it; while the broker is down it stays `pending` and the relay retries every 2 s, in order.
- **Resilience:** every service-to-service call (`common/service_client.py`, gateway proxy) has a timeout, a per-service circuit breaker (opens after 5 failures, half-opens after 30 s), and retries with exponential backoff only for idempotent calls (GET), so writes are never sent twice.
- **Human approval:** the LangGraph `execute` node runs only after an authorised role approves; it performs the action with the approver's own token, so the target service checks the role again (doctor saves the summary to the EMR; lab explanation and prescription-hold messages go through notification-service). Rejected actions are recorded and not executed.
- **Alerting:** Prometheus rules → Alertmanager → `notification-service /v1/alerts/webhook` (bearer token from a compose secret), stored as on-call pages (`GET /v1/alerts`, roles `sre`/`administrator`) and counted in `sh_alerts_received_total`.
- **RAG Knowledge Base:** `agents/rag/kb.py` queries Azure AI Search (`SEARCH_ENDPOINT`/`SEARCH_KEY`) when available and falls back to the local BM25/keyword KB over `data/seed_synthetic.py` when the subscription's free search SKU quota is exhausted.
- **What Monitoring Revealed:** Our 155-test evaluation caught intent-routing overlaps (`"general medicine slot"` matching `"medicine"` before `"slot"`), fixed cleanly by ordering intent precedence in `agents/orchestrator/app/main.py`.
