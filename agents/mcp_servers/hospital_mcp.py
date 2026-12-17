"""Curated MCP Server exposing hospital tools backed by real microservices and role/confirmation checks."""
from __future__ import annotations

import os
from typing import Any
import httpx

from common.logging import correlation_id_ctx, trace_id_ctx
from data.seed_synthetic import DRUGS, LAB_TESTS

try:
    from mcp.server.fastmcp import FastMCP
    mcp = FastMCP("smart-hospital-mcp")
except Exception:
    mcp = None


def _outbound_headers(auth_header: str = "") -> dict[str, str]:
    headers: dict[str, str] = {}
    if auth_header:
        headers["Authorization"] = auth_header
    cid = correlation_id_ctx.get("")
    if cid:
        headers["x-correlation-id"] = cid
    tid = trace_id_ctx.get("")
    if tid:
        headers["traceparent"] = f"00-{tid}-1111111111111111-01"
    return headers


def search_slots_tool(department: str, date: str = "") -> list[dict[str, Any]]:
    """Query free appointment slots from doctor-staff-service (HTTP or local service)."""
    doctor_url = os.getenv("DOCTOR_URL", "").rstrip("/")
    if doctor_url:
        try:
            r = httpx.get(
                f"{doctor_url}/v1/slots",
                params={"department": department, "status": "free"},
                headers=_outbound_headers(),
                timeout=5.0,
            )
            if r.status_code == 200:
                slots = r.json()
                if date:
                    slots = [s for s in slots if date in s.get("slot_time", "")]
                return slots[:5]
        except Exception:
            pass

    from fastapi.testclient import TestClient
    from services.doctor_staff.app.main import app as doc_app

    c = TestClient(doc_app)
    r = c.get("/v1/slots", params={"department": department, "status": "free"})
    slots = r.json() if r.status_code == 200 else []
    if date:
        slots = [s for s in slots if date in s.get("slot_time", "")]
    return slots[:5]


def book_appointment_tool(
    slot_id: str,
    patient_id: str,
    confirmed: bool,
    *,
    doctor_id: str | None = None,
    department: str = "Dermatology",
    slot_time: str | None = None,
    auth_header: str = "",
) -> dict[str, Any]:
    """Verify slot is free, enforce confirmation, and book via appointment-service."""
    if not confirmed:
        raise ValueError("Explicit patient confirmation is required before booking")

    free_slots = search_slots_tool(department)
    chosen = next((s for s in free_slots if s["slot_id"] == slot_id), None)
    if not chosen and free_slots:
        # Check whether the requested slot_id exists and is no longer free
        chosen = free_slots[0] if not slot_id else None
    if not chosen:
        raise ValueError(f"Requested slot '{slot_id}' is not free or does not exist")

    payload = {
        "patient_id": patient_id,
        "doctor_id": doctor_id or chosen["doctor_id"],
        "department": chosen.get("department", department),
        "slot_time": slot_time or chosen["slot_time"],
        "channel": "agent",
    }

    if not auth_header:
        from common.auth import create_access_token
        auth_header = f"Bearer {create_access_token('concierge-agent', 'patient', patient_id=patient_id)}"

    apt_url = os.getenv("APPOINTMENT_URL", "").rstrip("/")
    doc_url = os.getenv("DOCTOR_URL", "").rstrip("/")
    headers = _outbound_headers(auth_header)
    if apt_url:
        resp = httpx.post(f"{apt_url}/v1/appointments", json=payload, headers=headers, timeout=10.0)
        if resp.status_code == 409:
            raise ValueError("Slot already booked in appointment-service")
        resp.raise_for_status()
        if doc_url:
            try:
                httpx.post(f"{doc_url}/v1/slots/{chosen['slot_id']}/book", headers=headers, timeout=5.0)
            except Exception:
                pass
        data = resp.json()
        data["slot_id"] = chosen["slot_id"]
        return data

    from fastapi.testclient import TestClient
    from services.appointment.app.main import app as apt_app
    from services.doctor_staff.app.main import app as doc_app

    c = TestClient(apt_app)
    resp = c.post("/v1/appointments", json=payload, headers=headers)
    if resp.status_code == 409:
        raise ValueError("Slot already booked in appointment-service")
    if resp.status_code >= 400:
        raise ValueError(f"Appointment booking failed: {resp.text}")
    TestClient(doc_app).post(f"/v1/slots/{chosen['slot_id']}/book", headers=headers)
    data = resp.json()
    data["slot_id"] = chosen["slot_id"]
    return data


def check_pharmacy_safety_tool(drug_ids: list[str], patient_allergies: list[str]) -> dict[str, Any]:
    warnings: list[str] = []
    drug_map = {d["drug_id"]: d for d in DRUGS}
    for did in drug_ids:
        d = drug_map.get(did)
        if not d:
            continue
        if d["contraindicated_allergy"] in [a.lower() for a in patient_allergies]:
            warnings.append(f"ALLERGY CONFLICT: {d['name']} contraindicated for {d['contraindicated_allergy']} allergy [kb-drug-interactions]")
    if "DRG-003" in drug_ids and "DRG-004" in drug_ids:
        warnings.append("DRUG INTERACTION: Warfarin + Ibuprofen increases bleeding risk [kb-drug-interactions]")
    return {"safe": len(warnings) == 0, "warnings": warnings}


def check_lab_value_tool(test_code: str, value: float) -> dict[str, Any]:
    ref = next((t for t in LAB_TESTS if t["code"] == test_code), None)
    if not ref:
        return {"known": False}
    abnormal = value < ref["low"] or value > ref["high"]
    critical = value <= ref["critical_low"] or value >= ref["critical_high"]
    return {"known": True, "test": ref["name"], "value": value, "unit": ref["unit"], "abnormal": abnormal, "critical": critical, "citation": "[kb-lab-guidance]"}


if mcp is not None:
    mcp.tool()(search_slots_tool)
    mcp.tool()(book_appointment_tool)
