"""Pharmacy and Inventory Service: verification queue, dispense, stock & reorder alerts."""
from __future__ import annotations

import json
import os
import uuid
from fastapi import Depends
from pydantic import BaseModel
from sqlalchemy import Column, Float, Integer, String, Text
from sqlalchemy.orm import Session

from common.auth import CurrentUser, require_role
from common.db import AuditRecord, Base, create_db_session_factory, get_db_dep
from common.errors import ErrorCode, PlatformError
from common.events import consume_idempotently, enqueue_outbox, event_bus, relay_outbox, start_outbox_relay
from common.logging import pseudonymise_patient_id
from common.service_factory import create_service_app
from common.telemetry import SH_PHARMACY_STOCK_LOW
from data.seed_synthetic import DRUGS

SERVICE_NAME = "pharmacy-service"
engine, SessionLocal = create_db_session_factory(os.getenv("PHARMACY_DB_URL", os.getenv("DATABASE_URL", "sqlite:///./pharmacy.db")))


class DrugStockModel(Base):
    __tablename__ = "drug_stock"
    drug_id = Column(String(64), primary_key=True)
    name = Column(String(128), nullable=False)
    category = Column(String(64), nullable=False)
    stock = Column(Integer, nullable=False)
    reorder_level = Column(Integer, nullable=False)
    unit_price = Column(Float, nullable=False)


class PharmacyQueueModel(Base):
    __tablename__ = "pharmacy_queue"
    prescription_id = Column(String(64), primary_key=True)
    patient_id = Column(String(64), nullable=False)
    items_json = Column(Text, nullable=False)
    status = Column(String(32), default="pending", nullable=False)  # pending | dispensed


Base.metadata.create_all(bind=engine)


def _seed_drugs() -> None:
    with SessionLocal() as db:
        for d in DRUGS:
            if not db.query(DrugStockModel).filter(DrugStockModel.drug_id == d["drug_id"]).first():
                db.add(DrugStockModel(drug_id=d["drug_id"], name=d["name"], category=d["category"], stock=d["stock"], reorder_level=d["reorder_level"], unit_price=d["unit_price"]))
        db.commit()


_seed_drugs()
app = create_service_app(SERVICE_NAME, title="Smart Hospital Pharmacy and Inventory Service")
start_outbox_relay(SessionLocal, SERVICE_NAME)  # publishes rows left pending while the broker was down


def _on_prescription_issued(envelope: dict) -> None:
    with SessionLocal() as db:
        def _handle(env: dict) -> None:
            d = env["data"]
            pid_rx = d["prescription_id"]
            if not db.query(PharmacyQueueModel).filter(PharmacyQueueModel.prescription_id == pid_rx).first():
                db.add(PharmacyQueueModel(prescription_id=pid_rx, patient_id=d["patient_id"], items_json=json.dumps(d["items"])))
                db.commit()
        consume_idempotently(db, envelope, SERVICE_NAME, app.state.logger, _handle)


event_bus.subscribe("PrescriptionIssued", _on_prescription_issued)


def get_db():
    yield from get_db_dep(SessionLocal)


class DispenseRequest(BaseModel):
    prescription_id: str
    patient_id: str
    items: list[dict]  # [{"drug_id": "DRG-002", "qty": 10}]
    override_reason: str | None = None


@app.get("/v1/pharmacy/queue")
def get_queue(_user: CurrentUser = Depends(require_role("pharmacist")), db: Session = Depends(get_db)) -> list[dict]:
    return [{"prescription_id": r.prescription_id, "patient_id": r.patient_id, "items": json.loads(r.items_json), "status": r.status} for r in db.query(PharmacyQueueModel).all()]


@app.get("/v1/stock")
def get_stock(_user: CurrentUser = Depends(require_role("pharmacist", "administrator", "doctor")), db: Session = Depends(get_db)) -> list[dict]:
    return [{"drug_id": d.drug_id, "name": d.name, "category": d.category, "stock": d.stock, "reorder_level": d.reorder_level} for d in db.query(DrugStockModel).all()]


@app.post("/v1/dispense", status_code=201)
def dispense(
    req: DispenseRequest,
    user: CurrentUser = Depends(require_role("pharmacist")),
    db: Session = Depends(get_db),
) -> dict:
    total_charge = 0.0
    for item in req.items:
        drug = db.query(DrugStockModel).filter(DrugStockModel.drug_id == item["drug_id"]).first()
        if not drug:
            raise PlatformError(404, ErrorCode.NOT_FOUND, f"Drug {item['drug_id']} not found")
        qty = int(item.get("qty", 1))
        if drug.stock < qty:
            raise PlatformError(409, ErrorCode.DB_CONFLICT, f"Insufficient stock for {drug.name}")
        drug.stock -= qty
        total_charge += drug.unit_price * qty
        if drug.stock <= drug.reorder_level:
            SH_PHARMACY_STOCK_LOW.labels(drug.category).inc()
            enqueue_outbox(db, event_type="StockBelowReorderLevel", producer=SERVICE_NAME, data={"drug_id": drug.drug_id, "level": drug.stock})

    q_row = db.query(PharmacyQueueModel).filter(PharmacyQueueModel.prescription_id == req.prescription_id).first()
    if q_row:
        q_row.status = "dispensed"

    enqueue_outbox(db, event_type="MedicationDispensed", producer=SERVICE_NAME, patient_id=req.patient_id, data={"prescription_id": req.prescription_id, "patient_id": req.patient_id, "items": req.items, "amount": total_charge})
    db.add(AuditRecord(actor_id=user.user_id, actor_role=user.role, action="pharmacy.dispense", resource_type="prescription", resource_id=req.prescription_id, patient_ref=pseudonymise_patient_id(req.patient_id), purpose=req.override_reason or "dispense"))
    db.commit()
    relay_outbox(db, SERVICE_NAME)
    return {"prescription_id": req.prescription_id, "status": "dispensed", "amount": total_charge}
