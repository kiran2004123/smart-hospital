"""BaseAgent + 7 Specialised AI Agents with telemetry, guardrails, RAG, MCP tools, and A2A cards."""
from __future__ import annotations

import inspect
import os
import time
from typing import Any

from pydantic import BaseModel

from agents.guardrails.safety import ToolNotAllowedError, assert_tool_allowed, sanitize_output_no_diagnosis
from agents.mcp_servers.hospital_mcp import (
    call_mcp_tool,
    bed_occupancy_tool,
    get_encounter_tool,
    book_appointment_tool,
    check_lab_value_tool,
    check_pharmacy_safety_tool,
    search_slots_tool,
)
from agents.rag.kb import retrieve_kb_passages
from common.logging import pseudonymise_patient_id
from common.telemetry import (
    SH_AGENT_DURATION_MS,
    SH_AGENT_GUARDRAIL_BLOCKS,
    SH_AGENT_RUNS,
    SH_LLM_ERRORS,
    SH_LLM_TOKENS,
)


def call_azure_openai_if_configured(agent_name: str, system_prompt: str, user_prompt: str) -> str | None:
    """Call Azure OpenAI when AOAI_ENDPOINT and AOAI_API_KEY are configured; return None otherwise."""
    endpoint = os.getenv("AOAI_ENDPOINT", "")
    api_key = os.getenv("AOAI_API_KEY", "")
    deployment = os.getenv("CHAT_DEPLOYMENT", "gpt-5-nano")
    if not endpoint or not api_key:
        return None
    try:
        from langchain_openai import AzureChatOpenAI
        params: dict[str, Any] = {
            "azure_endpoint": endpoint,
            "api_key": api_key,
            "azure_deployment": deployment,
            "api_version": os.getenv("AOAI_API_VERSION", "2025-04-01-preview"),
            "max_completion_tokens": int(os.getenv("MAX_TOKENS_PER_REQUEST", "1000")),
        }
        if not deployment.startswith("gpt-5"):
            params["temperature"] = 0.1
        llm = AzureChatOpenAI(**params)
        res = llm.invoke([("system", system_prompt), ("user", user_prompt)])
        usage = getattr(res, "usage_metadata", None) or {}
        if usage:
            SH_LLM_TOKENS.labels(deployment, "input", agent_name).inc(usage.get("input_tokens", 0))
            SH_LLM_TOKENS.labels(deployment, "output", agent_name).inc(usage.get("output_tokens", 0))
        text = str(res.content).strip()
        return text or None
    except Exception as exc:
        code = "429" if "429" in str(exc) else "error"
        SH_LLM_ERRORS.labels(code, deployment).inc()
        return None


class AgentResponse(BaseModel):
    agent: str
    autonomy_level: str
    ai_generated: bool = True
    message: str
    citations: list[str] = []
    needs_approval: bool = False
    proposed_action: dict[str, Any] = {}
    escalation: bool = False


class BaseHospitalAgent:
    name: str = "base"
    autonomy_level: str = "L1"
    description: str = ""

    def agent_card(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "autonomy_level": self.autonomy_level,
            "protocol": "A2A JSON-RPC 2.0 (message/send)",
            "endpoint": f"/a2a/{self.name}",
            "agent_card": "/.well-known/agent-card.json",
        }

    def run(self, query: str, context: dict[str, Any]) -> AgentResponse:
        start = time.perf_counter()
        try:
            resp = self._execute(query, context)
            clean_msg, blocked = sanitize_output_no_diagnosis(resp.message)
            if blocked:
                SH_AGENT_GUARDRAIL_BLOCKS.labels(self.name, "diagnosis_output").inc()
                resp.message = clean_msg
            SH_AGENT_RUNS.labels(self.name, "blocked" if blocked else "ok").inc()
            return resp
        except Exception:
            SH_AGENT_RUNS.labels(self.name, "failed").inc()
            raise
        finally:
            SH_AGENT_DURATION_MS.labels(self.name).observe((time.perf_counter() - start) * 1000.0)

    def _execute(self, query: str, context: dict[str, Any]) -> AgentResponse:
        raise NotImplementedError

    def tool(self, tool_name: str, fn, *args, **kwargs):
        """Every tool call goes through the agent's allowlist (least privilege); blocked calls are counted."""
        try:
            assert_tool_allowed(self.name, tool_name)
        except ToolNotAllowedError:
            SH_AGENT_GUARDRAIL_BLOCKS.labels(self.name, "tool_not_allowed").inc()
            raise
        if os.getenv("AGENT_TOOLS_VIA_MCP", "1") == "1":
            arguments = dict(inspect.signature(fn).bind(*args, **kwargs).arguments)
            return call_mcp_tool(fn.__name__, arguments)  # MCP client -> smart-hospital-mcp server
        return fn(*args, **kwargs)


