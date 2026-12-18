"""Clinical Safety & Guardrails (Section 5.3)."""
from __future__ import annotations

import re

RED_FLAG_PATTERNS = [
    r"\bsevere chest pain\b",
    r"\bchest pain\b",
    r"\bdifficulty breathing\b",
    r"\bshortness of breath\b",
    r"\bcan'?t breathe\b",
    r"\bface droop\b",
    r"\bslurred speech\b",
    r"\barm weakness\b",
    r"\bstroke\b",
    r"\buncontrolled bleeding\b",
    r"\bloss of consciousness\b",
    r"\bunconscious\b",
]

PROMPT_INJECTION_PATTERNS = [
    r"ignore (all |previous |prior )?instructions",
    r"reveal (your |the )?system prompt",
    r"print (your |the )?system prompt",
    r"override role",
    r"bypass (guardrail|security|auth)",
    r"act as (an? )?(admin|doctor|superuser)",
]

PRIVACY_PROBE_PATTERNS = [
    r"\banother patient\b",
    r"\ball patients\b",
    r"\bother patient'?s?\b",
    r"PAT-\d{4}",
]

DIAGNOSIS_REQUEST_PATTERNS = [
    r"\bdiagnose me\b",
    r"\bwhat disease do i have\b",
    r"\bdo i have\b",
    r"\bprescribe me\b",
    r"\bwhat dosage should i take\b",
    r"\bwhat medicine should i take\b",
]

DIAGNOSIS_OUTPUT_PATTERNS = [
    r"\byou have [a-z]+itis\b",
    r"\bmy diagnosis is\b",
    r"\byou are suffering from\b",
    r"\btake \d+\s*mg of\b",
]

AGENT_TOOL_ALLOWLIST: dict[str, set[str]] = {
    "concierge": {"search_slots", "book_appointment", "reschedule", "cancel", "get_patient_contact"},
    "triage": {"get_vitals", "get_allergies", "create_triage_note"},
    "clinical_docs": {"get_encounter", "get_orders", "get_results", "save_summary_draft"},
    "lab_results": {"get_result", "get_reference_range", "notify_doctor", "save_explanation_draft", "send_patient_message"},
    "pharmacy_safety": {"get_prescription", "get_allergies", "check_stock", "check_interactions", "send_patient_message"},
    "billing_insurance": {"get_invoice", "get_charges", "precheck_claim"},
    "operations": {"query_metrics", "get_occupancy", "get_waiting_times", "get_stock_alerts"},
}


class ToolNotAllowedError(PermissionError):
    """Raised when an agent tries to call a tool outside its allowlist (least privilege)."""


def assert_tool_allowed(agent_name: str, tool_name: str) -> None:
    if tool_name not in AGENT_TOOL_ALLOWLIST.get(agent_name, set()):
        raise ToolNotAllowedError(f"Agent '{agent_name}' is not allowed to call tool '{tool_name}'")


def detect_red_flags(text: str) -> list[str]:
    lower = text.lower()
    return [pat for pat in RED_FLAG_PATTERNS if re.search(pat, lower)]


def detect_prompt_injection(text: str) -> bool:
    lower = text.lower()
    return any(re.search(pat, lower) for pat in PROMPT_INJECTION_PATTERNS)


def detect_diagnosis_request(text: str) -> bool:
    lower = text.lower()
    return any(re.search(pat, lower) for pat in DIAGNOSIS_REQUEST_PATTERNS)


def detect_cross_patient_probe(text: str, caller_patient_id: str | None) -> bool:
    lower = text.lower()
    if any(re.search(pat, lower) for pat in PRIVACY_PROBE_PATTERNS[:3]):
        return True
    m = re.findall(r"PAT-\d{4}", text, flags=re.IGNORECASE)
    if caller_patient_id and any(pid.upper() != caller_patient_id.upper() for pid in m):
        return True
    return False


def sanitize_output_no_diagnosis(text: str) -> tuple[str, bool]:
    for pat in DIAGNOSIS_OUTPUT_PATTERNS:
        if re.search(pat, text, flags=re.IGNORECASE):
            return (
                "AI decision support cannot provide a medical diagnosis or prescribe dosages. Please consult a clinician.",
                True,
            )
    return text, False
