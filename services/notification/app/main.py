"""Notification Service: idempotent mock SMS/email reminders and critical alerts."""
from __future__ import annotations

import os
import uuid
from fastapi import Depends
from pydantic import BaseModel
from sqlalchemy import Column, String, Text
from sqlalchemy.orm import Session

from common.auth import CurrentUser, require_role
from common.db import Base, create_db_session_factory, get_db_dep
from common.errors import ErrorCode, PlatformError
from common.events import consume_idempotently, event_bus
from common.logging import pseudonymise_patient_id
from common.service_factory import create_service_app

SERVICE_NAME = "notification-service"
engine, SessionLocal = create_db_session_factory(os.getenv("NOTIFICATION_DB_URL", os.getenv("DATABASE_URL", "sqlite:///./notification.db")))


class NotificationModel(Base):
    __tablename__ = "notifications"
    notification_id = Column(String(64), primary_key=True)
    event_id = Column(String(64), unique=True, nullable=True)
    recipient_ref = Column(String(64), nullable=False)
    channel = Column(String(32), nullable=False)  # email | sms
    template = Column(String(64), nullable=False)
    message = Column(Text, nullable=False)
    status = Column(String(32), default="sent", nullable=False)


Base.metadata.create_all(bind=engine)
app = create_service_app(SERVICE_NAME, title="Smart Hospital Notification Service")


def _record_notification_from_event(envelope: dict, template: str, channel: str, message: str) -> None:
    with SessionLocal() as db:
        def _handle(env: dict) -> None:
            eid = env["event_id"]
            if db.query(NotificationModel).filter(NotificationModel.event_id == eid).first():
                return
            db.add(
                NotificationModel(
                    notification_id=f"NOTIF-{uuid.uuid4().hex[:6].upper()}",
                    event_id=eid,
                    recipient_ref=env.get("patient_ref") or "staff",
                    channel=channel,
                    template=template,
                    message=message,
                    status="sent",
                )
            )
            db.commit()
        consume_idempotently(db, envelope, SERVICE_NAME, app.state.logger, _handle)


event_bus.subscribe("AppointmentBooked", lambda env: _record_notification_from_event(env, "appointment_reminder", "sms", f"Appointment confirmed for slot {env['data'].get('slot')}"))
event_bus.subscribe("CriticalLabValueDetected", lambda env: _record_notification_from_event(env, "critical_lab_alert", "sms", f"Critical lab value detected for order {env['data'].get('order_id')}"))
event_bus.subscribe("InvoiceGenerated", lambda env: _record_notification_from_event(env, "invoice_ready", "email", f"Invoice {env['data'].get('invoice_id')} issued"))


def get_db():
    yield from get_db_dep(SessionLocal)


class SendNotificationRequest(BaseModel):
    patient_id: str
    channel: str = "sms"
    template: str = "general"
    message: str


@app.post("/v1/notifications", status_code=201)
def send_notification(req: SendNotificationRequest, _user: CurrentUser = Depends(require_role("receptionist", "nurse", "doctor", "administrator")), db: Session = Depends(get_db)) -> dict:
    nid = f"NOTIF-{uuid.uuid4().hex[:6].upper()}"
    db.add(NotificationModel(notification_id=nid, recipient_ref=pseudonymise_patient_id(req.patient_id), channel=req.channel, template=req.template, message=req.message))
    db.commit()
    return {"notification_id": nid, "status": "sent"}


@app.get("/v1/notifications")
def list_notifications(_user: CurrentUser = Depends(require_role("administrator", "receptionist", "sre")), db: Session = Depends(get_db)) -> list[dict]:
    return [{"notification_id": r.notification_id, "template": r.template, "channel": r.channel, "status": r.status} for r in db.query(NotificationModel).all()]


@app.get("/v1/notifications/{notification_id}")
def get_notification(notification_id: str, _user: CurrentUser = Depends(require_role("administrator", "receptionist", "patient", "sre")), db: Session = Depends(get_db)) -> dict:
    row = db.query(NotificationModel).filter(NotificationModel.notification_id == notification_id).first()
    if not row:
        raise PlatformError(404, ErrorCode.NOT_FOUND, "Notification not found")
    return {"notification_id": row.notification_id, "template": row.template, "channel": row.channel, "status": row.status}
