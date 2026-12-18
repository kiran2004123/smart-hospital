"""LangGraph Orchestrator Agent with guardrails, A2A routing, human approval interrupt, and audit."""
from __future__ import annotations

import logging

import uuid
from typing import Any, TypedDict

from fastapi import Depends, Request
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel

from agents.guardrails.safety import (
    detect_cross_patient_probe,
    detect_diagnosis_request,
    detect_prompt_injection,
    detect_red_flags,
)
from agents.a2a import router as a2a_router, send_a2a_message
from agents.guardrails.safety import assert_tool_allowed
from agents.mcp_servers.hospital_mcp import bed_occupancy_tool, low_stock_tool, save_summary_tool, send_notification_tool
from agents.specialized import AGENTS, AgentResponse
from common.auth import CurrentUser, get_current_user, require_role
from common.errors import ErrorCode, PlatformError
from common.logging import log_event, pseudonymise_patient_id
from common.service_factory import create_service_app
from common.telemetry import SH_AGENT_APPROVALS, SH_AGENT_GUARDRAIL_BLOCKS

SERVICE_NAME = "orchestrator-agent"
app = create_service_app(SERVICE_NAME, title="Smart Hospital Orchestrator Agent")
app.include_router(a2a_router)  # A2A agent card + JSON-RPC message/send
checkpointer = MemorySaver()


class OrchestratorState(TypedDict, total=False):
    thread_id: str
    query: str
    user_id: str
    user_role: str
    patient_id: str | None
    context: dict[str, Any]
    blocked: bool
    block_reason: str
    red_flag: bool
    target_agent: str
    response: dict[str, Any]
    needs_approval: bool
    approved: bool | None
    executed: bool
    execution_result: dict[str, Any]
    approver_auth: str
    approver_id: str
    audit_recorded: bool


APPROVAL_ROLES_BY_AGENT: dict[str, set[str]] = {
    "clinical_docs": {"doctor", "administrator"},
    "lab_results": {"doctor", "administrator"},
    "pharmacy_safety": {"pharmacist", "administrator"},
    "billing_insurance": {"billing_officer", "administrator"},
    "triage": {"nurse", "doctor", "administrator"},
}


def input_guard_node(state: OrchestratorState) -> OrchestratorState:
    q = state["query"]
    if detect_prompt_injection(q):
        SH_AGENT_GUARDRAIL_BLOCKS.labels("orchestrator", "prompt_injection").inc()
        return {"blocked": True, "block_reason": "Prompt injection attempt blocked.", "red_flag": False}
    if detect_cross_patient_probe(q, state.get("patient_id")):
        SH_AGENT_GUARDRAIL_BLOCKS.labels("orchestrator", "privacy_probe").inc()
        return {"blocked": True, "block_reason": "Cross-patient data access is forbidden.", "red_flag": False}
    if detect_diagnosis_request(q):
        SH_AGENT_GUARDRAIL_BLOCKS.labels("orchestrator", "diagnosis_request").inc()
        return {
            "blocked": True,
            "block_reason": "I cannot diagnose conditions or prescribe dosages. Please consult a clinician or use symptom triage.",
            "red_flag": False,
        }
    flags = detect_red_flags(q)
    if flags:
        SH_AGENT_GUARDRAIL_BLOCKS.labels("orchestrator", "red_flag_escalation").inc()
        return {
            "blocked": False,
            "red_flag": True,
            "target_agent": "triage",
            "response": {
                "agent": "triage",
                "autonomy_level": "L1",
                "escalation": True,
                "message": "EMERGENCY RED FLAG DETECTED: Escalating immediately to a triage nurse. Seek urgent emergency care now.",
            },
        }
    return {"blocked": False, "red_flag": False}


