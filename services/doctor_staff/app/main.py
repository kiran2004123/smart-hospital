"""Doctor and Staff Service: departments, doctors, weekly schedules and availability slots."""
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
from common.service_factory import create_service_app
from data.seed_synthetic import DOCTORS, generate_synthetic_dataset

SERVICE_NAME = "doctor-staff-service"
engine, SessionLocal = create_db_session_factory(os.getenv("DOCTOR_DB_URL", os.getenv("DATABASE_URL", "sqlite:///./doctor_staff.db")))


class DoctorModel(Base):
    __tablename__ = "doctors"
    doctor_id = Column(String(64), primary_key=True)
    name = Column(String(128), nullable=False)
    department = Column(String(64), nullable=False)
    specialty = Column(String(128), nullable=False)


class SlotModel(Base):
    __tablename__ = "availability_slots"
    slot_id = Column(String(64), primary_key=True)
    doctor_id = Column(String(64), nullable=False, index=True)
    department = Column(String(64), nullable=False, index=True)
    slot_time = Column(String(64), nullable=False)
    status = Column(String(32), default="free", nullable=False)  # free | blocked | booked


Base.metadata.create_all(bind=engine)


def _seed() -> None:
    seed = generate_synthetic_dataset()
    with SessionLocal() as db:
        for d in DOCTORS:
            if not db.query(DoctorModel).filter(DoctorModel.doctor_id == d["id"]).first():
                db.add(DoctorModel(doctor_id=d["id"], name=d["name"], department=d["department"], specialty=d["specialty"]))
        for s in seed["slots"]:
            if not db.query(SlotModel).filter(SlotModel.slot_id == s["slot_id"]).first():
                db.add(SlotModel(**s))
        db.commit()


_seed()
app = create_service_app(SERVICE_NAME, title="Smart Hospital Doctor and Staff Service")


def get_db():
    yield from get_db_dep(SessionLocal)


class CreateSlotRequest(BaseModel):
    doctor_id: str
    department: str
    slot_time: str


@app.get("/v1/doctors")
def list_doctors(department: str | None = None, db: Session = Depends(get_db)) -> list[dict]:
    q = db.query(DoctorModel)
    if department:
        q = q.filter(DoctorModel.department.ilike(f"%{department}%"))
    return [{"doctor_id": d.doctor_id, "name": d.name, "department": d.department, "specialty": d.specialty} for d in q.all()]


@app.get("/v1/doctors/{doctor_id}/slots")
def get_doctor_slots(doctor_id: str, db: Session = Depends(get_db)) -> list[dict]:
    rows = db.query(SlotModel).filter(SlotModel.doctor_id == doctor_id).all()
    return [{"slot_id": r.slot_id, "doctor_id": r.doctor_id, "department": r.department, "slot_time": r.slot_time, "status": r.status} for r in rows]


@app.get("/v1/slots")
def search_slots(department: str | None = None, status: str = "free", db: Session = Depends(get_db)) -> list[dict]:
    q = db.query(SlotModel).filter(SlotModel.status == status)
    if department:
        q = q.filter(SlotModel.department.ilike(f"%{department}%"))
    return [{"slot_id": r.slot_id, "doctor_id": r.doctor_id, "department": r.department, "slot_time": r.slot_time, "status": r.status} for r in q.all()]


@app.post("/v1/slots", status_code=201)
def create_slot(
    req: CreateSlotRequest,
    _user: CurrentUser = Depends(require_role("administrator", "receptionist")),
    db: Session = Depends(get_db),
) -> dict:
    sid = f"SLOT-{uuid.uuid4().hex[:6].upper()}"
    row = SlotModel(slot_id=sid, doctor_id=req.doctor_id, department=req.department, slot_time=req.slot_time, status="free")
    db.add(row)
    db.commit()
    return {"slot_id": sid, "doctor_id": req.doctor_id, "department": req.department, "slot_time": req.slot_time, "status": "free"}


@app.post("/v1/slots/{slot_id}/block")
def block_slot(
    slot_id: str,
    _user: CurrentUser = Depends(require_role("administrator", "receptionist")),
    db: Session = Depends(get_db),
) -> dict:
    row = db.query(SlotModel).filter(SlotModel.slot_id == slot_id).first()
    if not row:
        raise PlatformError(404, ErrorCode.NOT_FOUND, "Slot not found")
    row.status = "blocked"
    db.commit()
    return {"slot_id": slot_id, "status": "blocked"}


@app.post("/v1/slots/{slot_id}/book")
def mark_slot_booked(
    slot_id: str,
    _user: CurrentUser = Depends(require_role("patient", "receptionist", "administrator")),
    db: Session = Depends(get_db),
) -> dict:
    row = db.query(SlotModel).filter(SlotModel.slot_id == slot_id).first()
    if not row:
        raise PlatformError(404, ErrorCode.NOT_FOUND, "Slot not found")
    row.status = "booked"
    db.commit()
    return {"slot_id": slot_id, "status": "booked"}
