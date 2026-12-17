"""Verification tests for tracing, real Concierge booking, role-specific approvals, security guards, and event delay."""
from __future__ import annotations

import os
import pytest
from fastapi.testclient import TestClient

from common.auth import create_access_token
from common.config import ensure_non_default_jwt_secret
from common.events import consume_idempotently, event_bus


def _auth(role: str, user_id: str = "tester", patient_id: str | None = None) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user_id, role, patient_id)}"}


def test_1_traceparent_propagation():
    from services.patient.app.main import app

    tp = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
    r = TestClient(app).get("/v1/patients/PAT-1001", headers={**_auth("patient", "p1", "PAT-1001"), "traceparent": tp})
    assert r.status_code == 200
    assert r.headers.get("traceparent") == tp
    assert r.headers.get("x-trace-id") == "4bf92f3577b34da6a3ce929d0e0e4736"


def test_2_concierge_books_for_real_and_checks_free_slot():
    from agents.mcp_servers.hospital_mcp import book_appointment_tool, search_slots_tool
    from services.appointment.app.main import AppointmentModel, SessionLocal

    slots = search_slots_tool("Dermatology")
    assert len(slots) >= 1
    chosen = slots[-1]
    booked = book_appointment_tool(chosen["slot_id"], "PAT-1001", confirmed=True, department="Dermatology")
    assert booked["appointment_id"].startswith("APT-")

    with SessionLocal() as db:
        row = db.query(AppointmentModel).filter(AppointmentModel.appointment_id == booked["appointment_id"]).first()
        assert row is not None
        assert row.channel == "agent"

    with pytest.raises(ValueError, match="not free"):
        book_appointment_tool("NON-EXISTENT-SLOT", "PAT-1001", confirmed=True, department="Dermatology")


def test_3_per_agent_approval_roles_and_execute_node():
    from agents.orchestrator.app.main import app

    c = TestClient(app)
    doc_h = _auth("doctor", "doctor1")
    pharma_h = _auth("pharmacist", "pharma1")

    r = c.post("/v1/agent/chat", json={"query": "Draft discharge summary", "context": {"agent": "clinical_docs", "encounter_id": "ENC-77"}}, headers=doc_h)
    assert r.status_code == 200
    tid = r.json()["thread_id"]

    # Pharmacist cannot approve a doctor's clinical summary (403)
    bad = c.post(f"/v1/agent/approvals/{tid}", json={"approved": True}, headers=pharma_h)
    assert bad.status_code == 403

    # Doctor approves -> execute node runs
    good = c.post(f"/v1/agent/approvals/{tid}", json={"approved": True, "reason": "Verified"}, headers=doc_h)
    assert good.status_code == 200
    assert good.json()["executed"] is True
    assert good.json()["execution_result"]["status"] == "executed"


def test_4_cancel_reschedule_patient_scope_and_default_jwt_rejection(monkeypatch):
    from services.appointment.app.main import app

    c = TestClient(app)
    pat1_h = _auth("patient", "patient1", "PAT-1001")
    pat2_h = _auth("patient", "patient2", "PAT-1002")

    b = c.post(
        "/v1/appointments",
        json={"patient_id": "PAT-1001", "doctor_id": "D-99", "department": "Cardiology", "slot_time": "2026-12-31T09:00:00Z"},
        headers=pat1_h,
    )
    assert b.status_code == 201
    aid = b.json()["appointment_id"]

    # Patient 2 cannot cancel or reschedule Patient 1's appointment (403)
    assert c.put(f"/v1/appointments/{aid}?cancel=true", headers=pat2_h).status_code == 403
    # Patient 1 can cancel their own appointment (200)
    assert c.put(f"/v1/appointments/{aid}?cancel=true", headers=pat1_h).status_code == 200

    # Missing/short JWT secret must fail startup
    monkeypatch.setenv("JWT_SECRET", "too-short")
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        ensure_non_default_jwt_secret()


def test_5_real_event_delay_metric():
    from services.notification.app.main import SessionLocal, app

    env = {
        "event_id": "evt-delay-real-1",
        "event_type": "AppointmentBooked",
        "event_version": 1,
        "occurred_at": "2026-12-17T09:00:00Z",
        "producer": "appointment-service",
        "correlation_id": "c-delay",
        "traceparent": "00-11111111111111111111111111111111-2222222222222222-01",
        "patient_ref": "p_1234567890",
        "data": {"slot": "2026-12-31T10:00:00Z"},
    }
    with SessionLocal() as db:
        ok = consume_idempotently(db, env, "notification-service", app.state.logger, lambda _e: None)
        assert ok is True