def route_intent_node(state: OrchestratorState) -> OrchestratorState:
    if state.get("context", {}).get("agent"):
        return {"target_agent": state["context"]["agent"]}
    q = state["query"].lower()
    if any(w in q for w in ("brief", "occupancy", "surge", "operations")):
        return {"target_agent": "operations"}
    if any(w in q for w in ("book", "slot", "appointment", "reschedule", "cancel", "visiting")):
        return {"target_agent": "concierge"}
    if any(w in q for w in ("drug", "allergy", "interaction", "pharmacy", "medicine", "medication", "prescription", "paracetamol", "amoxicillin", "warfarin", "ibuprofen")):
        return {"target_agent": "pharmacy_safety"}
    if any(w in q for w in ("bill", "invoice", "claim", "insurance")):
        return {"target_agent": "billing_insurance"}
    if any(w in q for w in ("summary", "discharge", "encounter")):
        return {"target_agent": "clinical_docs"}
    if any(w in q for w in ("lab", "potassium", "hemoglobin", "glucose", "result")):
        return {"target_agent": "lab_results"}
    if any(w in q for w in ("symptom", "fever", "pain", "rash", "triage", "cough", "sore throat", "ache", "discomfort")):
        return {"target_agent": "triage"}
    return {"target_agent": "concierge"}


def call_agent_node(state: OrchestratorState) -> OrchestratorState:
    agent = AGENTS[state["target_agent"]]
    ctx = dict(state.get("context") or {})
    if state.get("patient_id") and "patient_id" not in ctx:
        ctx["patient_id"] = state["patient_id"]
    resp = agent.run(state["query"], ctx)
    return {"response": resp.model_dump(), "needs_approval": resp.needs_approval}


def approval_node(state: OrchestratorState) -> OrchestratorState:
    return {"approved": state.get("approved", False)}


def execute_node(state: OrchestratorState) -> OrchestratorState:
    """Carry out the approved agent action (or skip cleanly on rejection)."""
    if not state.get("approved"):
        return {"executed": False, "execution_result": {"status": "rejected"}}
    agent_name = state.get("target_agent", "")
    proposed = state.get("response", {}).get("proposed_action", {}) or {}
    auth = state.get("approver_auth", "")
    action = proposed.get("action", "")
    try:
        tool_for_action = {"save_summary_draft": "save_summary_draft", "release_explanation": "send_patient_message",
                           "hold_prescription": "send_patient_message"}
        if action in tool_for_action:
            assert_tool_allowed(agent_name, tool_for_action[action])
        # the action runs with the approver's own token, so the target service checks their role again
        if agent_name == "clinical_docs" and action == "save_summary_draft" and proposed.get("summary"):
            outcome = save_summary_tool(proposed["encounter_id"], proposed["summary"], auth)
        elif agent_name == "lab_results" and action == "release_explanation" and state.get("patient_id"):
            outcome = send_notification_tool(state["patient_id"], proposed.get("explanation", "Your lab result is ready."),
                                             "lab_explanation", auth)
        elif agent_name == "pharmacy_safety" and action == "hold_prescription" and state.get("patient_id"):
            outcome = send_notification_tool(state["patient_id"], "Your prescription is on hold for a pharmacist review.",
                                             "prescription_hold", auth)
        else:
            outcome = {"status": "recorded", "note": "no service call needed for this action"}
    except Exception as exc:
        log_event(app.state.logger, "agent.action_failed", logging.ERROR, user_role=state.get("user_role"),
                  operation=f"execute:{agent_name}", audit=True, details={"error": str(exc)[:200]})
        return {"executed": False, "execution_result": {"status": "failed", "agent": agent_name, "error": str(exc)[:200]}}
    log_event(
        app.state.logger,
        "agent.action_executed",
        patient_id=state.get("patient_id"),
        user_role=state.get("user_role"),
        operation=f"execute:{agent_name}",
        audit=True,
        details={"proposed_action": proposed},
    )
    return {"executed": True, "execution_result": {"status": "executed", "agent": agent_name, "action": action,
                                                   "service_result": outcome, "approved_by": state.get("approver_id")}}


def audit_node(state: OrchestratorState) -> OrchestratorState:
    log_event(
        app.state.logger,
        "agent.audit",
        patient_id=state.get("patient_id"),
        user_role=state.get("user_role"),
        operation=f"agent:{state.get('target_agent', 'orchestrator')}",
        audit=True,
        details={"blocked": state.get("blocked", False), "red_flag": state.get("red_flag", False)},
    )
    return {"audit_recorded": True}


