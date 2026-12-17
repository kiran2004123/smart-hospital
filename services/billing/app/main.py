"""Billing and Insurance Service: event-driven charges, itemised invoices, payments, mock claim pre-check."""
from __future__ import annotations

import json
import os
import uuid
from fastapi import Depends, Request
from pydantic import BaseModel
from sqlalchemy import Column, Float, String, Text
from sqlalchemy.orm import Session

from common.auth import CurrentUser, enforce_patient_scope, require_role
from common.db import Base, create_db_session_factory, get_db_dep
from common.errors import ErrorCode, PlatformError
from common.events import consume_idempotently, enqueue_outbox, event_bus, relay_outbox, start_outbox_relay
from common.service_factory import create_service_app
from common.telemetry import SH_INVOICES_GENERATED

SERVICE_NAME = "billing-service"
engine, SessionLocal = create_db_session_factory(os.getenv("BILLING_DB_URL", os.getenv("DATABASE_URL", "sqlite:///./billing.db")))


class ChargeModel(Base):
    __tablename__ = "charges"
    charge_id = Column(String(64), primary_key=True)
    patient_id = Column(String(64), nullable=False, index=True)
    category = Column(String(64), nullable=False)
    description = Column(String(256), nullable=False)
    amount = Column(Float, nullable=False)
    invoiced = Column(String(64), nullable=True)


class InvoiceModel(Base):
    __tablename__ = "invoices"
    invoice_id = Column(String(64), primary_key=True)
    patient_id = Column(String(64), nullable=False, index=True)
    items_json = Column(Text, nullable=False)
    total_amount = Column(Float, nullable=False)
    status = Column(String(32), default="issued", nullable=False)  # issued | paid


Base.metadata.create_all(bind=engine)
app = create_service_app(SERVICE_NAME, title="Smart Hospital Billing and Insurance Service")
start_outbox_relay(SessionLocal, SERVICE_NAME)  # publishes rows left pending while the broker was down


def _add_charge_from_event(envelope: dict, category: str, desc: str, amount: float) -> None:
    with SessionLocal() as db:
        def _handle(env: dict) -> None:
            pid = env["data"].get("patient_id", "PAT-1001")
            db.add(ChargeModel(charge_id=f"CHG-{uuid.uuid4().hex[:6].upper()}", patient_id=pid, category=category, description=desc, amount=amount))
            db.commit()
        consume_idempotently(db, envelope, SERVICE_NAME, app.state.logger, _handle)


event_bus.subscribe("EncounterClosed", lambda env: _add_charge_from_event(env, "consultation", "Doctor consultation", 50.0))
event_bus.subscribe("LabResultReady", lambda env: _add_charge_from_event(env, "lab", f"Lab test {env['data'].get('test', '')}", float(env["data"].get("price", 25.0))))
event_bus.subscribe("MedicationDispensed", lambda env: _add_charge_from_event(env, "pharmacy", "Dispensed medications", float(env["data"].get("amount", 10.0))))
event_bus.subscribe("PatientDischarged", lambda env: _add_charge_from_event(env, "bed", "Inpatient bed stay", 200.0))


def get_db():
    yield from get_db_dep(SessionLocal)


class CreateInvoiceRequest(BaseModel):
    patient_id: str
    visit_type: str = "opd"


class ClaimPrecheckRequest(BaseModel):
    invoice_id: str
    policy_number: str | None = None
    has_consent: bool = True
    has_discharge_summary: bool = True


@app.post("/v1/invoices", status_code=201)
def generate_invoice(
    req: CreateInvoiceRequest,
    _user: CurrentUser = Depends(require_role("billing_officer", "administrator")),
    db: Session = Depends(get_db),
) -> dict:
    charges = db.query(ChargeModel).filter(ChargeModel.patient_id == req.patient_id, ChargeModel.invoiced.is_(None)).all()
    if not charges:
        # fallback line item if called standalone
        items = [{"category": "consultation", "description": "Standard consultation", "amount": 50.0}]
        total = 50.0
    else:
        items = [{"category": c.category, "description": c.description, "amount": c.amount} for c in charges]
        total = sum(c.amount for c in charges)

    iid = f"INV-{uuid.uuid4().hex[:6].upper()}"
    for c in charges:
        c.invoiced = iid
    db.add(InvoiceModel(invoice_id=iid, patient_id=req.patient_id, items_json=json.dumps(items), total_amount=total))
    enqueue_outbox(db, event_type="InvoiceGenerated", producer=SERVICE_NAME, patient_id=req.patient_id, data={"invoice_id": iid, "patient_id": req.patient_id, "amount": total})
    db.commit()
    relay_outbox(db, SERVICE_NAME)
    SH_INVOICES_GENERATED.labels(req.visit_type).inc()
    return {"invoice_id": iid, "patient_id": req.patient_id, "items": items, "total_amount": total, "status": "issued"}


@app.get("/v1/invoices/{invoice_id}")
def get_invoice(
    invoice_id: str,
    request: Request,
    user: CurrentUser = Depends(require_role("billing_officer", "patient", "administrator")),
    db: Session = Depends(get_db),
) -> dict:
    row = db.query(InvoiceModel).filter(InvoiceModel.invoice_id == invoice_id).first()
    if not row:
        raise PlatformError(404, ErrorCode.NOT_FOUND, "Invoice not found")
    enforce_patient_scope(request, user, row.patient_id, staff_roles=("billing_officer", "administrator"))
    return {"invoice_id": row.invoice_id, "patient_id": row.patient_id, "items": json.loads(row.items_json), "total_amount": row.total_amount, "status": row.status}


@app.post("/v1/claims/precheck")
def precheck_claim(
    req: ClaimPrecheckRequest,
    _user: CurrentUser = Depends(require_role("billing_officer", "administrator")),
    db: Session = Depends(get_db),
) -> dict:
    row = db.query(InvoiceModel).filter(InvoiceModel.invoice_id == req.invoice_id).first()
    if not row:
        raise PlatformError(404, ErrorCode.NOT_FOUND, "Invoice not found")
    missing: list[str] = []
    if not req.policy_number:
        missing.append("policy_number")
    if not req.has_consent:
        missing.append("signed_patient_consent")
    if not req.has_discharge_summary:
        missing.append("approved_discharge_summary")
    return {"invoice_id": req.invoice_id, "ready_for_submission": len(missing) == 0, "missing_items": missing}