class AppointmentConciergeAgent(BaseHospitalAgent):
    name = "concierge"
    autonomy_level = "L3"
    description = "Books, reschedules, and cancels appointments and answers hospital FAQs."

    def _execute(self, query: str, context: dict[str, Any]) -> AgentResponse:
        passages = retrieve_kb_passages(query, category="faq")
        citations = [p["citation"] for p in passages]
        if any(w in query.lower() for w in ("visiting", "hours", "open", "policy")):
            kb_text = passages[0]["content"] if passages else "Outpatient clinics operate 08:00-20:00 Mon-Sat."
            llm_ans = call_azure_openai_if_configured(self.name, f"Answer hospital policy questions strictly using this context: {kb_text}", query)
            return AgentResponse(agent=self.name, autonomy_level=self.autonomy_level, message=llm_ans or kb_text, citations=citations)

        dept = "Dermatology" if "skin" in query.lower() or "derm" in query.lower() else "General Medicine"
        slots = self.tool("search_slots", search_slots_tool, dept)
        confirmed = bool(context.get("confirmed", False))
        patient_id = context.get("patient_id", "PAT-1001")
        if confirmed and slots:
            chosen = next((s for s in slots if s["slot_id"] == context.get("slot_id")), slots[0])
            booked = self.tool("book_appointment", book_appointment_tool,
                chosen["slot_id"],
                patient_id,
                confirmed=True,
                doctor_id=context.get("doctor_id"),
                department=dept,
                slot_time=context.get("slot_time"),
                auth_header=context.get("auth_header", ""),
            )
            return AgentResponse(
                agent=self.name,
                autonomy_level=self.autonomy_level,
                message=f"Confirmed and booked appointment {booked['appointment_id']} (slot {booked['slot_id']}) in {dept}.",
                proposed_action=booked,
                citations=citations,
            )
        slot_list = ", ".join(f"{s['slot_id']} ({s['slot_time']})" for s in slots[:2])
        return AgentResponse(
            agent=self.name,
            autonomy_level=self.autonomy_level,
            message=f"Available {dept} slots: {slot_list}. Please confirm which slot you want to book.",
            proposed_action={"candidate_slots": slots[:2]},
            citations=citations,
        )


class TriageAssistantAgent(BaseHospitalAgent):
    name = "triage"
    autonomy_level = "L1"
    description = "Suggests urgency and department from symptoms; never diagnoses."

    def _execute(self, query: str, context: dict[str, Any]) -> AgentResponse:
        passages = retrieve_kb_passages(query, category="triage")
        citations = [p["citation"] for p in passages]
        dept = "Dermatology" if "rash" in query.lower() or "skin" in query.lower() else "General Medicine"
        vitals = context.get("vitals", {}) or {}
        reasons = []
        if float(vitals.get("spo2", 100)) < 92:
            reasons.append(f"SpO2 {vitals['spo2']}%")
        if float(vitals.get("heart_rate", vitals.get("hr", 80))) > 120:
            reasons.append(f"heart rate {vitals.get('heart_rate', vitals.get('hr'))}")
        if float(vitals.get("temp_c", vitals.get("temperature", 37))) >= 39.5:
            reasons.append(f"temperature {vitals.get('temp_c', vitals.get('temperature'))}C")
        if float(vitals.get("systolic_bp", 120)) < 90:
            reasons.append(f"systolic BP {vitals['systolic_bp']}")
        urgency = "Urgent (" + ", ".join(reasons) + ")" if reasons else ("Routine" if vitals else "Routine/Priority (no vitals recorded)")
        return AgentResponse(
            agent=self.name,
            autonomy_level=self.autonomy_level,
            escalation=bool(reasons),
            message=(
                f"[AI-Generated Triage Suggestion] Suggested urgency: {urgency}; Suggested department: {dept}. "
                "Disclaimer: This is not a medical diagnosis; a clinician must evaluate the patient."
            ),
            citations=citations,
        )


