# Architecture, Security & Design Note (Section 6, 12.1 & Phase 18)

## 1. Service Boundaries & Data Ownership
- **10 Independent Microservices + API Gateway:** `identity`, `patient`, `doctor_staff`, `appointment`, `emr`, `lab`, `pharmacy`, `billing`, `bed_ward`, `notification`.
- **Database per Service:** Zero cross-service SQL joins (`docker-compose.yml` provisions 10 isolated PostgreSQL 16 databases via `infra/postgres-init.sql`; `infra/alembic/` provides schema migration tracking).
- **Events for Facts, APIs for Questions:** State changes write atomically to `outbox_events` and publish past-tense events (`AppointmentBooked`, `CriticalLabValueDetected`, `PatientDischarged`, `InvoiceGenerated`). Consumers enforce idempotency via `processed_events`.

## 2. Security, Privacy & Regulatory Alignment (DPDPA / HIPAA Awareness)
- **Zero-Trust Ingress:** Only `api-gateway` is externally exposed; all 10 business microservices and `orchestrator-agent` use internal ingress and re-validate JWT roles & patient scope (`defence in depth`).
- **Telemetry & Audit Privacy:** Operational telemetry pseudonymises patient identifiers via HMAC (`patient_ref = p_<hex>`) and omits names, phones, and clinical free text. Every restricted PHI read/write/403 denial emits an `AuditRecord`.

## 3. Trade-Offs & Azure Environment Notes
- **Messaging:** `common/events.py` implements Outbox + idempotent consumers + DLQ over Redis Pub/Sub locally because `Microsoft.ServiceBus` was not registered on the shared training subscription; the event envelope (`traceparent`, `correlation_id`, `event_id`) maps 1:1 to Azure Service Bus.
- **RAG Knowledge Base:** `agents/rag/kb.py` queries Azure AI Search (`SEARCH_ENDPOINT`/`SEARCH_KEY`) when available and falls back to the local BM25/keyword KB over `data/seed_synthetic.py` when the subscription's free search SKU quota is exhausted.
- **What Monitoring Revealed:** Our 155-test evaluation caught intent-routing overlaps (`"general medicine slot"` matching `"medicine"` before `"slot"`), fixed cleanly by ordering intent precedence in `agents/orchestrator/app/main.py`.