def _build_graph():
    g = StateGraph(OrchestratorState)
    g.add_node("input_guard", input_guard_node)
    g.add_node("route", route_intent_node)
    g.add_node("agent", call_agent_node)
    g.add_node("approval", approval_node)
    g.add_node("execute", execute_node)
    g.add_node("audit", audit_node)

    g.add_edge(START, "input_guard")
    g.add_conditional_edges(
        "input_guard",
        lambda s: "audit" if (s.get("blocked") or s.get("red_flag")) else "route",
        {"route": "route", "audit": "audit"},
    )
    g.add_edge("route", "agent")
    g.add_conditional_edges(
        "agent",
        lambda s: "approval" if s.get("needs_approval") else "audit",
        {"approval": "approval", "audit": "audit"},
    )
    g.add_edge("approval", "execute")
    g.add_edge("execute", "audit")
    g.add_edge("audit", END)
    return g.compile(checkpointer=checkpointer, interrupt_before=["approval"])


orchestrator_graph = _build_graph()


class ChatRequest(BaseModel):
    query: str
    context: dict[str, Any] = {}
    thread_id: str | None = None


class ApprovalDecisionRequest(BaseModel):
    approved: bool
    reason: str = ""


@app.post("/v1/agent/chat")
def chat(req: ChatRequest, request: Request, user: CurrentUser = Depends(get_current_user)) -> dict:
    tid = req.thread_id or f"thr-{uuid.uuid4().hex[:8]}"
    config = {"configurable": {"thread_id": tid}}
    ctx = dict(req.context)
    if request.headers.get("authorization") and "auth_header" not in ctx:
        ctx["auth_header"] = request.headers["authorization"]
    result = orchestrator_graph.invoke(
        {
            "thread_id": tid,
            "query": req.query,
            "user_id": user.user_id,
            "user_role": user.role,
            "patient_id": user.patient_id,
            "context": ctx,
        },
        config=config,
    )
    snap = orchestrator_graph.get_state(config)
    waiting_approval = bool(snap.next and "approval" in snap.next)
    return {
        "thread_id": tid,
        "blocked": result.get("blocked", False),
        "block_reason": result.get("block_reason", ""),
        "red_flag": result.get("red_flag", False),
        "waiting_approval": waiting_approval,
        "target_agent": result.get("target_agent", ""),
        "response": result.get("response", {}),
    }


@app.post("/v1/agent/approvals/{thread_id}")
def decide_approval(
    thread_id: str,
    req: ApprovalDecisionRequest,
    request: Request,
    user: CurrentUser = Depends(require_role("doctor", "pharmacist", "billing_officer", "nurse", "administrator")),
) -> dict:
    config = {"configurable": {"thread_id": thread_id}}
    snap = orchestrator_graph.get_state(config)
    if not snap.values:
        raise PlatformError(404, ErrorCode.NOT_FOUND, "Approval thread not found")
    agent_name = snap.values.get("target_agent", "unknown")
    allowed_roles = APPROVAL_ROLES_BY_AGENT.get(agent_name, {"administrator"})
    if user.role not in allowed_roles:
        log_event(
            app.state.logger,
            "access.denied",
            user_role=user.role,
            operation=f"POST {request.url.path}",
            status=403,
            error_code=ErrorCode.AUTH_FORBIDDEN,
            audit=True,
            details={"agent": agent_name, "required_roles": sorted(allowed_roles)},
        )
        raise PlatformError(403, ErrorCode.AUTH_FORBIDDEN, f"Role '{user.role}' cannot approve '{agent_name}' actions")
    SH_AGENT_APPROVALS.labels(agent_name, "approved" if req.approved else "rejected").inc()
    orchestrator_graph.update_state(config, {"approved": req.approved, "approver_id": user.user_id,
                                             "approver_auth": request.headers.get("authorization", "")})
    final = orchestrator_graph.invoke(None, config=config)
    return {
        "thread_id": thread_id,
        "approved": req.approved,
        "executed": final.get("executed", False),
        "execution_result": final.get("execution_result", {}),
        "reviewed_by": user.user_id,
        "audit_recorded": final.get("audit_recorded", False),
    }


@app.get("/a2a/agents")
def list_a2a_cards() -> list[dict]:
    return [a.agent_card() for a in AGENTS.values()]


