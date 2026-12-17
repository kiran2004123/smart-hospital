"""JWT authentication, RBAC (Section 6.2), and patient-scope enforcement."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Callable

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from common.config import get_settings
from common.errors import ErrorCode, PlatformError
from common.logging import log_event, user_role_ctx
from common.telemetry import SH_AUTH_FAILURES

bearer_scheme = HTTPBearer(auto_error=False)

VALID_ROLES = {
    "patient",
    "receptionist",
    "doctor",
    "nurse",
    "lab_technician",
    "pharmacist",
    "billing_officer",
    "administrator",
    "sre",
    "service",
}


class CurrentUser(BaseModel):
    user_id: str
    role: str
    patient_id: str | None = None


def create_access_token(
    user_id: str,
    role: str,
    patient_id: str | None = None,
    expires_minutes: int = 60,
) -> str:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user_id,
        "role": role,
        "patient_id": patient_id,
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=expires_minutes)).timestamp()),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def decode_access_token(token: str) -> CurrentUser:
    settings = get_settings()
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=["HS256"],
            issuer=settings.jwt_issuer,
            audience=settings.jwt_audience,
        )
        return CurrentUser(
            user_id=str(payload["sub"]),
            role=str(payload["role"]),
            patient_id=payload.get("patient_id"),
        )
    except jwt.PyJWTError as exc:
        raise PlatformError(401, ErrorCode.AUTH_INVALID, f"Invalid or expired token: {exc}")


def get_current_user(
    request: Request,
    creds: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> CurrentUser:
    svc = getattr(request.app.state, "service_name", "unknown")
    logger: logging.Logger = getattr(request.app.state, "logger", logging.getLogger(svc))
    if creds is None or not creds.credentials:
        SH_AUTH_FAILURES.labels("missing_token", svc).inc()
        log_event(logger, "auth.missing_token", logging.WARNING, status=401, error_code=ErrorCode.AUTH_INVALID)
        raise PlatformError(401, ErrorCode.AUTH_INVALID, "Authentication token required")
    try:
        user = decode_access_token(creds.credentials)
        user_role_ctx.set(user.role)
        return user
    except PlatformError:
        SH_AUTH_FAILURES.labels("invalid_token", svc).inc()
        log_event(logger, "auth.invalid_token", logging.WARNING, status=401, error_code=ErrorCode.AUTH_INVALID)
        raise


def require_role(*allowed_roles: str) -> Callable[[Request, CurrentUser], CurrentUser]:
    """FastAPI dependency enforcing RBAC (deny by default) with audit logging on 403."""

    def _checker(request: Request, user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
        if user.role not in allowed_roles:
            svc = getattr(request.app.state, "service_name", "unknown")
            logger: logging.Logger = getattr(request.app.state, "logger", logging.getLogger(svc))
            SH_AUTH_FAILURES.labels("forbidden_role", svc).inc()
            log_event(
                logger,
                "access.denied",
                logging.WARNING,
                user_role=user.role,
                operation=f"{request.method} {request.url.path}",
                status=403,
                error_code=ErrorCode.AUTH_FORBIDDEN,
                audit=True,
                details={"required_roles": list(allowed_roles)},
            )
            raise PlatformError(403, ErrorCode.AUTH_FORBIDDEN, f"Role '{user.role}' is not permitted")
        return user

    return _checker


def enforce_patient_scope(
    request: Request,
    user: CurrentUser,
    target_patient_id: str,
    staff_roles: tuple[str, ...] = ("receptionist", "doctor", "nurse", "administrator", "service"),
) -> None:
    """Enforce that a patient can only read/write their own record (Section 6.2)."""
    if user.role in staff_roles:
        return
    if user.role == "patient" and user.patient_id == target_patient_id:
        return
    svc = getattr(request.app.state, "service_name", "unknown")
    logger: logging.Logger = getattr(request.app.state, "logger", logging.getLogger(svc))
    SH_AUTH_FAILURES.labels("patient_scope", svc).inc()
    log_event(
        logger,
        "access.denied",
        logging.WARNING,
        patient_id=target_patient_id,
        user_role=user.role,
        operation=f"{request.method} {request.url.path}",
        status=403,
        error_code=ErrorCode.AUTH_FORBIDDEN,
        audit=True,
    )
    raise PlatformError(403, ErrorCode.AUTH_FORBIDDEN, "Cannot access another patient's record")
