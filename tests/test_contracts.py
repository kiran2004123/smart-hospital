"""Consumer-driven API & Event Contract Tests (Phase 9 / Section 10.1)."""
from __future__ import annotations

import re
from fastapi.testclient import TestClient

from common.events import build_event_envelope


def test_all_microservices_expose_openapi_health_ready_metrics():
    from services.identity.app.main import app as id_app
    from services.patient.app.main import app as pat_app
    from services.doctor_staff.app.main import app as doc_app
    from services.appointment.app.main import app as apt_app
    from services.emr.app.main import app as emr_app
    from services.lab.app.main import app as lab_app
    from services.pharmacy.app.main import app as pha_app
    from services.billing.app.main import app as bil_app
    from services.bed_ward.app.main import app as bed_app
    from services.notification.app.main import app as not_app
    from agents.orchestrator.app.main import app as orc_app

    for svc_app in (id_app, pat_app, doc_app, apt_app, emr_app, lab_app, pha_app, bil_app, bed_app, not_app, orc_app):
        client = TestClient(svc_app)
        assert client.get("/health").status_code == 200
        assert client.get("/ready").status_code == 200
        assert client.get("/metrics").status_code == 200
        spec = client.get("/openapi.json")
        assert spec.status_code == 200
        assert "paths" in spec.json()


def test_event_envelope_contract_and_no_pii():
    required = {
        "event_id",
        "event_type",
        "event_version",
        "occurred_at",
        "producer",
        "correlation_id",
        "traceparent",
        "patient_ref",
        "data",
    }
    for etype, data in [
        ("AppointmentBooked", {"appointment_id": "A-1", "doctor_id": "D-17", "slot": "2026-12-18T10:30"}),
        ("LabResultReady", {"order_id": "ORD-1", "result_ref": "RES-1", "abnormal": False}),
        ("CriticalLabValueDetected", {"order_id": "ORD-1", "test": "K", "value": 6.8}),
        ("PrescriptionIssued", {"prescription_id": "PRX-1", "items": []}),
        ("MedicationDispensed", {"prescription_id": "PRX-1", "items": []}),
        ("PatientAdmitted", {"admission_id": "ADM-1", "bed_id": "WARD-A-B1"}),
        ("PatientDischarged", {"admission_id": "ADM-1", "bed_id": "WARD-A-B1"}),
        ("InvoiceGenerated", {"invoice_id": "INV-1", "amount": 250.0}),
    ]:
        env = build_event_envelope(event_type=etype, producer="contract-test", patient_id="PAT-1001", data=data)
        assert required.issubset(env.keys())
        assert env["event_version"] == 1
        assert env["patient_ref"].startswith("p_")
        assert "PAT-1001" not in str(env)
        assert re.match(r"^00-[0-9a-f]{32}-[0-9a-f]{16}-01$", env["traceparent"])
