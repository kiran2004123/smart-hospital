"""Clinical Records (EMR) Service: encounters, vitals, notes with amendment history, allergies, lab orders, prescriptions."""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from fastapi import Depends, Request
from pydantic import BaseModel
from sqlalchemy import Column, Integer, String, Text
from sqlalchemy.orm import Session

from common.auth import CurrentUser, enforce_patient_scope, require_role
from common.db import AuditRecord, Base, create_db_session_factory, get_db_dep
from common.errors import ErrorCode, PlatformError
from common.events import consume_idempotently, enqueue_outbox, event_bus, relay_outbox, start_outbox_relay
from common.logging import pseudonymise_patient_id
from common.service_factory import create_service_app
from common.telemetry import SH_PRESCRIPTIONS_ISSUED

SERVICE_NAME = "emr-service"
engine, SessionLocal = create_db_session_factory(os.getenv("EMR_DB_URL", os.getenv("DATABASE_URL", "sqlite:///./emr.db")))


class EncounterModel(Base):
    __tablename__ = "encounters"
    encounter_id = Column(String(64), primary_key=True)
    patient_id = Column(String(64), nullable=False, index=True)
    doctor_id = Column(String(64), nullable=False)
    complaints = Column(Text, default="")
    vitals_json = Column(Text, default="{}")
    diagnosis = Column(String(256), default="")
    plan = Column(Text, default="")
    allergies_json = Column(Text, default='["penicillin"]')
    notes_history_json = Column(Text, default="[]")
    status = Column(String(32), default="open", nullable=False)


class PrescriptionModel(Base):
    __tablename__ = "prescriptions"
    prescription_id = Column(String(64), primary_key=True)
    encounter_id = Column(String(64), nullable=False)
    patient_id = Column(String(64), nullable=False)
    items_json = Column(Text, nullable=False)
    doctor_id = Column(String(64), nullable=False)


Base.metadata.create_all(bind=engine)
app = create_service_app(SERVICE_NAME, title="Smart Hospital EMR Service")
start_outbox_relay(SessionLocal, SERVICE_NAME)  # publishes rows left pending while the broker was down


def _on_checked_in(envelope: dict) -> None:
    with SessionLocal() as db:
        def _handle(env: dict) -> None:
            d = env["data"]
            eid = f"ENC-{d['appointment_id']}"
            if not db.query(EncounterModel).filter(EncounterModel.encounter_id == eid).first():
                db.add(EncounterModel(encounter_id=eid, patient_id=d["patient_id"], doctor_id=d.get("doctor_id", "D-17")))
                db.commit()
        consume_idempotently(db, envelope, SERVICE_NAME, app.state.logger, _handle)


event_bus.subscribe("PatientCheckedIn", _on_checked_in)


def get_db():
    yield from get_db_dep(SessionLocal)


class CreateEncounterRequest(BaseModel):
    patient_id: str
    doctor_id: str
    complaints: str = ""
    vitals: dict = {}
    diagnosis: str = ""
    plan: str = ""
    allergies: list[str] = []


class LabOrderRequest(BaseModel):
    tests: list[str]


class PrescriptionRequest(BaseModel):
    encounter_id: str
    patient_id: str
    items: list[dict]  # [{"drug_id": "DRG-001", "dose_mg": 500, "freq_per_day": 3}]


@app.post("/v1/encounters", status_code=201)
def create_encounter(
    req: CreateEncounterRequest,
    user: CurrentUser = Depends(require_role("doctor", "nurse")),
    db: Session = Depends(get_db),
) -> dict:
    eid = f"ENC-{uuid.uuid4().hex[:6].upper()}"
    history = [{"author": user.user_id, "ts": datetime.now(timezone.utc).isoformat(), "complaints": req.complaints, "diagnosis": req.diagnosis, "plan": req.plan}]
    row = EncounterModel(
        encounter_id=eid,
        patient_id=req.patient_id,
        doctor_id=req.doctor_id,
        complaints=req.complaints,
        vitals_json=json.dumps(req.vitals),
        diagnosis=req.diagnosis,
        plan=req.plan,
        allergies_json=json.dumps(req.allergies),
        notes_history_json=json.dumps(history),
    )
    db.add(row)
    db.add(AuditRecord(actor_id=user.user_id, actor_role=user.role, action="emr.encounter.create", resource_type="encounter", resource_id=eid, patient_ref=pseudonymise_patient_id(req.patient_id)))
    db.commit()
    return {"encounter_id": eid, "patient_id": req.patient_id, "allergies": req.allergies, "status": "open"}


@app.get("/v1/encounters/{encounter_id}")
def get_encounter(
    encounter_id: str,
    request: Request,
    user: CurrentUser = Depends(require_role("doctor", "nurse", "patient")),
    db: Session = Depends(get_db),
) -> dict:
    row = db.query(EncounterModel).filter(EncounterModel.encounter_id == encounter_id).first()
    if not row:
        raise PlatformError(404, ErrorCode.NOT_FOUND, "Encounter not found")
    enforce_patient_scope(request, user, row.patient_id, staff_roles=("doctor", "nurse"))
    db.add(AuditRecord(actor_id=user.user_id, actor_role=user.role, action="emr.encounter.read", resource_type="encounter", resource_id=encounter_id, patient_ref=pseudonymise_patient_id(row.patient_id)))
    db.commit()
    return {
        "encounter_id": row.encounter_id,
        "patient_id": row.patient_id,
        "doctor_id": row.doctor_id,
        "complaints": row.complaints,
        "vitals": json.loads(row.vitals_json),
        "diagnosis": row.diagnosis,
        "plan": row.plan,
        "allergies": json.loads(row.allergies_json),
        "notes_history": json.loads(row.notes_history_json),
        "status": row.status,
    }