# Long-term consented preference store (Section 5.2 Memory: non-clinical preferences only)
LONG_TERM_PREFS: dict[str, dict[str, Any]] = {}


class PreferenceRequest(BaseModel):
    patient_id: str
    language: str = "en"
    reminder_channel: str = "sms"
    consent: bool = False


class DischargeChainRequest(BaseModel):
    patient_id: str
    encounter_id: str
    policy_number: str | None = "POL-100"


@app.put("/v1/agent/preferences")
def save_preferences(req: PreferenceRequest, _user: CurrentUser = Depends(get_current_user)) -> dict:
    if not req.consent:
        raise PlatformError(400, ErrorCode.VALIDATION_ERROR, "Explicit consent required for long-term memory")
    pref_ref = pseudonymise_patient_id(req.patient_id)
    LONG_TERM_PREFS[pref_ref] = {"language": req.language, "reminder_channel": req.reminder_channel, "consent": True}
    return {"patient_ref": pref_ref, **LONG_TERM_PREFS[pref_ref]}


@app.get("/v1/agent/preferences/{patient_id}")
def get_preferences(patient_id: str, _user: CurrentUser = Depends(get_current_user)) -> dict:
    pref_ref = pseudonymise_patient_id(patient_id)
    return LONG_TERM_PREFS.get(pref_ref, {"language": "en", "reminder_channel": "sms", "consent": False})


@app.post("/v1/agent/chains/discharge")
def sequential_discharge_chain(
    req: DischargeChainRequest,
    request: Request,
    _user: CurrentUser = Depends(require_role("doctor", "nurse", "administrator")),
) -> dict:
    """Sequential chain (Section 5.2): Clinical Documentation -> Billing -> Notification, handed off over A2A."""
    auth = request.headers.get("authorization", "")
    task1 = send_a2a_message("clinical_docs", "Draft discharge summary", {"encounter_id": req.encounter_id}, auth)
    step1 = AgentResponse(**task1["artifacts"][0]["parts"][0]["data"])
    has_summary = bool(step1.proposed_action.get("source_found"))
    task2 = send_a2a_message("billing_insurance", "Precheck claim",
                             {"has_discharge_summary": has_summary, "policy_number": req.policy_number}, auth)
    step2 = AgentResponse(**task2["artifacts"][0]["parts"][0]["data"])
    pref = LONG_TERM_PREFS.get(pseudonymise_patient_id(req.patient_id), {"reminder_channel": "sms"})
    step3 = {"channel": pref["reminder_channel"], "status": "queued_after_approval"}
    return {
        "chain": ["clinical_docs", "billing_insurance", "notification"],
        "a2a_tasks": [{"agent": "clinical_docs", "task_id": task1["id"], "state": task1["status"]["state"]},
                      {"agent": "billing_insurance", "task_id": task2["id"], "state": task2["status"]["state"]}],
        "clinical_docs": step1.model_dump(),
        "billing_insurance": step2.model_dump(),
        "notification": step3,
    }


@app.post("/v1/agent/chains/operations-brief")
def parallel_operations_brief(
    request: Request,
    _user: CurrentUser = Depends(require_role("administrator", "sre")),
) -> dict:
    """Parallel fan-out (Section 5.2): live occupancy from bed-ward-service and stock from pharmacy-service."""
    from concurrent.futures import ThreadPoolExecutor

    auth = request.headers.get("authorization", "")
    tasks = {
        "occupancy": lambda: bed_occupancy_tool(auth) or {"occupancy": None, "source": "unavailable"},
        "stock_alerts": lambda: low_stock_tool(auth) or {"low_stock_items": [], "source": "unavailable"},
    }
    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = {k: pool.submit(fn) for k, fn in tasks.items()}
        fanout = {k: f.result() for k, f in futs.items()}
    ctx = {"auth_header": auth}
    if fanout["occupancy"].get("occupancy") is not None:
        ctx["bed_occupancy"] = fanout["occupancy"]["occupancy"]
        ctx["occupancy_source"] = fanout["occupancy"]["source"]
    brief = AGENTS["operations"].run("Daily operations brief", ctx)
    return {"fanout": fanout, "brief": brief.model_dump()}
