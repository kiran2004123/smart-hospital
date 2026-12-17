# Smart Hospital Platform — Incident Runbook (Section 7.11)

## Service down or high failure rate
- **Confirm:** Check Application Map and Failures view (`http_requests_total{status=~"5.."}`); identify failing service and recent revision.
- **Mitigate:** Roll back Container App revision, restart replica, or scale up.
- **Escalate to:** Service owner.

## Dead-letter messages
- **Confirm:** Inspect `failed_work` table / Service Bus DLQ and `error_code` (`EVENT_DEAD_LETTER`); determine if poison message or broken consumer.
- **Mitigate:** Fix consumer validation or payload, then replay from dead-letter queue.
- **Escalate to:** Service owner.

## Event backlog
- **Confirm:** Check queue depth, consumer replicas, and PostgreSQL CPU/connections.
- **Mitigate:** Scale consumers, fix slow queries, or temporarily throttle producers.
- **Escalate to:** Platform owner.

## Critical lab alert late
- **Confirm:** Trace `CriticalLabValueDetected` via `correlation_id` from `lab-service` to `notification-service` and `lab_results` agent.
- **Mitigate:** Re-send manually, call ordering physician immediately, and repair failing hop.
- **Escalate to:** Clinical lead and service owner.

## LLM throttling (429)
- **Confirm:** Check `sh.llm.errors{code="429"}` by deployment and Azure OpenAI quota.
- **Mitigate:** Reduce concurrency, apply exponential backoff, increase TPM quota, or fall back to deterministic rule-based booking/triage.
- **Escalate to:** Platform owner.

## Suspicious access (403 / Auth spike)
- **Confirm:** Query `access.denied` audit logs for `user_role`, `AppRoleName`, and timestamp.
- **Mitigate:** Revoke token/user account, review `audit_records`, notify security contact.
- **Escalate to:** Security contact.