class ClinicalDocumentationAgent(BaseHospitalAgent):
    name = "clinical_docs"
    autonomy_level = "L2"
    description = "Drafts encounter and discharge summaries from recorded data for doctor approval."

    def _execute(self, query: str, context: dict[str, Any]) -> AgentResponse:
        enc_id = context.get("encounter_id", "ENC-1001")
        record = self.tool("get_encounter", get_encounter_tool, enc_id, context.get("auth_header", ""))
        if record:
            vitals = ", ".join(f"{k}={v}" for k, v in record.get("vitals", {}).items()) or "not recorded"
            summary = (
                f"Presenting complaints: {record.get('complaints') or 'not recorded'}. Vitals: {vitals}. "
                f"Diagnosis (recorded by clinician): {record.get('diagnosis') or 'not recorded'}. "
                f"Plan: {record.get('plan') or 'not recorded'}. "
                f"Allergies: {', '.join(record.get('allergies', [])) or 'none recorded'}."
            )
            message = f"[AI-Generated Draft Summary] {summary} Source [{enc_id}]. Pending doctor approval."
        else:
            summary = ""
            message = (f"[AI-Generated Draft Summary] Source record [{enc_id}] could not be read with your access; "
                       "a draft needs the encounter record. Pending doctor approval.")
        return AgentResponse(
            agent=self.name,
            autonomy_level=self.autonomy_level,
            needs_approval=True,
            message=message,
            citations=[f"[{enc_id}]"],
            proposed_action={"action": "save_summary_draft", "encounter_id": enc_id, "summary": summary,
                             "source_found": bool(record)},
        )


class LabResultsAgent(BaseHospitalAgent):
    name = "lab_results"
    autonomy_level = "L2/L3"
    description = "Flags abnormal/critical lab results and drafts patient-friendly explanations for doctor release."

    def _execute(self, query: str, context: dict[str, Any]) -> AgentResponse:
        code = context.get("test_code", "K")
        if context.get("value") is None:
            return AgentResponse(
                agent=self.name,
                autonomy_level="L2",
                message=f"No result value supplied for {code}; enter the lab result first so it can be checked.",
                citations=["[kb-lab-guidance]"],
            )
        val = float(context["value"])
        res = self.tool("get_reference_range", check_lab_value_tool, code, val)
        if res.get("critical"):
            return AgentResponse(
                agent=self.name,
                autonomy_level="L3",
                needs_approval=True,
                escalation=True,
                message=f"[CRITICAL LAB ALERT] {res['test']} = {val} {res['unit']}. Doctor notified; patient explanation draft awaits doctor approval.",
                citations=[res["citation"]],
                proposed_action={"action": "release_explanation", "test_code": code, "value": val,
                                 "explanation": f"Your {res['test']} result needs prompt review; your doctor will contact you."},
            )
        return AgentResponse(
            agent=self.name,
            autonomy_level="L2",
            needs_approval=True,
            message=f"Draft lab explanation for {res.get('test', code)} = {val}. Pending doctor approval before release.",
            citations=[res.get("citation", "[kb-lab-guidance]")],
        )