class AmendEncounterRequest(BaseModel):
    complaints: str | None = None
    diagnosis: str | None = None
    plan: str | None = None


@app.put("/v1/encounters/{encounter_id}")
def amend_encounter(
    encounter_id: str,
    req: AmendEncounterRequest,
    user: CurrentUser = Depends(require_role("doctor")),
    db: Session = Depends(get_db),
) -> dict:
    row = db.query(EncounterModel).filter(EncounterModel.encounter_id == encounter_id).first()
    if not row:
        raise PlatformError(404, ErrorCode.NOT_FOUND, "Encounter not found")
    if req.complaints is not None:
        row.complaints = req.complaints
    if req.diagnosis is not None:
        row.diagnosis = req.diagnosis
    if req.plan is not None:
        row.plan = req.plan
    history = json.loads(row.notes_history_json)
    history.append({"author": user.user_id, "ts": datetime.now(timezone.utc).isoformat(), "complaints": row.complaints, "diagnosis": row.diagnosis, "plan": row.plan})
    row.notes_history_json = json.dumps(history)
    db.add(AuditRecord(actor_id=user.user_id, actor_role=user.role, action="emr.encounter.amend", resource_type="encounter", resource_id=encounter_id, patient_ref=pseudonymise_patient_id(row.patient_id)))
    db.commit()
    return {"encounter_id": encounter_id, "amendments": len(history)}


@app.post("/v1/encounters/{encounter_id}/orders", status_code=201)
def order_labs(
    encounter_id: str,
    req: LabOrderRequest,
    user: CurrentUser = Depends(require_role("doctor")),
    db: Session = Depends(get_db),
) -> dict:
    row = db.query(EncounterModel).filter(EncounterModel.encounter_id == encounter_id).first()
    if not row:
        raise PlatformError(404, ErrorCode.NOT_FOUND, "Encounter not found")
    oid = f"LABORD-{uuid.uuid4().hex[:6].upper()}"
    enqueue_outbox(db, event_type="LabOrdered", producer=SERVICE_NAME, patient_id=row.patient_id, data={"order_id": oid, "encounter_id": encounter_id, "patient_id": row.patient_id, "tests": req.tests})
    db.commit()
    relay_outbox(db, SERVICE_NAME)
    return {"order_id": oid, "encounter_id": encounter_id, "tests": req.tests}


@app.post("/v1/prescriptions", status_code=201)
def issue_prescription(
    req: PrescriptionRequest,
    user: CurrentUser = Depends(require_role("doctor")),
    db: Session = Depends(get_db),
) -> dict:
    prx_id = f"PRX-{uuid.uuid4().hex[:6].upper()}"
    db.add(PrescriptionModel(prescription_id=prx_id, encounter_id=req.encounter_id, patient_id=req.patient_id, items_json=json.dumps(req.items), doctor_id=user.user_id))
    enqueue_outbox(db, event_type="PrescriptionIssued", producer=SERVICE_NAME, patient_id=req.patient_id, data={"prescription_id": prx_id, "patient_id": req.patient_id, "items": req.items})
    db.commit()
    relay_outbox(db, SERVICE_NAME)
    SH_PRESCRIPTIONS_ISSUED.inc()
    return {"prescription_id": prx_id, "items": req.items}


class ApprovedSummaryRequest(BaseModel):
    summary: str
    source: str = "clinical_docs_agent"


@app.post("/v1/encounters/{encounter_id}/summary", status_code=201)
def save_approved_summary(
    encounter_id: str,
    req: ApprovedSummaryRequest,
    user: CurrentUser = Depends(require_role("doctor")),
    db: Session = Depends(get_db),
) -> dict:
    """Store an AI-drafted summary only after a doctor approved it (called by the orchestrator execute step)."""
    row = db.query(EncounterModel).filter(EncounterModel.encounter_id == encounter_id).first()
    if not row:
        raise PlatformError(404, ErrorCode.NOT_FOUND, "Encounter not found")
    history = json.loads(row.notes_history_json)
    history.append({"author": user.user_id, "ts": datetime.now(timezone.utc).isoformat(), "type": "approved_summary",
                    "source": req.source, "summary": req.summary})
    row.notes_history_json = json.dumps(history)
    db.add(AuditRecord(actor_id=user.user_id, actor_role=user.role, action="emr.summary.approved", resource_type="encounter", resource_id=encounter_id, patient_ref=pseudonymise_patient_id(row.patient_id)))
    db.commit()
    return {"encounter_id": encounter_id, "saved": True, "entries": len(history)}


@app.post("/v1/encounters/{encounter_id}/close")
def close_encounter(
    encounter_id: str,
    _user: CurrentUser = Depends(require_role("doctor")),
    db: Session = Depends(get_db),
) -> dict:
    row = db.query(EncounterModel).filter(EncounterModel.encounter_id == encounter_id).first()
    if not row:
        raise PlatformError(404, ErrorCode.NOT_FOUND, "Encounter not found")
    row.status = "closed"
    enqueue_outbox(db, event_type="EncounterClosed", producer=SERVICE_NAME, patient_id=row.patient_id, data={"encounter_id": encounter_id, "patient_id": row.patient_id, "services": ["consultation"]})
    db.commit()
    relay_outbox(db, SERVICE_NAME)
    return {"encounter_id": encounter_id, "status": "closed"}
