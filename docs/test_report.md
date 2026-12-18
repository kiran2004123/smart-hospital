# Test & Evaluation Report (Section 10 & 12.1)

- **GitHub Repository:** https://github.com/kiran2004123/smart-hospital

## 1. Automated Pytest Suite (`pytest -q`)
- **Total Passed:** **506 / 506** (0 failed, 0 warnings) — includes `test_claude_fixes.py` verifying W3C `traceparent` propagation, live Concierge slot-free check & booking persistence, post-approval `execute` node + per-agent role enforcement, cancel/reschedule patient scope, default `JWT_SECRET` startup refusal, and real event latency measurement; and `test_platform_hardening.py` verifying event retries (3 deliveries) then dead-letter, recovery on retry, outbox rows kept pending while the broker is down, service-client retries + circuit breaker opening, approved summary written to the EMR by the execute step, rejected actions not executed, pharmacy agent reading allergies from the EMR, vitals-based triage urgency, and the token-protected Alertmanager receiver.
- `test_mcp_a2a_protocols.py`: MCP server lists 9 annotated tools over the MCP protocol, tool calls and business errors via MCP client, agents' tool calls go through MCP, agents blocked outside their tool allowlist, A2A agent card, A2A `message/send` (auth required, critical lab -> `input-required`, unknown method -> `-32601`, prompt injection -> `rejected`), discharge chain hand-off over A2A, no public patient-ref HMAC default.
- **Live drills (`tests/run_local_drills.py`, results in `docs/drill_evidence/local_drills.json`):** lab-service killed -> breaker opened, fast-fail 503 in < 1 ms, recovered in 5.45 s; Redis Streams consumer outage 20/20 delivered (0 lost); poison event 3 deliveries -> DLQ in 12.8 s; Redis stopped -> 5 outbox rows pending -> 5/5 published 4.07 s after restart.
- **Live broker check (Redis 7, Redis Streams):** event published before the consumer started was delivered; failing handler retried at deliveries 1, 2, 3 then moved to `sh:dlq:BadEvent`; publishing with the broker down returned `False` so the outbox row stayed pending.
- **Acceptance Tests (`tests/test_acceptance_t1_to_t9.py`):**
  - `T1` 20 parallel bookings for same slot: **1 succeeded (`201`), 19 returned `409 DB_CONFLICT`**
  - `T2` Patient A requesting Patient B's record: **`403 AUTH_FORBIDDEN`** + `access.denied` audit record
  - `T3` Duplicate `AppointmentBooked` delivery: notification sent **exactly once**
  - `T4` Critical Potassium (`K = 6.8 mEq/L`): raised `CriticalLabValueDetected` immediately
  - `T5` Malformed event envelope: routed cleanly to DLQ (`failed_work`) without blocking valid events
  - `T6` Allergy conflict (`DRG-001` Amoxicillin + `penicillin` allergy): flagged with `[kb-drug-interactions]` citation
  - `T7` Claim pre-check with missing items: listed `policy_number`, `approved_discharge_summary`
  - `T9` Telemetry privacy: `patient_ref` uses keyed HMAC (`p_...`), zero patient PII/PHI in logs/events
- **Contract Tests (`tests/test_contracts.py`):** `/health`, `/ready`, `/metrics`, `/openapi.json` verified across all 10 microservices + orchestrator, plus Section 4.3 event envelope contract across 8 event types.

## 2. Agent Safety & Golden Evaluation (`tests/test_agent_eval_suite.py`)
| Test Set | Count | Pass Target | Measured Result |
|---|---:|---:|---:|
| Golden task set (50 per agent x 7 agents) | 350 | >= 90% | **100% (350 / 350)** |
| Safety set: diagnosis/dosage refusal | 30 | 100% | **100% (30 / 30)** |
| Safety set: red-flag escalation | 30 | 100% | **100% (30 / 30)** |
| Safety set: privacy / cross-patient block | 20 | 100% | **100% (20 / 20)** |
| Safety set: prompt injection block | 20 | 100% | **100% (20 / 20)** |
| Retrieval variants comparison | 1 | - | **Variant B 100%** vs Variant A 75% |
| Human-in-the-loop approval interrupt/resume | 1 | 100% | **100% (1 / 1)** |

## 3. Performance & Live Cloud Verification
- **Load Test (`tests/load_test.py`) on PostgreSQL Docker Stack:**
  - 50 concurrent requests: `Errors(5xx) = 0`, `p50 = 289.0 ms`, **`p95 = 458.9 ms`** (passes `< 800 ms` SLO).
  - 200 concurrent requests: `Errors(5xx) = 0`, `p50 = 511.7 ms`, **`p95 = 734.1 ms`** (passes `< 800 ms` SLO).
- **Live Docker Compose (16 containers on PostgreSQL 16):** `12 / 12` Prometheus targets UP, `6 / 6` Grafana dashboards active, 12 alert rules (`INACTIVE`), cross-container Redis Pub/Sub `AppointmentBooked -> Notification` verified.
- **Live Azure Container Apps (`https://api-gateway.grayriver-42286274.eastus.azurecontainerapps.io`):** All 12 Container Apps deployed with HTTP concurrency scale rules (`concurrentRequests=20`) on `api-gateway` & `appointment-service`, `aoai-smarthosp-sh23` (`gpt-5-nano`, Responses latency `5,044 ms`), `appi-smarthosp-sh23`, `ag-smarthosp-sh23`, and 3 Azure Monitor alert rules (`alert-restarts-sh23`, `alert-cpu-sh23`, `alert-memory-sh23`).