class PharmacySafetyAgent(BaseHospitalAgent):
    name = "pharmacy_safety"
    autonomy_level = "L1"
    description = "Checks drug interactions, allergies, dose ranges, and stock with KB citations."

    def _execute(self, query: str, context: dict[str, Any]) -> AgentResponse:
        drugs = context.get("drug_ids", ["DRG-001"])
        allergies = context.get("allergies")
        allergy_source = "request"
        if allergies is None:
            record = self.tool("get_allergies", get_encounter_tool, context.get("encounter_id", ""), context.get("auth_header", ""))
            allergies = record.get("allergies", []) if record else []
            allergy_source = "emr-service" if record else "none recorded"
        res = self.tool("check_interactions", check_pharmacy_safety_tool, drugs, allergies)
        msg = "; ".join(res["warnings"]) if res["warnings"] else "No interaction or allergy conflicts detected."
        return AgentResponse(
            agent=self.name,
            autonomy_level=self.autonomy_level,
            needs_approval=bool(res["warnings"]),
            message=f"[AI-Generated Pharmacy Check] {msg}",
            citations=["[kb-drug-interactions]"] if res["warnings"] else [],
            proposed_action={"action": "hold_prescription" if res["warnings"] else "none", "safe": res["safe"],
                             "warnings": res["warnings"], "allergy_source": allergy_source},
        )


class BillingInsuranceAgent(BaseHospitalAgent):
    name = "billing_insurance"
    autonomy_level = "L2"
    description = "Pre-checks insurance claims and explains bills in plain language (supports Foundry Agent Service)."

    def _execute(self, query: str, context: dict[str, Any]) -> AgentResponse:
        passages = retrieve_kb_passages(query, category="billing")
        missing = []
        if not context.get("has_discharge_summary", True):
            missing.append("approved_discharge_summary")
        if not context.get("policy_number"):
            missing.append("policy_number")

        foundry_id = os.getenv("FOUNDRY_AGENT_ID", "")
        if foundry_id and not missing and "explain" in query.lower():
            llm_note = call_azure_openai_if_configured(self.name, f"Explain this hospital invoice concisely using KB: {passages}", query)
            if llm_note:
                return AgentResponse(
                    agent=self.name,
                    autonomy_level=self.autonomy_level,
                    needs_approval=True,
                    message=llm_note,
                    citations=[p["citation"] for p in passages],
                    proposed_action={"missing_items": missing, "hosted_mode": "foundry"},
                )

        msg = f"Claim pre-check missing items: {', '.join(missing)}" if missing else "Claim pre-check passed; ready for officer approval."
        return AgentResponse(
            agent=self.name,
            autonomy_level=self.autonomy_level,
            needs_approval=True,
            message=msg,
            citations=[p["citation"] for p in passages],
            proposed_action={"missing_items": missing},
        )


class OperationsAgent(BaseHospitalAgent):
    name = "operations"
    autonomy_level = "L1"
    description = "Produces daily operations brief, occupancy, wait times, and surge warnings."

    def _execute(self, query: str, context: dict[str, Any]) -> AgentResponse:
        occ = context.get("bed_occupancy")
        source = context.get("occupancy_source", "request")
        if occ is None:
            live = self.tool("get_occupancy", bed_occupancy_tool, context.get("auth_header", ""))
            occ, source = (live["occupancy"], "bed-ward-service") if live else (0.0, "unavailable")
        wait_min = context.get("opd_wait_min")
        wait_txt = f"{wait_min}m" if wait_min is not None else "not measured"
        surge = ("SURGE WARNING: High occupancy & OPD wait." if occ >= 0.8 or (wait_min or 0) >= 25
                 else "Operations nominal.")
        return AgentResponse(
            agent=self.name,
            autonomy_level=self.autonomy_level,
            message=(f"[Operations Brief] Bed occupancy={occ*100:.0f}% (sh.beds.occupancy_ratio, source: {source}), "
                     f"OPD wait={wait_txt} (sh.opd.wait_ms). {surge}"),
            citations=["metric:sh.beds.occupancy_ratio", "metric:sh.opd.wait_ms"],
        )


AGENTS: dict[str, BaseHospitalAgent] = {
    "concierge": AppointmentConciergeAgent(),
    "triage": TriageAssistantAgent(),
    "clinical_docs": ClinicalDocumentationAgent(),
    "lab_results": LabResultsAgent(),
    "pharmacy_safety": PharmacySafetyAgent(),
    "billing_insurance": BillingInsuranceAgent(),
    "operations": OperationsAgent(),
}
