"""Durable events, resilience, approval execution against real services, agents on real data, alert receiver."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from common.auth import create_access_token
from common.errors import PlatformError


def _auth(role: str, user_id: str = "tester", patient_id: str | None = None) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user_id, role, patient_id)}"}


# ---------------------------------------------------------------- events
def test_event_retried_then_dead_lettered(monkeypatch):
    from common import events

    monkeypatch.setattr(events, "RETRY_BASE_DELAY_S", 0.0)
    bus = events.InMemoryEventBus()
    attempts: list[int] = []

    def failing(env):
        attempts.append(env["_delivery_count"])
        raise RuntimeError("handler down")

    bus.subscribe("ProbeEvent", failing)
    assert bus.publish({"event_id": "probe-1", "event_type": "ProbeEvent"}, "test") is True
    assert attempts == [1, 2, 3]
    assert bus.dead_letter_queue[-1]["envelope"]["event_id"] == "probe-1"


def test_event_recovers_on_retry(monkeypatch):
    from common import events

    monkeypatch.setattr(events, "RETRY_BASE_DELAY_S", 0.0)
    bus = events.InMemoryEventBus()
    seen: list[int] = []

    def flaky(env):
        seen.append(env["_delivery_count"])
        if env["_delivery_count"] < 2:
            raise ConnectionError("transient")

    bus.subscribe("FlakyEvent", flaky)
    bus.publish({"event_id": "flaky-1", "event_type": "FlakyEvent"}, "test")
    assert seen == [1, 2] and not bus.dead_letter_queue


def test_outbox_row_stays_pending_while_broker_down(monkeypatch):
    from common.events import InMemoryEventBus, enqueue_outbox, relay_outbox
    from common.db import OutboxEvent
    from services.billing.app.main import SessionLocal

    class DownBus(InMemoryEventBus):
        def publish(self, envelope, service_name):
            return False

    with SessionLocal() as db:
        enqueue_outbox(db, event_type="InvoiceGenerated", producer="billing-service", patient_id="PAT-1001", data={"invoice_id": "INV-T"})
        db.commit()
        assert relay_outbox(db, "billing-service", DownBus()) == 0
        assert db.query(OutboxEvent).filter(OutboxEvent.status == "pending").count() >= 1
        assert relay_outbox(db, "billing-service") >= 1  # broker back: published and marked sent
        assert db.query(OutboxEvent).filter(OutboxEvent.status == "pending").count() == 0


# ---------------------------------------------------------------- resilience
def test_service_client_retries_then_opens_circuit(monkeypatch):
    from common import service_client

    monkeypatch.setenv("LAB_URL", "http://127.0.0.1:1")  # nothing listens here
    breaker = service_client.BREAKERS["lab"]
    breaker.failures, breaker.opened_at = 0, None
    for _ in range(2):  # 2 calls x 3 attempts = 6 failures > threshold 5
        with pytest.raises(PlatformError) as exc:
            service_client.call_service("lab", "GET", "/v1/lab/orders", timeout=0.5, base_delay_s=0.0)
        assert exc.value.status_code in (503, 504)
    with pytest.raises(PlatformError, match="Circuit breaker open"):
        service_client.call_service("lab", "GET", "/v1/lab/orders")
    breaker.failures, breaker.opened_at = 0, None


# ---------------------------------------------------------------- approval executes the real action
def test_approved_summary_is_written_to_emr():
    from agents.orchestrator.app.main import app as orc_app
    from services.emr.app.main import app as emr_app

    doc_h = _auth("doctor", "D-17")
    emr = TestClient(emr_app)
    enc = emr.post("/v1/encounters", json={"patient_id": "PAT-1001", "doctor_id": "D-17", "complaints": "Skin rash",
                                           "diagnosis": "Contact dermatitis", "plan": "Topical cream",
                                           "allergies": ["penicillin"]}, headers=doc_h).json()
    orc = TestClient(orc_app)
    r = orc.post("/v1/agent/chat", json={"query": "Draft discharge summary",
                                         "context": {"agent": "clinical_docs", "encounter_id": enc["encounter_id"], "patient_id": "PAT-1001"}},
                 headers=doc_h).json()
    assert "Contact dermatitis" in r["response"]["message"]  # drafted from the real record
    done = orc.post(f"/v1/agent/approvals/{r['thread_id']}", json={"approved": True}, headers=doc_h).json()
    assert done["executed"] is True and done["execution_result"]["service_result"]["saved"] is True

    record = emr.get(f"/v1/encounters/{enc['encounter_id']}", headers=doc_h).json()
    assert record["notes_history"][-1]["type"] == "approved_summary"
    assert record["notes_history"][-1]["author"] == "D-17"


def test_rejected_action_is_not_executed():
    from agents.orchestrator.app.main import app as orc_app

    doc_h = _auth("doctor", "D-18")
    orc = TestClient(orc_app)
    r = orc.post("/v1/agent/chat", json={"query": "Draft discharge summary", "context": {"agent": "clinical_docs", "encounter_id": "ENC-NONE"}}, headers=doc_h).json()
    done = orc.post(f"/v1/agent/approvals/{r['thread_id']}", json={"approved": False}, headers=doc_h).json()
    assert done["executed"] is False and done["execution_result"]["status"] == "rejected"


# ---------------------------------------------------------------- agents on real data
def test_pharmacy_agent_reads_allergies_from_emr():
    from agents.specialized import AGENTS
    from services.emr.app.main import app as emr_app

    doc_h = _auth("doctor", "D-19")
    enc = TestClient(emr_app).post("/v1/encounters", json={"patient_id": "PAT-1002", "doctor_id": "D-19",
                                                           "allergies": ["penicillin"]}, headers=doc_h).json()
    res = AGENTS["pharmacy_safety"].run("Check prescription", {"drug_ids": ["DRG-001"], "encounter_id": enc["encounter_id"],
                                                               "auth_header": doc_h["Authorization"]})
    assert res.proposed_action["allergy_source"] == "emr-service"
    assert any("ALLERGY CONFLICT" in w for w in res.proposed_action["warnings"])


def test_triage_uses_vitals_and_lab_needs_a_value():
    from agents.specialized import AGENTS

    urgent = AGENTS["triage"].run("Fever and breathlessness", {"vitals": {"spo2": 88, "heart_rate": 130}})
    assert "Urgent" in urgent.message and urgent.escalation is True
    lab = AGENTS["lab_results"].run("Check potassium", {"test_code": "K"})
    assert "No result value supplied" in lab.message


# ---------------------------------------------------------------- alert receiver
def test_alertmanager_webhook_receiver(monkeypatch):
    from services.notification.app.main import app

    monkeypatch.setenv("ALERT_WEBHOOK_TOKEN", "test-alert-token-0123456789")
    c = TestClient(app)
    payload = {"groupKey": "g1", "alerts": [{"status": "firing", "labels": {"alertname": "HighErrorRate", "severity": "critical", "service": "lab-service"},
                                             "annotations": {"summary": "5xx above 5%"}, "startsAt": "2026-12-17T10:00:00Z"}]}
    assert c.post("/v1/alerts/webhook", json=payload).status_code == 401
    assert c.post("/v1/alerts/webhook", json=payload, headers={"Authorization": "Bearer wrong"}).status_code == 401
    ok = c.post("/v1/alerts/webhook", json=payload, headers={"Authorization": "Bearer test-alert-token-0123456789"})
    assert ok.status_code == 202 and ok.json()["received"] == 1
    alerts = c.get("/v1/alerts", headers=_auth("sre", "sre1")).json()
    assert any(a["alertname"] == "HighErrorRate" and a["severity"] == "critical" for a in alerts)
    assert c.get("/v1/alerts", headers=_auth("patient", "p1", "PAT-1001")).status_code == 403
