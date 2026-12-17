"""Structured JSON logging (Section 7.4) with correlation_id, trace_id, and pseudonymised patient_ref."""
from __future__ import annotations

import contextvars
import hashlib
import hmac
import json
import logging
import sys
from datetime import datetime, timezone
from typing import Any

from common.config import get_settings

correlation_id_ctx: contextvars.ContextVar[str] = contextvars.ContextVar("correlation_id", default="")
trace_id_ctx: contextvars.ContextVar[str] = contextvars.ContextVar("trace_id", default="")
user_role_ctx: contextvars.ContextVar[str] = contextvars.ContextVar("user_role", default="")


def pseudonymise_patient_id(patient_id: str) -> str:
    """Return a deterministic keyed hash (p_<10hex>) so telemetry never contains real IDs/names."""
    if not patient_id:
        return ""
    if patient_id.startswith("p_") and len(patient_id) == 12:
        return patient_id
    key = get_settings().patient_ref_hmac_key.encode("utf-8")
    digest = hmac.new(key, patient_id.encode("utf-8"), hashlib.sha256).hexdigest()[:10]
    return f"p_{digest}"


class JsonLogFormatter(logging.Formatter):
    """Formats log records according to Section 7.4 Structured Log Schema."""

    def __init__(self, service_name: str) -> None:
        super().__init__()
        self.service_name = service_name

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "level": record.levelname,
            "service": self.service_name,
            "event": getattr(record, "event", record.getMessage()),
            "trace_id": getattr(record, "trace_id", "") or trace_id_ctx.get(""),
            "correlation_id": getattr(record, "correlation_id", "") or correlation_id_ctx.get(""),
        }
        for optional_key in (
            "patient_ref",
            "user_role",
            "operation",
            "duration_ms",
            "status",
            "error_code",
            "audit",
            "details",
        ):
            val = getattr(record, optional_key, None)
            if val is not None and val != "":
                payload[optional_key] = val
        if not payload.get("user_role") and user_role_ctx.get(""):
            payload["user_role"] = user_role_ctx.get("")
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def setup_logging(service_name: str) -> logging.Logger:
    """Configure root JSON logger for a microservice or agent."""
    logger = logging.getLogger(service_name)
    logger.setLevel(getattr(logging, get_settings(service_name).log_level.upper(), logging.INFO))
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(JsonLogFormatter(service_name))
        logger.addHandler(handler)
    logger.propagate = False
    return logger


def log_event(
    logger: logging.Logger,
    event: str,
    level: int = logging.INFO,
    *,
    patient_id: str | None = None,
    user_role: str | None = None,
    operation: str | None = None,
    duration_ms: float | None = None,
    status: int | str | None = None,
    error_code: str | None = None,
    audit: bool | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    """Emit a structured JSON log event without leaking PII/PHI."""
    extra: dict[str, Any] = {"event": event}
    if patient_id:
        extra["patient_ref"] = pseudonymise_patient_id(patient_id)
    if user_role:
        extra["user_role"] = user_role
    if operation:
        extra["operation"] = operation
    if duration_ms is not None:
        extra["duration_ms"] = round(duration_ms, 2)
    if status is not None:
        extra["status"] = status
    if error_code:
        extra["error_code"] = error_code
    if audit is not None:
        extra["audit"] = audit
    if details:
        extra["details"] = details
    logger.log(level, event, extra=extra)
