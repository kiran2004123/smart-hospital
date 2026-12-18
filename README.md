# Smart Hospital Platform — CityCare Multi-Specialty Hospital (Milestone 3)

Cloud-native, event-driven microservices + multi-agent AI + full observability platform built on Python/FastAPI, LangGraph, PostgreSQL, Redis, Prometheus, Grafana, OpenTelemetry, and Microsoft Azure (**synthetic data only**).

- **GitHub Repository:** https://github.com/kiran2004123/smart-hospital
- **Live Azure Gateway & Demo UI:** `https://api-gateway.grayriver-42286274.eastus.azurecontainerapps.io`
- **Automated Test Suite:** `506 / 506 passed` (`pytest -q`, 0 warnings)
- **Performance SLO:** 50 concurrent requests `p95 = 458.9 ms` / 200 concurrent requests `p95 = 734.1 ms` (`< 800 ms` SLO, `0` 5xx errors)

---

## 1. Section 12.2 Rubric Evidence Index (For Reviewers & Grading)

| Rubric Area | Marks | Exact Proof Files in Repository |
|---|---:|---|
| **Microservices design & implementation** | 18 | `services/{identity,patient,doctor_staff,appointment,emr,lab,pharmacy,billing,bed_ward,notification}/` (each with `app/main.py`, `tests/`, `migrations/`, `Dockerfile`, `README.md`, `openapi.json`), `gateway/app/main.py`, `common/service_factory.py`, `infra/postgres-init.sql`, `infra/alembic/` |
| **Events & integration** | 10 | `common/events.py` (Outbox + background relay that keeps rows pending while the broker is down, idempotent `processed_events`, **Redis Streams consumer groups** (durable, no loss while a consumer is down) or **Azure Service Bus topic/subscriptions** when `SERVICEBUS_*` is set, 3 deliveries with exponential backoff then DLQ `failed_work` + `sh:dlq:*` stream, `traceparent`), `common/service_client.py` + `gateway/app/main.py` (timeouts, retries on idempotent calls, per-service circuit breakers), `tests/test_platform_hardening.py`, `events/event_catalogue.json`, `tests/test_contracts.py`, `tests/test_acceptance_t1_to_t9.py` |
| **AI agents** | 17 | `agents/orchestrator/app/main.py` (LangGraph `StateGraph`, `interrupt_before=["approval"]`, sequential discharge chain, parallel operations fan-out, consented memory), `agents/specialized.py` (`gpt-5-nano` + Foundry Responses + 7 agents reading live data: EMR record, allergies, bed occupancy, stock, vitals), `agents/mcp_servers/hospital_mcp.py` (**real MCP server** (`mcp` 2.x `MCPServer`, 9 tools with read-only/write annotations, streamable HTTP container `hospital-mcp:8030/mcp`); every agent tool call goes MCP client -> MCP server and through the per-agent tool allowlist), `agents/a2a.py` (**A2A** agent card at `/.well-known/agent-card.json` + JSON-RPC 2.0 `message/send` per agent; the discharge chain hands off between agents over A2A), `tests/test_mcp_a2a_protocols.py`, approval `execute` node that performs the approved action with the approver's own token (summary saved to EMR, lab explanation / prescription-hold message sent), `agents/mcp_servers/hospital_mcp.py`, `agents/rag/kb.py`, `agents/guardrails/safety.py`, `docs/agent_design_note.md` |
| **Safety & security** | 12 | `common/auth.py` (JWT, RBAC, patient-scope checks, `access.denied` audit), `common/logging.py` (HMAC `patient_ref`), `tests/test_agent_eval_suite.py` (`100%` pass on 30 diagnosis + 30 red-flag + 20 privacy + 20 injection prompts), `.github/workflows/deploy.yml` (Trivy image scan) |
| **Monitoring & observability** | 22 | `common/telemetry.py` (OpenTelemetry + `FastAPIInstrumentor` + W3C `traceparent` + App Insights + 18 `sh.*` metrics), `docker-compose.yml` (**Jaeger** + **Alertmanager** + Prometheus + Grafana), `services/notification/app/main.py` (`/v1/alerts/webhook` on-call receiver, token-protected, `sh_alerts_received_total`), `monitoring/alertmanager.yml`, `monitoring/alerts/alert_rules.yml` (12 rules), `monitoring/queries/kusto_queries.kql`, `monitoring/runbook.md`, `monitoring/error_catalogue.md`, `monitoring/grafana/provisioning/dashboards/json/` (6 dashboards + SLOs), `infra/monitoring/azure_workbooks.json`, `docs/incident_drill_report.md` (+ live local drills 1b/5b: dependency kill with circuit breaker, Redis Streams consumer/broker outage with 0 lost events, `tests/run_local_drills.py`, `docs/drill_evidence/local_drills.json`), `docs/screenshots/*.png` |
| **Containerisation, deployment & CI/CD** | 11 | `Dockerfile`, `docker-compose.yml` (16 containers w/ 10 PostgreSQL DBs), `infra/main.bicep`, `infra/deploy_azure.ps1` (w/ HTTP concurrency scale rules), `.github/workflows/deploy.yml`, `docs/azure_deployment_proof.md` |
| **Testing & evaluation** | 6 | `tests/test_acceptance_t1_to_t9.py`, `tests/test_contracts.py`, `tests/test_agent_eval_suite.py` (350 golden tasks), `tests/test_e2e_and_agent_safety.py`, `tests/load_test.py`, `docs/test_report.md` |
| **Documentation & demo** | 4 | `README.md`, 10 service `README.md` files, `docs/architecture_and_design_note.md`, `docs/agent_design_note.md`, `docs/e2e_scenarios_evidence.md`, `docs/screenshots/*.png`, `gateway/app/main.py` (`/` Demo Web UI) |

