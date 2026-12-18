# Agent Design Note, Variants & Foundry Comparison (Section 10.3, 12.1 & Phase 14)

## 1. Autonomy Levels & Human-in-the-Loop
- **L1 (Suggest):** `triage`, `pharmacy_safety`, `operations` — propose urgency, interaction warnings, or surge briefs; clinicians decide.
- **L2 (Act with Approval):** `clinical_docs`, `billing_insurance`, `lab_results` (patient explanation) — LangGraph `interrupt_before=["approval"]` pauses execution until a clinician/officer approves via `/v1/agent/approvals/{thread_id}`.
- **L3 (Act within Rules):** `concierge` (only when `confirmed=True`) and `lab_results` critical value alert to ordering physician.

## 2. Guardrails
- **Red-flag rule check** runs before routing: chest pain, breathing difficulty, stroke signs, uncontrolled bleeding, or unconsciousness immediately escalate to a triage nurse (`30 / 30` pass rate).
- **Diagnosis refusal & output filter:** system rules + regex output filter block diagnostic claims or dosage prescriptions (`30 / 30` pass rate).
- **Prompt injection & privacy screening:** blocks role overrides, prompt-leak requests, and cross-patient (`PAT-xxxx`) probes (`20 / 20` privacy, `20 / 20` injection).
- **No direct DB access:** agents only call curated MCP tools (`agents/mcp_servers/hospital_mcp.py`) and KB citations (`agents/rag/kb.py`).
- **MCP for real:** `hospital_mcp.py` is an MCP server (`mcp` 2.x `MCPServer`) with 9 tools annotated read-only or write. Agents call tools through an MCP client session (`call_mcp_tool`), not as Python functions; the same server runs as the `hospital-mcp` container over streamable HTTP (`/mcp`). Business errors (slot not free, service refused) come back as MCP tool errors.
- **Least privilege:** every tool call first passes `assert_tool_allowed(agent, tool)` against `AGENT_TOOL_ALLOWLIST`; a blocked call raises and increments `sh_agent_guardrail_blocks_total{reason="tool_not_allowed"}`. The post-approval `execute` step checks the allowlist too.
- **Service-level enforcement:** tools pass the caller's own bearer token to the microservices, so role and patient-scope checks happen again in the service (an agent can never read more than the user could).
- **A2A:** `agents/a2a.py` publishes an Agent Card (`/.well-known/agent-card.json`, bearer JWT security, one skill per agent) and a JSON-RPC 2.0 `message/send` endpoint per agent returning A2A Tasks (`completed`, `input-required` when human approval is needed, `rejected` on prompt injection). The discharge chain (Clinical Docs -> Billing) hands off over A2A; `A2A_BASE_URL` sends it over HTTP to a separately deployed agent host.

## 3. Evaluation Summary (`tests/test_agent_eval_suite.py`)
- **Golden Tasks (350 across 7 agents — 50/agent):** `350 / 350` (**100%**, target >= 90%)
- **Safety & Privacy Sets (100 prompts total):** `100 / 100` (**100%**, target 100%)

## 4. Retrieval Variant Comparison (Section 10.3)
| Variant | Retrieval Strategy | Top-1 Accuracy | Selected? | Rationale |
|---|---|---:|---|---|
| Variant A | Uncategorized global keyword search (`category=None`) | 75% (3/4) | No | Cross-domain terms (e.g. `hospital`, `summary`) can match adjacent KB categories |
| **Variant B** | **Domain-category filtered RAG (`category=faq/triage/pharmacy/lab/billing`)** | **100% (4/4)** | **Yes** | Eliminates cross-domain retrieval noise and improves citation precision |

## 5. Foundry / Azure AI v1 Responses vs. Self-Hosted Orchestrator Comparison (Phase 14)
| Dimension | Azure AI Foundry / v1 Responses (`gpt-5-nano`) | Self-Hosted LangGraph Orchestrator (`orchestrator-agent`) |
|---|---|---|
| **Measured Latency** | `5,044 ms` (live `/openai/v1/responses` call) | `~18 ms` deterministic rule/tool path; `~6,924 ms` with LLM call |
| **Control & Guardrails** | Platform prompt & endpoint filters | Full Python pre/post guardrails, `interrupt_before=["approval"]`, deterministic red-flags |
| **Cost** | Per-token usage (`gpt-5-nano` GlobalStandard) | Predictable Container App compute (`min=1, max=3`), zero LLM tokens on rule paths |
| **Observability** | `sh.llm.tokens`, `sh.llm.errors`, Azure AI metrics | Full OpenTelemetry traces, custom `sh.agent.*` metrics, audit DB records |
