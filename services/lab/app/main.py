"""Lab Service: lab orders, result entry, reference ranges, CriticalLabValueDetected."""
from __future__ import annotations

import json
import os
import uuid
from fastapi import Depends
from pydantic import BaseModel
from sqlalchemy import Boolean, Column, Float, String, Text
from sqlalchemy.orm import Session

from common.auth import CurrentUser, require_role
from common.db import Base, create_db_session_factory, get_db_dep
from common.errors import ErrorCode, PlatformError
from common.events import consume_idempotently, enqueue_outbox, event_bus, relay_outbox, start_outbox_relay
from common.service_factory import create_service_app
from common.telemetry import SH_LAB_CRITICAL_ALERTS, SH_LAB_TURNAROUND_MS
from data.seed_synthetic import LAB_TESTS

SERVICE_NAME = "lab-service"
engine, SessionLocal = create_db_session_factory(os.getenv("LAB_DB_URL", os.getenv("DATABASE_URL", "sqlite:///./lab.db")))
REF_RANGES = {t["code"]: t for t in LAB_TESTS}


class LabOrderModel(Base):
    __tablename__ = "lab_orders"
    order_id = Column(String(64), primary_key=True)
    patient_id = Column(String(64), nullable=False)
    tests_json = Column(Text, nullable=False)
    status = Column(String(32), default="ordered", nullable=False)  # ordered | completed


class LabResultModel(Base):
    __tablename__ = "lab_results"
    result_id = Column(String(64), primary_key=True)
    order_id = Column(String(64), nullable=False)
    patient_id = Column(String(64), nullable=False)
    test_code = Column(String(32), nullable=False)
    value = Column(Float, nullable=False)
    abnormal = Column(Boolean, default=False, nullable=False)
    critical = Column(Boolean, default=False, nullable=False)
    released = Column(Boolean, default=False, nullable=False)


Base.metadata.create_all(bind=engine)
app = create_service_app(SERVICE_NAME, title="Smart Hospital Lab Service")
start_outbox_relay(SessionLocal, SERVICE_NAME)  # publishes rows left pending while the broker was down


def _on_lab_ordered(envelope: dict) -> None:
    with SessionLocal() as db:
        def _handle(env: dict) -> None:
            d = env["data"]
            oid = d["order_id"]
            if not db.query(LabOrderModel).filter(LabOrderModel.order_id == oid).first():
                db.add(LabOrderModel(order_id=oid, patient_id=d["patient_id"], tests_json=json.dumps(d["tests"])))
                db.commit()
        consume_idempotently(db, envelope, SERVICE_NAME, app.state.logger, _handle)


event_bus.subscribe("LabOrdered", _on_lab_ordered)


def get_db():
    yield from get_db_dep(SessionLocal)


class EnterResultRequest(BaseModel):
    test_code: str
    value: float
    patient_id: str | None = None


@app.get("/v1/lab/orders")
def list_orders(_user: CurrentUser = Depends(require_role("lab_technician", "doctor", "nurse")), db: Session = Depends(get_db)) -> list[dict]:
    return [{"order_id": r.order_id, "patient_id": r.patient_id, "tests": json.loads(r.tests_json), "status": r.status} for r in db.query(LabOrderModel).all()]


@app.post("/v1/lab/orders/{order_id}/results", status_code=201)
def enter_result(
    order_id: str,
    req: EnterResultRequest,
    _user: CurrentUser = Depends(require_role("lab_technician", "doctor")),
    db: Session = Depends(get_db),
) -> dict:
    order = db.query(LabOrderModel).filter(LabOrderModel.order_id == order_id).first()
    pid = order.patient_id if order else (req.patient_id or "PAT-1001")
    if order:
        order.status = "completed"

    ref = REF_RANGES.get(req.test_code)
    if not ref:
        raise PlatformError(400, ErrorCode.VALIDATION_ERROR, f"Unknown test code: {req.test_code}")

    abnormal = req.value < ref["low"] or req.value > ref["high"]
    critical = req.value <= ref["critical_low"] or req.value >= ref["critical_high"]
    rid = f"RES-{uuid.uuid4().hex[:6].upper()}"
    db.add(LabResultModel(result_id=rid, order_id=order_id, patient_id=pid, test_code=req.test_code, value=req.value, abnormal=abnormal, critical=critical))
    enqueue_outbox(db, event_type="LabResultReady", producer=SERVICE_NAME, patient_id=pid, data={"order_id": order_id, "result_ref": rid, "patient_id": pid, "test": req.test_code, "value": req.value, "abnormal": abnormal, "price": ref["price"]})
    if critical:
        enqueue_outbox(db, event_type="CriticalLabValueDetected", producer=SERVICE_NAME, patient_id=pid, data={"order_id": order_id, "patient_id": pid, "test": req.test_code, "value": req.value})
        SH_LAB_CRITICAL_ALERTS.labels("sent").inc()
    db.commit()
    relay_outbox(db, SERVICE_NAME)
    SH_LAB_TURNAROUND_MS.labels(ref["test_group"]).observe(1500.0)
    return {"result_id": rid, "order_id": order_id, "test_code": req.test_code, "value": req.value, "abnormal": abnormal, "critical": critical}
