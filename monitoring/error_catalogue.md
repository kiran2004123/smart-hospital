# Error Taxonomy (Section 7.9)

| Error Code | Cause | Retry? | Alert? |
|---|---|---|---|
| `DEP_TIMEOUT` / `DEP_UNAVAILABLE` | Downstream service slow/down | Yes (backoff + circuit breaker) | If sustained |
| `DB_ERROR` / `DB_CONFLICT` | Connection failure or concurrent slot booking (`409`) | Connection: yes; Conflict: no | If sustained |
| `EVENT_PUBLISH_FAILED` / `EVENT_DEAD_LETTER` | Broker unavailable or poison message | Yes, then dead-letter | Yes |
| `AUTH_INVALID` / `AUTH_FORBIDDEN` | Bad JWT or insufficient role/scope | No | On spike |
| `VALIDATION_ERROR` | Invalid request payload | No | No |
| `LLM_RATE_LIMIT` / `LLM_TIMEOUT` | Azure OpenAI 429 or slow response | Yes (backoff) | If sustained |
| `GUARDRAIL_BLOCKED` | Safety rule blocked input/output | No | On spike |
| `APPROVAL_EXPIRED` | Human did not approve in time | Escalate | If sustained |
| `CONFIG_ERROR` | Missing config or Key Vault secret | No | Yes (critical) |
