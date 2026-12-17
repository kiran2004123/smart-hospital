"""Patient Service: registration, duplicate check, consent, patient search, PatientRegistered event."""
from __future__ import annotations

import os
import uuid
from fastapi import Depends, Request
from pydantic import BaseModel
from sqlalchemy import Boolean, Column, String, UniqueConstraint
from sqlalchemy.orm import Session

from common.auth import CurrentUser, enforce_patient_scope, require_role
from common.db import AuditRecord, Base, create_db_session_factory, get_db_dep
from common.errors import ErrorCode, PlatformError
from common.events import enqueue_outbox, relay_outbox, start_outbox_relay
from common.logging import pseudonymise_patient_id
from common.service_factory import create_service_app

SERVICE_NAME = "patient-service"
engine, SessionLocal = create_db_session_factory(os.getenv("PATIENT_DB_URL", os.getenv("DATABASE_URL", "sqlite:///./patient.db")))


class PatientModel(Base):
    __tablename__ = "patients"
    patient_id = Column(String(64), primary_key=True)
    name = Column(String(128), nullable=False)
    dob = Column(String(32), nullable=False)
    phone = Column(String(32), nullable=False)
    email = Column(String(128), nullable=True)
    consent = Column(Boolean, default=True, nullable=False)
    __table_args__ = (UniqueConstraint("name", "dob", "phone", name="uq_patient_identity"),)


Base.metadata.create_all(bind=engine)


def _seed_patients() -> None:
    with SessionLocal() as db:
        for pid, name, dob, phone in [
            ("PAT-1001", "Aarav Sharma", "1990-05-14", "+91-9000000001"),
            ("PAT-1002", "Priya Menon", "1985-11-22", "+91-9000000002"),
        ]:
            if not db.query(PatientModel).filter(PatientModel.patient_id == pid).first():
                db.add(PatientModel(patient_id=pid, name=name, dob=dob, phone=phone, consent=True))
        db.commit()


_seed_patients()
app = create_service_app(SERVICE_NAME, title="Smart Hospital Patient Service")
start_outbox_relay(SessionLocal, SERVICE_NAME)  # publishes rows left pending while the broker was down


def get_db():
    yield from get_db_dep(SessionLocal)


class CreatePatientRequest(BaseModel):
    name: str
    dob: str
    phone: str
    email: str | None = None
    consent: bool = True


class UpdatePatientRequest(BaseModel):
    phone: str | None = None
    email: str | None = None


@app.post("/v1/patients", status_code=201)
def register_patient(
    req: CreatePatientRequest,
    user: CurrentUser = Depends(require_role("receptionist", "administrator")),
    db: Session = Depends(get_db),
) -> dict:
    existing = db.query(PatientModel).filter(
        PatientModel.name == req.name,
        PatientModel.dob == req.dob,
        PatientModel.phone == req.phone,
    ).first()
    if existing:
        raise PlatformError(409, ErrorCode.DB_CONFLICT, "Duplicate patient record")
    pid = f"PAT-{uuid.uuid4().hex[:6].upper()}"
    row = PatientModel(patient_id=pid, name=req.name, dob=req.dob, phone=req.phone, email=req.email, consent=req.consent)
    db.add(row)
    enqueue_outbox(db, event_type="PatientRegistered", producer=SERVICE_NAME, patient_id=pid, data={"patient_id": pid, "consent": req.consent})
    db.add(AuditRecord(actor_id=user.user_id, actor_role=user.role, action="patient.create", resource_type="patient", resource_id=pid, patient_ref=pseudonymise_patient_id(pid)))
    db.commit()
    relay_outbox(db, SERVICE_NAME)
    return {"patient_id": pid, "consent": req.consent}


@app.get("/v1/patients/{patient_id}")
def get_patient(
    patient_id: str,
    request: Request,
    user: CurrentUser = Depends(require_role("patient", "receptionist", "doctor", "nurse", "administrator")),
    db: Session = Depends(get_db),
) -> dict:
    enforce_patient_scope(request, user, patient_id)
    row = db.query(PatientModel).filter(PatientModel.patient_id == patient_id).first()
    if not row:
        raise PlatformError(404, ErrorCode.NOT_FOUND, "Patient not found")
    db.add(AuditRecord(actor_id=user.user_id, actor_role=user.role, action="patient.read", resource_type="patient", resource_id=patient_id, patient_ref=pseudonymise_patient_id(patient_id)))
    db.commit()
    return {"patient_id": row.patient_id, "name": row.name, "dob": row.dob, "phone": row.phone, "email": row.email, "consent": row.consent}


@app.put("/v1/patients/{patient_id}")
def update_patient(
    patient_id: str,
    req: UpdatePatientRequest,
    request: Request,
    user: CurrentUser = Depends(require_role("patient", "receptionist", "administrator")),
    db: Session = Depends(get_db),
) -> dict:
    enforce_patient_scope(request, user, patient_id, staff_roles=("receptionist", "administrator"))
    row = db.query(PatientModel).filter(PatientModel.patient_id == patient_id).first()
    if not row:
        raise PlatformError(404, ErrorCode.NOT_FOUND, "Patient not found")
    if req.phone is not None:
        row.phone = req.phone
    if req.email is not None:
        row.email = req.email
    db.add(AuditRecord(actor_id=user.user_id, actor_role=user.role, action="patient.update", resource_type="patient", resource_id=patient_id, patient_ref=pseudonymise_patient_id(patient_id)))
    db.commit()
    return {"patient_id": row.patient_id, "phone": row.phone, "email": row.email}
