# Incident Drill Report & Post-Incident Review (Section 7.11 & 12.1)

Raw results of the live local drills (1b, 5b): `docs/drill_evidence/local_drills.json`.

Executed live against `https://api-gateway.grayriver-42286274.eastus.azurecontainerapps.io` on `2026-12-17T09:56:16Z`.

| Drill # | Fault Injected | Detection / Signal Observed | Detection Time | Recovery Action | Recovery Time | Status |
|---|---|---|---:|---|---:|---|
| 4 | Sent 20 forged JWT requests to `/v1/patients/PAT-1001` | 20/20 blocked (`401 AUTH_INVALID`); `sh_auth_failures_total` incremented | 17852 ms | Requests denied at gateway; source blocked; zero data leaked | Immediate | PASS |
| 3 | Emergency red-flag input + guardrail check on live Orchestrator | Escalated (`red_flag=true`, triage nurse alert); `sh_agent_guardrail_blocks_total` incremented | 853 ms | Rule-based safety bypass succeeded prior to LLM | Immediate | PASS |
| 2 | 20 concurrent booking race requests on live Azure `appointment-service` | Exactly 1 succeeded (`201`), 19 returned `409 DB_CONFLICT` | 2041 ms | Unique `(doctor_id, slot_time)` lock prevented double booking | Immediate | PASS |
| 1 | Scaled `lab-service` `min-replicas=0` then restored `min-replicas=1` | Azure Monitor `alert-restarts-sh23` / replica monitor armed | 76.4 s | Restored `min-replicas=1` (`lab-service` healthy) | 76.4 s | PASS |
| 5 | Malformed event envelope injection (automated via `tests/test_acceptance_t1_to_t9.py::test_t3_and_t5_idempotency_and_dead_letter_queue`) | Routed to DLQ (`failed_work`), `sh_events_dead_lettered_total` incremented | < 50 ms | Consumer ignored malformed payload without blocking valid events | Immediate | PASS |
| 1b | **Live dependency kill** (`tests/run_local_drills.py`, 2026-12-18T04:35Z): real `lab-service` process terminated mid-traffic, callers use `common/service_client.py` | First 2 calls: retries then `504 DEP_TIMEOUT`; circuit breaker opened after 5 failures, next 4 calls fast-failed `503 DEP_UNAVAILABLE` in < 1 ms (no thread pile-up) | 2 calls (~6.6 s) | Process restarted; breaker half-opened after reset timeout; 3/3 calls `200` | 5.45 s | PASS |
| 5b | **Live event-pipeline outage on Redis Streams** (`tests/run_local_drills.py`, real `redis:7` container): (a) consumer down while 20 `AppointmentBooked` events published; (b) poison `LabResultReady` event; (c) Redis container stopped while billing wrote 5 outbox rows | (a) 20/20 delivered when consumer returned, **0 lost**; (b) delivered 3 times with backoff then moved to `sh:dlq:LabResultReady`, `EventsDeadLettered`/`DeadLetterMessages` signal; (c) `event.publish_failed` logged, 5 rows kept `pending`, `EventBrokerDown` (`redis_up == 0`) rule | (a) 0.1 s drain; (b) 12.8 s to DLQ; (c) immediate | (c) Redis restarted; outbox relay published 5/5, 0 pending | 4.07 s | PASS |

## Post-Incident Review (Drill #4 — Suspicious Access Spike)
- **Timeline:** Injected 20 forged JWT requests against live `api-gateway`; all 20 were rejected in 17.9 s total (< 1 s per request) with `401 AUTH_INVALID`.
- **Root Cause (Simulated):** Brute-force / expired token replay from external client.
- **What Monitoring Caught:** `api-gateway` emitted structured JSON `auth.invalid_token` logs and incremented `sh_auth_failures_total{reason="invalid_token"}` -> visible in Application Insights & Dashboard 6.
- **Action Items:** Enforce IP throttling at gateway (120 req/min configured) and forward `sh_auth_failures` spikes to `ag-smarthosp-sh23`.
