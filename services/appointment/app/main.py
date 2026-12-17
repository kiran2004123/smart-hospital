"""Appointment Service: booking with concurrency lock (409 on race), reschedule, cancel, check-in, waiting list."""
from __future__ import annotations

import os
import threading
import uuid
from datetime import datetime, timezone
from fastapi import Depends, Request
from pydantic import BaseModel
from sqlalchemy import Column, String, UniqueConstraint
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from common.auth import CurrentUser, enforce_patient_scope, require_role
from common.db import Base, create_db_session_factory, get_db_dep
from common.errors import ErrorCode, PlatformError
from common.events import enqueue_outbox, relay_outbox, start_outbox_relay
from common.service_factory import create_service_app
from common.telemetry import SH_APPOINTMENTS_BOOKED

SERVICE_NAME = "appointment-service"
engine, SessionLocal = create_db_session_factory(os.getenv("APPOINTMENT_DB_URL", os.getenv("DATABASE_URL", "sqlite:///./appointment.db")))
_booking_lock = threading.Lock()


class AppointmentModel(Base):
    __tablename__ = "appointments"
    appointment_id = Column(String(64), primary_key=True)
    patient_id = Column(String(64), nullable=False, index=True)
    doctor_id = Column(String(64), nullable=False)
    department = Column(String(64), nullable=False)
    slot_time = Column(String(64), nullable=False)
    channel = Column(String(32), default="portal", nullable=False)
    status = Column(String(32), default="booked", nullable=False)  # booked | checked_in | cancelled
    checked_in_at = Column(String(64), nullable=True)
    __table_args__ = (UniqueConstraint("doctor_id", "slot_time", name="uq_doctor_slot"),)


class WaitingListModel(Base):
    __tablename__ = "waiting_list"
    id = Column(String(64), primary_key=True)
    patient_id = Column(String(64), nullable=False)
    department = Column(String(64), nullable=False)
    status = Column(String(32), default="waiting", nullable=False)


Base.metadata.create_all(bind=engine)
app = create_service_app(SERVICE_NAME, title="Smart Hospital Appointment Service")
start_outbox_relay(SessionLocal, SERVICE_NAME)  # publishes rows left pending while the broker was down


def get_db():
    yield from get_db_dep(SessionLocal)


class BookAppointmentRequest(BaseModel):
    patient_id: str
    doctor_id: str
    department: str
    slot_time: str
    channel: str = "portal"


class RescheduleRequest(BaseModel):
    new_slot_time: str


class WaitingListRequest(BaseModel):
    patient_id: str
    department: str


@app.post("/v1/appointments", status_code=201)
def book_appointment(
    req: BookAppointmentRequest,
    request: Request,
    user: CurrentUser = Depends(require_role("patient", "receptionist", "administrator")),
    db: Session = Depends(get_db),
) -> dict:
    enforce_patient_scope(request, user, req.patient_id, staff_roles=("receptionist", "administrator"))
    aid = f"APT-{uuid.uuid4().hex[:6].upper()}"
    with _booking_lock:
        try:
            row = AppointmentModel(
                appointment_id=aid,
                patient_id=req.patient_id,
                doctor_id=req.doctor_id,
                department=req.department,
                slot_time=req.slot_time,
                channel=req.channel,
                status="booked",
            )
            db.add(row)
            enqueue_outbox(
                db,
                event_type="AppointmentBooked",
                producer=SERVICE_NAME,
                patient_id=req.patient_id,
                data={"appointment_id": aid, "doctor_id": req.doctor_id, "department": req.department, "slot": req.slot_time},
            )
            db.commit()
        except IntegrityError:
            db.rollback()
            raise PlatformError(409, ErrorCode.DB_CONFLICT, "Slot already booked")
    relay_outbox(db, SERVICE_NAME)
    SH_APPOINTMENTS_BOOKED.labels(req.channel, req.department).inc()
    return {"appointment_id": aid, "status": "booked", "doctor_id": req.doctor_id, "slot_time": req.slot_time}


@app.put("/v1/appointments/{appointment_id}")
def reschedule_or_cancel(
    appointment_id: str,
    request: Request,
    req: RescheduleRequest | None = None,
    cancel: bool = False,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_role("patient", "receptionist", "administrator")),
) -> dict:
    row = db.query(AppointmentModel).filter(AppointmentModel.appointment_id == appointment_id).first()
    if not row:
        raise PlatformError(404, ErrorCode.NOT_FOUND, "Appointment not found")
    enforce_patient_scope(request, user, row.patient_id, staff_roles=("receptionist", "administrator"))
    if cancel:
        row.status = "cancelled"
        offered_to = None
        waiter = db.query(WaitingListModel).filter(WaitingListModel.department == row.department, WaitingListModel.status == "waiting").first()
        if waiter:
            waiter.status = "offered"
            offered_to = waiter.patient_id
        enqueue_outbox(db, event_type="AppointmentCancelled", producer=SERVICE_NAME, patient_id=row.patient_id, data={"appointment_id": appointment_id, "offered_to": offered_to})
        db.commit()
        relay_outbox(db, SERVICE_NAME)
        return {"appointment_id": appointment_id, "status": "cancelled", "offered_to": offered_to}

    if not req:
        raise PlatformError(400, ErrorCode.VALIDATION_ERROR, "new_slot_time required")
    row.slot_time = req.new_slot_time
    try:
        enqueue_outbox(db, event_type="AppointmentRescheduled", producer=SERVICE_NAME, patient_id=row.patient_id, data={"appointment_id": appointment_id, "slot": req.new_slot_time})
        db.commit()
    except IntegrityError:
        db.rollback()
        raise PlatformError(409, ErrorCode.DB_CONFLICT, "Target slot already booked")
    relay_outbox(db, SERVICE_NAME)
    return {"appointment_id": appointment_id, "status": row.status, "slot_time": row.slot_time}


@app.post("/v1/appointments/{appointment_id}/checkin")
def check_in(
    appointment_id: str,
    _user: CurrentUser = Depends(require_role("receptionist", "nurse", "administrator")),
    db: Session = Depends(get_db),
) -> dict:
    row = db.query(AppointmentModel).filter(AppointmentModel.appointment_id == appointment_id).first()
    if not row:
        raise PlatformError(404, ErrorCode.NOT_FOUND, "Appointment not found")
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    row.status = "checked_in"
    row.checked_in_at = now
    enqueue_outbox(db, event_type="PatientCheckedIn", producer=SERVICE_NAME, patient_id=row.patient_id, data={"appointment_id": appointment_id, "patient_id": row.patient_id, "doctor_id": row.doctor_id, "time": now})
    db.commit()
    relay_outbox(db, SERVICE_NAME)
    return {"appointment_id": appointment_id, "status": "checked_in", "checked_in_at": now}


@app.post("/v1/waiting-list", status_code=201)
def add_to_waiting_list(
    req: WaitingListRequest,
    _user: CurrentUser = Depends(require_role("patient", "receptionist")),
    db: Session = Depends(get_db),
) -> dict:
    wid = f"WAIT-{uuid.uuid4().hex[:6].upper()}"
    db.add(WaitingListModel(id=wid, patient_id=req.patient_id, department=req.department))
    db.commit()
    return {"waiting_id": wid, "patient_id": req.patient_id, "department": req.department}