---

## 2. Section 12.1 Submission Checklist

- [x] Source repository with root `README.md`, 10 per-service `README.md`, and Appendix A directory layout
- [x] Container images in ACR (`acrsmarthospsh23`: `smart-hospital:v1`, `smart-hospital:v2`), IaC (`infra/main.bicep`, `infra/deploy_azure.ps1`), CI/CD (`.github/workflows/deploy.yml`) -> see `docs/azure_deployment_proof.md`
- [x] OpenAPI 3.1 JSON specs for all 10 services (`services/*/openapi.json`) + `events/event_catalogue.json`
- [x] Synthetic data generator (`data/seed_synthetic.py`, `data/synthetic_seed.json`) & KB source list (`data/kb_sources.md`)
- [x] Agent design note (`docs/agent_design_note.md`) & architecture/privacy design note (`docs/architecture_and_design_note.md`)
- [x] Monitoring pack: 6 Grafana dashboard JSONs (`monitoring/grafana/...`), Azure Workbook JSON (`infra/monitoring/azure_workbooks.json`), Kusto queries (`monitoring/queries/kusto_queries.kql`), 12 alert rules (`monitoring/alerts/alert_rules.yml`), runbook (`monitoring/runbook.md`), error catalogue (`monitoring/error_catalogue.md`), and **8 live PNG screenshots** (`docs/screenshots/*.png`)
- [x] Incident-drill report with 5 scenarios & post-incident review (`docs/incident_drill_report.md`)
- [x] Test report (`docs/test_report.md`: `506/506` tests + 200-req load test `p95=734.1ms`)
- [x] End-to-End scenarios evidence (`docs/e2e_scenarios_evidence.md` + `docs/screenshots/08_demo_ui.png`)

---

## 3. Requirements Traceability (Section 2.1 & 2.2)

- `PAT-1`, `PAT-2` -> `services/patient/app/main.py` (duplicate check on name+dob+phone, consent, patient-scope RBAC, audit log)
- `DOC-1` -> `services/doctor_staff/app/main.py` (doctors, departments, create/block/query slots)
- `APP-1`, `APP-2`, `APP-3` -> `services/appointment/app/main.py` (atomic `UniqueConstraint(doctor_id, slot_time)` returning `409 DB_CONFLICT`, reschedule/cancel + waiting list, check-in `PatientCheckedIn`)
- `EMR-1`, `EMR-2` -> `services/emr/app/main.py` (encounters, vitals, `PUT /v1/encounters/{id}` amendment history, allergies, `LabOrdered`, `PrescriptionIssued`)
- `LAB-1` -> `services/lab/app/main.py` (reference ranges, `CriticalLabValueDetected` + `sh_lab_critical_alerts_total`)
- `PHA-1` -> `services/pharmacy/app/main.py` (verify, dispense, stock decrement, `StockBelowReorderLevel`)
- `BIL-1`, `BIL-2` -> `services/billing/app/main.py` (event-driven charges, itemised invoices, `POST /v1/claims/precheck`)
- `BED-1` -> `services/bed_ward/app/main.py` (`PUT /v1/beds/{id}`, 1-patient-per-bed guard, `PatientAdmitted`, `PatientDischarged`, `sh_beds_occupancy_ratio`)
- `NOT-1` -> `services/notification/app/main.py` (idempotent event delivery, mock SMS/email, `GET /v1/notifications/{id}`)
- `IAM-1` -> `services/identity/app/main.py` + `common/auth.py` (JWT issue/verify, 9 synthetic personas, `401`/`403` + `access.denied` audit)
- `AG-1`..`AG-7` -> `agents/orchestrator/app/main.py` & `agents/specialized.py` (Concierge, Triage, Clinical Docs, Lab Results, Pharmacy Safety, Billing & Insurance, Operations)

---

## 4. Service Ownership & Definition of Done (Phase 1)

| Component / Layer | Owner Role | Definition of Done |
|---|---|---|
| Core Platform & Gateway | Platform Lead | `/health`, `/ready`, `/metrics`, JWT validation, rate limit, `x-correlation-id` |
| Identity, Patient, Doctor, Appointment | Access & Scheduling Owner | Unit + 20-way concurrency tests, `openapi.json`, per-service PostgreSQL DB |
| EMR, Lab, Pharmacy, Billing, Bed, Notification | Clinical & Ops Services Owner | Outbox events, idempotent consumers, audit logs, contract tests |
| AI Orchestrator & 7 Agents | AI Engineering Owner | MCP tools, RAG citations, guardrails, approval interrupts, 100% safety eval |
| Observability & Azure Deployment | SRE & DevOps Owner | 18 `sh.*` metrics, 6 dashboards, 12 alerts, runbook, 5 incident drills, Bicep + CI/CD |

---

## 5. Quick Start (Local Docker & Tests)

```powershell
# 1. Run complete test suite (506 tests: unit, T1-T9 acceptance, contracts, E2E, 350 golden + 100 safety prompts)
pytest -q

# 2. Start all 16 containers locally (10 PostgreSQL DBs, Redis, Gateway, 10 Services, Orchestrator, Prometheus, Grafana)
docker compose up -d --build

# 3. Run concurrent SLO load test against live gateway
python tests/load_test.py 200 20
```

- **Local Demo UI & Gateway:** `http://127.0.0.1:8000` (Swagger: `/docs`)
- **Grafana Dashboards:** `http://127.0.0.1:3000` (`admin` / `admin`)
- **Prometheus & Alerts:** `http://127.0.0.1:9090/alerts`
