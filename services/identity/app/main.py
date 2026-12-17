"""Identity and Access Service: authentication, JWT issuance, RBAC roles, sign-in audit."""
from __future__ import annotations

import hashlib
import os
from fastapi import Depends
from pydantic import BaseModel
from sqlalchemy import Column, Integer, String
from sqlalchemy.orm import Session

from common.auth import CurrentUser, VALID_ROLES, create_access_token, get_current_user
from common.db import AuditRecord, Base, create_db_session_factory, get_db_dep
from common.errors import ErrorCode, PlatformError
from common.logging import log_event
from common.service_factory import create_service_app
from common.telemetry import SH_AUTH_FAILURES

SERVICE_NAME = "identity-service"
engine, SessionLocal = create_db_session_factory(os.getenv("IDENTITY_DB_URL", os.getenv("DATABASE_URL", "sqlite:///./identity.db")))


class UserModel(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String(64), unique=True, nullable=False, index=True)
    password_hash = Column(String(128), nullable=False)
    role = Column(String(32), nullable=False)
    patient_id = Column(String(64), nullable=True)


Base.metadata.create_all(bind=engine)


def _hash_pw(pw: str) -> str:
    return hashlib.sha256(f"sh-salt:{pw}".encode()).hexdigest()


def _seed_users() -> None:
    defaults = [
        ("patient1", "pass123", "patient", "PAT-1001"),
        ("patient2", "pass123", "patient", "PAT-1002"),
        ("reception1", "pass123", "receptionist", None),
        ("doctor1", "pass123", "doctor", None),
        ("nurse1", "pass123", "nurse", None),
        ("lab1", "pass123", "lab_technician", None),
        ("pharma1", "pass123", "pharmacist", None),
        ("billing1", "pass123", "billing_officer", None),
        ("admin1", "pass123", "administrator", None),
        ("sre1", "pass123", "sre", None),
    ]
    with SessionLocal() as db:
        for uname, pw, role, pid in defaults:
            if not db.query(UserModel).filter(UserModel.username == uname).first():
                db.add(UserModel(username=uname, password_hash=_hash_pw(pw), role=role, patient_id=pid))
        db.commit()


_seed_users()

app = create_service_app(SERVICE_NAME, title="Smart Hospital Identity Service")


def get_db():
    yield from get_db_dep(SessionLocal)


class LoginRequest(BaseModel):
    username: str
    password: str


@app.post("/v1/auth/login")
def login(req: LoginRequest, db: Session = Depends(get_db)) -> dict:
    user = db.query(UserModel).filter(UserModel.username == req.username).first()
    if not user or user.password_hash != _hash_pw(req.password):
        SH_AUTH_FAILURES.labels("bad_credentials", SERVICE_NAME).inc()
        log_event(app.state.logger, "auth.login_failed", status=401, error_code=ErrorCode.AUTH_INVALID)
        raise PlatformError(401, ErrorCode.AUTH_INVALID, "Invalid username or password")

    token = create_access_token(user.username, user.role, user.patient_id)
    db.add(AuditRecord(actor_id=user.username, actor_role=user.role, action="auth.login", resource_type="user", resource_id=user.username, purpose="authentication"))
    db.commit()
    return {"access_token": token, "token_type": "bearer", "role": user.role, "patient_id": user.patient_id}


@app.get("/v1/auth/me")
def me(user: CurrentUser = Depends(get_current_user)) -> dict:
    return user.model_dump()


@app.get("/v1/roles")
def list_roles(_user: CurrentUser = Depends(get_current_user)) -> dict:
    return {"roles": sorted(VALID_ROLES)}
