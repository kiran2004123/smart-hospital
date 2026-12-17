"""Shared SQLAlchemy database helpers + Outbox, ProcessedEvent, AuditLog, and FailedWork models."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Generator

from sqlalchemy import Boolean, Column, DateTime, Integer, String, Text, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    pass


class OutboxEvent(Base):
    __tablename__ = "outbox_events"

    id = Column(Integer, primary_key=True, autoincrement=True)
    event_id = Column(String(64), unique=True, nullable=False, index=True)
    event_type = Column(String(128), nullable=False)
    payload = Column(Text, nullable=False)
    status = Column(String(32), default="pending", nullable=False, index=True)  # pending | sent | failed
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    sent_at = Column(DateTime(timezone=True), nullable=True)


class ProcessedEvent(Base):
    __tablename__ = "processed_events"

    event_id = Column(String(64), primary_key=True)
    event_type = Column(String(128), nullable=False)
    processed_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class AuditRecord(Base):
    __tablename__ = "audit_records"

    id = Column(Integer, primary_key=True, autoincrement=True)
    ts = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    actor_id = Column(String(128), nullable=False)
    actor_role = Column(String(64), nullable=False)
    action = Column(String(128), nullable=False)
    resource_type = Column(String(64), nullable=False)
    resource_id = Column(String(128), nullable=False)
    patient_ref = Column(String(64), nullable=True)
    purpose = Column(String(256), nullable=False, default="clinical_care")
    correlation_id = Column(String(64), nullable=True)
    allowed = Column(Boolean, default=True, nullable=False)


class FailedWork(Base):
    __tablename__ = "failed_work"

    id = Column(Integer, primary_key=True, autoincrement=True)
    work_type = Column(String(64), nullable=False)  # dead_letter | failed_notification | expired_approval
    ref_id = Column(String(128), nullable=False)
    payload = Column(Text, nullable=False)
    error_code = Column(String(64), nullable=False)
    error_message = Column(Text, nullable=False)
    status = Column(String(32), default="open", nullable=False)  # open | redriven | resolved
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


def create_db_session_factory(database_url: str | None = None) -> tuple:
    url = database_url or os.getenv("DATABASE_URL", "sqlite:///./smarthospital.db")
    if url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg2://", 1)
    connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
    engine = create_engine(url, connect_args=connect_args, pool_pre_ping=True)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    return engine, SessionLocal


def get_db_dep(session_factory) -> Generator[Session, None, None]:
    db = session_factory()
    try:
        yield db
    finally:
        db.close()
