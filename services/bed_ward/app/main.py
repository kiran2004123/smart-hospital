"""Bed and Ward Service: wards, beds, admit, transfer, discharge, occupancy."""
from __future__ import annotations

import os
import uuid
from fastapi import Depends
from pydantic import BaseModel
from sqlalchemy import Column, String
from sqlalchemy.orm import Session

from common.auth import CurrentUser, require_role
from common.db import Base, create_db_session_factory, get_db_dep
from common.errors import ErrorCode, PlatformError
from common.events import enqueue_outbox, relay_outbox, start_outbox_relay
from common.service_factory import create_service_app
from common.telemetry import SH_BEDS_OCCUPANCY_RATIO

SERVICE_NAME = "bed-ward-service"
engine, SessionLocal = create_db_session_factory(os.getenv("BED_DB_URL", os.getenv("DATABASE_URL", "sqlite:///./bed_ward.db")))


class BedModel(Base):
    __tablename__ = "beds"
    bed_id = Column(String(64), primary_key=True)
    ward = Column(String(64), nullable=False)
    patient_id = Column(String(64), nullable=True)
    status = Column(String(32), default="available", nullable=False)  # available | occupied


class AdmissionModel(Base):
    __tablename__ = "admissions"
    admission_id = Column(String(64), primary_key=True)
    patient_id = Column(String(64), nullable=False)
    bed_id = Column(String(64), nullable=False)
    status = Column(String(32), default="admitted", nullable=False)


Base.metadata.create_all(bind=engine)


def _seed_beds() -> None:
    with SessionLocal() as db:
        for i in range(1, 6):
            bid = f"WARD-A-B{i}"
            if not db.query(BedModel).filter(BedModel.bed_id == bid).first():
                db.add(BedModel(bed_id=bid, ward="Ward-A", status="available"))
        db.commit()


_seed_beds()
app = create_service_app(SERVICE_NAME, title="Smart Hospital Bed and Ward Service")
start_outbox_relay(SessionLocal, SERVICE_NAME)  # publishes rows left pending while the broker was down


def get_db():
    yield from get_db_dep(SessionLocal)


def _update_occupancy_metric(db: Session, ward: str) -> None:
    beds = db.query(BedModel).filter(BedModel.ward == ward).all()
    if beds:
        occ = sum(1 for b in beds if b.status == "occupied") / len(beds)
        SH_BEDS_OCCUPANCY_RATIO.labels(ward).set(occ)


class AdmitRequest(BaseModel):
    patient_id: str
    bed_id: str


class UpdateBedRequest(BaseModel):
    status: str  # available | occupied | maintenance
    patient_id: str | None = None


@app.get("/v1/beds")
def list_beds(_user: CurrentUser = Depends(require_role("nurse", "doctor", "receptionist", "administrator")), db: Session = Depends(get_db)) -> list[dict]:
    return [{"bed_id": b.bed_id, "ward": b.ward, "status": b.status, "patient_id": b.patient_id} for b in db.query(BedModel).all()]


@app.put("/v1/beds/{bed_id}")
def update_bed(bed_id: str, req: UpdateBedRequest, _user: CurrentUser = Depends(require_role("nurse", "administrator")), db: Session = Depends(get_db)) -> dict:
    bed = db.query(BedModel).filter(BedModel.bed_id == bed_id).first()
    if not bed:
        raise PlatformError(404, ErrorCode.NOT_FOUND, "Bed not found")
    bed.status = req.status
    bed.patient_id = req.patient_id
    db.commit()
    _update_occupancy_metric(db, bed.ward)
    return {"bed_id": bed.bed_id, "ward": bed.ward, "status": bed.status, "patient_id": bed.patient_id}


@app.post("/v1/admissions", status_code=201)
def admit(req: AdmitRequest, _user: CurrentUser = Depends(require_role("nurse", "doctor", "administrator")), db: Session = Depends(get_db)) -> dict:
    bed = db.query(BedModel).filter(BedModel.bed_id == req.bed_id).first()
    if not bed:
        raise PlatformError(404, ErrorCode.NOT_FOUND, "Bed not found")
    if bed.status == "occupied":
        raise PlatformError(409, ErrorCode.DB_CONFLICT, "Bed already occupied")
    bed.status = "occupied"
    bed.patient_id = req.patient_id
    adm_id = f"ADM-{uuid.uuid4().hex[:6].upper()}"
    db.add(AdmissionModel(admission_id=adm_id, patient_id=req.patient_id, bed_id=req.bed_id))
    enqueue_outbox(db, event_type="PatientAdmitted", producer=SERVICE_NAME, patient_id=req.patient_id, data={"admission_id": adm_id, "patient_id": req.patient_id, "bed_id": req.bed_id})
    db.commit()
    relay_outbox(db, SERVICE_NAME)
    _update_occupancy_metric(db, bed.ward)
    return {"admission_id": adm_id, "bed_id": req.bed_id, "status": "admitted"}


@app.post("/v1/admissions/{admission_id}/discharge")
def discharge(admission_id: str, _user: CurrentUser = Depends(require_role("nurse", "doctor", "administrator")), db: Session = Depends(get_db)) -> dict:
    adm = db.query(AdmissionModel).filter(AdmissionModel.admission_id == admission_id).first()
    if not adm:
        raise PlatformError(404, ErrorCode.NOT_FOUND, "Admission not found")
    adm.status = "discharged"
    bed = db.query(BedModel).filter(BedModel.bed_id == adm.bed_id).first()
    if bed:
        bed.status = "available"
        bed.patient_id = None
        _update_occupancy_metric(db, bed.ward)
    enqueue_outbox(db, event_type="PatientDischarged", producer=SERVICE_NAME, patient_id=adm.patient_id, data={"admission_id": admission_id, "patient_id": adm.patient_id, "bed_id": adm.bed_id})
    db.commit()
    relay_outbox(db, SERVICE_NAME)
    return {"admission_id": admission_id, "status": "discharged"}
