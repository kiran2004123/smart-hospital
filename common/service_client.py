"""Calls from agents and services to other services.

Every call has a timeout, a circuit breaker per target service, retries with exponential backoff for
idempotent calls (GET, or retries=N given), and carries the correlation id and W3C trace context.
With no <SERVICE>_URL configured (local tests) the service app is called in-process.
"""
from __future__ import annotations

import importlib
import os
import time
from typing import Any

import httpx
from opentelemetry import propagate

from common.errors import ErrorCode, PlatformError
from common.logging import correlation_id_ctx, trace_id_ctx
from common.resilience import CircuitBreaker

SERVICES: dict[str, tuple[str, str]] = {
    "identity": ("IDENTITY_URL", "services.identity.app.main"),
    "patient": ("PATIENT_URL", "services.patient.app.main"),
    "doctor": ("DOCTOR_URL", "services.doctor_staff.app.main"),
    "appointment": ("APPOINTMENT_URL", "services.appointment.app.main"),
    "emr": ("EMR_URL", "services.emr.app.main"),
    "lab": ("LAB_URL", "services.lab.app.main"),
    "pharmacy": ("PHARMACY_URL", "services.pharmacy.app.main"),
    "billing": ("BILLING_URL", "services.billing.app.main"),
    "bed": ("BED_URL", "services.bed_ward.app.main"),
    "notification": ("NOTIFICATION_URL", "services.notification.app.main"),
}
RETRYABLE_STATUS = {502, 503, 504}
BREAKERS: dict[str, CircuitBreaker] = {name: CircuitBreaker(failure_threshold=5, reset_timeout_s=30.0) for name in SERVICES}


def outbound_headers(auth_header: str = "") -> dict[str, str]:
    headers: dict[str, str] = {}
    if auth_header:
        headers["Authorization"] = auth_header
    cid = correlation_id_ctx.get("")
    if cid:
        headers["x-correlation-id"] = cid
    propagate.inject(headers)  # traceparent of the current span
    if "traceparent" not in headers and trace_id_ctx.get(""):
        headers["traceparent"] = f"00-{trace_id_ctx.get('')}-{os.urandom(8).hex()}-01"
    return headers


def _send(service: str, method: str, path: str, headers: dict, timeout: float, **kwargs) -> httpx.Response:
    env_key, module = SERVICES[service]
    base = os.getenv(env_key, "").rstrip("/")
    if base:
        return httpx.request(method, f"{base}{path}", headers=headers, timeout=timeout, **kwargs)
    from fastapi.testclient import TestClient
    return TestClient(importlib.import_module(module).app).request(method, path, headers=headers, **kwargs)


def call_service(service: str, method: str, path: str, *, auth_header: str = "", json: Any = None,
                 params: dict | None = None, timeout: float = 5.0, retries: int | None = None,
                 base_delay_s: float = 0.2) -> httpx.Response:
    """Return the response (any status). Raises PlatformError DEP_UNAVAILABLE/DEP_TIMEOUT when the
    service cannot be reached after the retries, or while its circuit breaker is open."""
    method = method.upper()
    retries = (2 if method == "GET" else 0) if retries is None else retries
    breaker = BREAKERS[service]
    breaker.check()
    headers = outbound_headers(auth_header)
    last_error = ""
    for attempt in range(retries + 1):
        try:
            resp = _send(service, method, path, headers, timeout, json=json, params=params)
            if resp.status_code not in RETRYABLE_STATUS:
                breaker.record_success()
                return resp
            last_error = f"HTTP {resp.status_code}"
            breaker.record_failure()
            if attempt == retries:
                return resp
        except httpx.TimeoutException as exc:
            breaker.record_failure()
            last_error = f"timeout: {exc}"
            if attempt == retries:
                raise PlatformError(504, ErrorCode.DEP_TIMEOUT, f"{service} timed out", retryable=True)
        except httpx.TransportError as exc:
            breaker.record_failure()
            last_error = type(exc).__name__
            if attempt == retries:
                raise PlatformError(503, ErrorCode.DEP_UNAVAILABLE, f"{service} unavailable: {last_error}", retryable=True)
        time.sleep(base_delay_s * (2 ** attempt))
    raise PlatformError(503, ErrorCode.DEP_UNAVAILABLE, f"{service} unavailable: {last_error}", retryable=True)
