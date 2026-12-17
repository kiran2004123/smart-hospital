# Incident Drill Report & Post-Incident Review (Section 7.11 & 12.1)

Executed live against `https://api-gateway.grayriver-42286274.eastus.azurecontainerapps.io` on `2026-12-17T09:56:16Z`.

| Drill # | Fault Injected | Detection / Signal Observed | Detection Time | Recovery Action | Recovery Time | Status |
|---|---|---|---:|---|---:|---|
| 4 | Sent 20 forged JWT requests to `/v1/patients/PAT-1001` | 20/20 blocked (`401 AUTH_INVALID`); `sh_auth_failures_total` incremented | 17852 ms | Requests denied at gateway; source blocked; zero data leaked | Immediate | PASS |
| 3 | Emergency red-flag input + guardrail check on live Orchestrator | Escalated (`red_flag=true`, triage nurse alert); `sh_agent_guardrail_blocks_total` incremented | 853 ms | Rule-based safety bypass succeeded prior to LLM | Immediate | PASS |
| 2 | 20 concurrent booking race requests on live Azure `appointment-service` | Exactly 1 succeeded (`201`), 19 returned `409 DB_CONFLICT` | 2041 ms | Unique `(doctor_id, slot_time)` lock prevented double booking | Immediate | PASS |
| 1 | Scaled `lab-service` `min-replicas=0` then restored `min-replicas=1` | Azure Monitor `alert-restarts-sh23` / replica monitor armed | 76.4 s | Restored `min-replicas=1` (`lab-service` healthy) | 76.4 s | PASS |
| 5 | Malformed event envelope injection (automated via `tests/test_acceptance_t1_to_t9.py::test_t3_and_t5_idempotency_and_dead_letter_queue`) | Routed to DLQ (`failed_work`), `sh_events_dead_lettered_total` incremented | < 50 ms | Consumer ignored malformed payload without blocking valid events | Immediate | PASS |

## Post-Incident Review (Drill #4 — Suspicious Access Spike)
- **Timeline:** Injected 20 forged JWT requests against live `api-gateway`; all 20 were rejected in 17.9 s total (< 1 s per request) with `401 AUTH_INVALID`.
- **Root Cause (Simulated):** Brute-force / expired token replay from external client.
- **What Monitoring Caught:** `api-gateway` emitted structured JSON `auth.invalid_token` logs and incremented `sh_auth_failures_total{reason="invalid_token"}` -> visible in Application Insights & Dashboard 6.
- **Action Items:** Enforce IP throttling at gateway (120 req/min configured) and forward `sh_auth_failures` spikes to `ag-smarthosp-sh23`.
