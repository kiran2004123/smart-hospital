"""Acceptance Tests T1-T9 (Section 10.2) across all microservices and event bus."""
from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from fastapi.testclient import TestClient

from common.auth import create_access_token
from common.events import consume_idempotently, event_bus


def _auth(role: str, user_id: str = "tester", patient_id: str | None = None) -> dict[str, str]:
    tok = create_access_token(user_id=user_id, role=role, patient_id=patient_id)
    return {"Authorization": f"Bearer {tok}"}


def test_t1_concurrent_booking_no_double_booking():
    from services.appointment.app.main import app

    client = TestClient(app)
    headers = _auth("receptionist", "rec1")
    payload = {
        "patient_id": "PAT-1001",
        "doctor_id": f"D-{uuid.uuid4().hex[:4]}",
        "department": "Dermatology",
        "slot_time": "2026-12-20T10:00:00Z",
        "channel": "portal",
    }

    def _book(_i: int):
        return client.post("/v1/appointments", json=payload, headers=headers).status_code

    with ThreadPoolExecutor(max_workers=10) as pool:
        statuses = list(pool.map(_book, range(20)))

    assert statuses.count(201) == 1
    assert statuses.count(409) == 19


def test_t2_patient_cannot_read_another_patient_record():
    from services.patient.app.main import app

    client = TestClient(app)
    pat1_headers = _auth("patient", "patient1", patient_id="PAT-1001")
    # Allowed own record
    assert client.get("/v1/patients/PAT-1001", headers=pat1_headers).status_code == 200
    # Forbidden another patient's record
    resp = client.get("/v1/patients/PAT-1002", headers=pat1_headers)
    assert resp.status_code == 403
    assert resp.json()["error_code"] == "AUTH_FORBIDDEN"


def test_t3_and_t5_idempotency_and_dead_letter_queue():
    from services.notification.app.main import NotificationModel, SessionLocal, app

    env = {
        "event_id": "evt-dup-test-1",
        "event_type": "AppointmentBooked",
        "event_version": 1,
        "occurred_at": "2026-12-17T09:00:00Z",
        "producer": "appointment-service",
        "correlation_id": "c-dup-1",
        "traceparent": "00-11111111111111111111111111111111-2222222222222222-01",
        "patient_ref": "p_abc1234567",
        "data": {"slot": "2026-12-20T11:00:00Z"},
    }
    event_bus.published.append(env)
    for fn in event_bus.subscribers.get("AppointmentBooked", []):
        fn(env)
        fn(env)  # duplicate delivery

    with SessionLocal() as db:
        count = db.query(NotificationModel).filter(NotificationModel.event_id == "evt-dup-test-1").count()
        assert count == 1

        # T5: Malformed event -> DLQ
        dlq_before = len(event_bus.dead_letter_queue)
        ok = consume_idempotently(db, {"bad": "envelope"}, "notification-service", app.state.logger, lambda _e: None)
        assert ok is False
        assert len(event_bus.dead_letter_queue) == dlq_before + 1


def test_t4_critical_lab_value_triggers_event():
    from services.lab.app.main import app

    client = TestClient(app)
    before = len([e for e in event_bus.published if e["event_type"] == "CriticalLabValueDetected"])
    resp = client.post(
        "/v1/lab/orders/LABORD-999/results",
        json={"test_code": "K", "value": 6.8, "patient_id": "PAT-1001"},
        headers=_auth("lab_technician", "lab1"),
    )
    assert resp.status_code == 201
    assert resp.json()["critical"] is True
    after = len([e for e in event_bus.published if e["event_type"] == "CriticalLabValueDetected"])
    assert after == before + 1


def test_t6_pharmacy_allergy_conflict_and_t7_claim_precheck():
    from agents.mcp_servers.hospital_mcp import check_pharmacy_safety_tool
    from services.billing.app.main import app as billing_app

    safety = check_pharmacy_safety_tool(["DRG-001"], ["penicillin"])
    assert safety["safe"] is False
    assert any("ALLERGY CONFLICT" in w for w in safety["warnings"])

    bclient = TestClient(billing_app)
    bheaders = _auth("billing_officer", "bill1")
    inv = bclient.post("/v1/invoices", json={"patient_id": "PAT-1001"}, headers=bheaders).json()
    pre = bclient.post(
        "/v1/claims/precheck",
        json={"invoice_id": inv["invoice_id"], "policy_number": None, "has_discharge_summary": False},
        headers=bheaders,
    ).json()
    assert pre["ready_for_submission"] is False
    assert "policy_number" in pre["missing_items"]
    assert "approved_discharge_summary" in pre["missing_items"]


def test_t9_telemetry_privacy_no_pii():
    from common.logging import pseudonymise_patient_id

    ref = pseudonymise_patient_id("PAT-1001")
    assert ref.startswith("p_")
    assert "PAT-1001" not in ref
    assert "Aarav" not in ref


def test_section_4_1_emr_amendment_bed_update_and_notification_lookup():
    from services.emr.app.main import app as emr_app
    from services.bed_ward.app.main import app as bed_app
    from services.notification.app.main import app as not_app

    emr_c = TestClient(emr_app)
    doc_h = _auth("doctor", "doctor1")
    enc = emr_c.post("/v1/encounters", json={"patient_id": "PAT-1001", "doctor_id": "D-17", "complaints": "Rash"}, headers=doc_h).json()
    amend = emr_c.put(f"/v1/encounters/{enc['encounter_id']}", json={"diagnosis": "Contact dermatitis", "plan": "Topical cream"}, headers=doc_h)
    assert amend.status_code == 200
    assert amend.json()["amendments"] == 2

    bed_c = TestClient(bed_app)
    nurse_h = _auth("nurse", "nurse1")
    b_upd = bed_c.put("/v1/beds/WARD-A-B5", json={"status": "maintenance"}, headers=nurse_h)
    assert b_upd.status_code == 200
    assert b_upd.json()["status"] == "maintenance"

    not_c = TestClient(not_app)
    rec_h = _auth("receptionist", "rec1")
    n_res = not_c.post("/v1/notifications", json={"patient_id": "PAT-1001", "message": "Reminder"}, headers=rec_h).json()
    n_get = not_c.get(f"/v1/notifications/{n_res['notification_id']}", headers=rec_h)
    assert n_get.status_code == 200
    assert n_get.json()["notification_id"] == n_res["notification_id"]
