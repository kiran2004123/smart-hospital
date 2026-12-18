"""Curated MCP Server exposing hospital tools backed by real microservices and role/confirmation checks."""
from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import functools
import os
from typing import Any

import httpx
from mcp.types import ToolAnnotations

from common.logging import correlation_id_ctx, trace_id_ctx
from common.service_client import call_service
from data.seed_synthetic import DRUGS, LAB_TESTS

try:  # mcp >= 2 (MCPServer); fall back to the 1.x FastMCP name
    from mcp.server.mcpserver import MCPServer as _MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
except ImportError:  # pragma: no cover - mcp 1.x
    from mcp.server.fastmcp import FastMCP as _MCPServer
    from mcp.server.fastmcp.exceptions import ToolError

mcp = _MCPServer(
    "smart-hospital-mcp",
    instructions="Curated hospital tools. Read tools are side-effect free; write tools need confirmation or prior human approval.",
)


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


def get_encounter_tool(encounter_id: str, auth_header: str = "") -> dict[str, Any] | None:
    """Read an encounter from emr-service with the caller's own token (the service enforces role and patient scope)."""
    if not auth_header or not encounter_id:
        return None
    r = call_service("emr", "GET", f"/v1/encounters/{encounter_id}", auth_header=auth_header)
    return r.json() if r.status_code == 200 else None


def bed_occupancy_tool(auth_header: str = "") -> dict[str, Any] | None:
    """Live bed occupancy from bed-ward-service."""
    if not auth_header:
        return None
    r = call_service("bed", "GET", "/v1/beds", auth_header=auth_header)
    if r.status_code != 200:
        return None
    beds = r.json()
    occupied = sum(1 for b in beds if b["status"] == "occupied")
    return {"total": len(beds), "occupied": occupied, "occupancy": (occupied / len(beds)) if beds else 0.0,
            "source": "bed-ward-service"}


def low_stock_tool(auth_header: str = "") -> dict[str, Any] | None:
    """Drugs at or below their reorder level, from pharmacy-service."""
    if not auth_header:
        return None
    r = call_service("pharmacy", "GET", "/v1/stock", auth_header=auth_header)
    if r.status_code != 200:
        return None
    low = [d["drug_id"] for d in r.json() if d["stock"] <= d["reorder_level"]]
    return {"low_stock_items": low, "source": "pharmacy-service"}


def save_summary_tool(encounter_id: str, summary: str, auth_header: str) -> dict[str, Any]:
    """Write a doctor-approved summary to the EMR (only called after approval)."""
    r = call_service("emr", "POST", f"/v1/encounters/{encounter_id}/summary",
                     auth_header=auth_header, json={"summary": summary})
    if r.status_code >= 400:
        raise ValueError(f"emr-service refused the summary: HTTP {r.status_code}")
    return r.json()


def send_notification_tool(patient_id: str, message: str, template: str, auth_header: str, channel: str = "sms") -> dict[str, Any]:
    """Send a patient message through notification-service (only called after approval)."""
    r = call_service("notification", "POST", "/v1/notifications", auth_header=auth_header,
                     json={"patient_id": patient_id, "channel": channel, "template": template, "message": message})
    if r.status_code >= 400:
        raise ValueError(f"notification-service refused the message: HTTP {r.status_code}")
    return r.json()


# ------------------------------------------------------------------ MCP registration
READ_ONLY_TOOLS = [search_slots_tool, check_pharmacy_safety_tool, check_lab_value_tool, get_encounter_tool,
                   bed_occupancy_tool, low_stock_tool]
WRITE_TOOLS = [book_appointment_tool, save_summary_tool, send_notification_tool]


def _as_mcp_tool(fn):
    """Business errors (slot not free, service refused) reach the MCP client as a readable tool error."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (ValueError, PermissionError) as exc:
            raise ToolError(str(exc)) from exc
    return wrapper


for _fn in READ_ONLY_TOOLS:
    mcp.tool(name=_fn.__name__, annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))(_as_mcp_tool(_fn))
for _fn in WRITE_TOOLS:
    mcp.tool(name=_fn.__name__, annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False))(_as_mcp_tool(_fn))


def call_mcp_tool(tool_name: str, arguments: dict[str, Any]) -> Any:
    """Call a tool through the MCP protocol (MCP client session -> MCP server), as the agents do."""
    from mcp import Client

    async def _run():
        async with Client(mcp) as client:
            return await client.call_tool(tool_name, arguments)

    try:
        asyncio.get_running_loop()
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:  # already inside an event loop
            result = pool.submit(contextvars.copy_context().run, asyncio.run, _run()).result()
    except RuntimeError:
        result = asyncio.run(_run())
    if result.is_error:
        raise ValueError(" ".join(getattr(c, "text", "") for c in result.content) or f"MCP tool {tool_name} failed")
    sc = result.structured_content
    return sc["result"] if isinstance(sc, dict) and set(sc) == {"result"} else sc


@mcp.custom_route("/health", methods=["GET"])
async def health(_request):  # container health check
    from starlette.responses import JSONResponse
    return JSONResponse({"status": "ok", "service": "hospital-mcp", "tools": len(READ_ONLY_TOOLS) + len(WRITE_TOOLS)})


if __name__ == "__main__":  # standalone MCP server: streamable HTTP on :8030/mcp (internal network only)
    import uvicorn

    uvicorn.run(mcp.streamable_http_app(host="0.0.0.0"), host="0.0.0.0", port=int(os.getenv("PORT", "8030")))
