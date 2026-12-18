"""Configuration loader for Smart Hospital services and agents."""
from __future__ import annotations

import os
from functools import lru_cache
from pydantic import BaseModel


class Settings(BaseModel):
    service_name: str = "smart-hospital-service"
    environment: str = os.getenv("ENVIRONMENT", "local")
    log_level: str = os.getenv("LOG_LEVEL", "INFO")
    jwt_secret: str = os.getenv("JWT_SECRET", "")
    jwt_issuer: str = os.getenv("JWT_ISSUER", "smarthospital-identity")
    jwt_audience: str = os.getenv("JWT_AUDIENCE", "smarthospital-platform")
    patient_ref_hmac_key: str = os.getenv("PATIENT_REF_HMAC_KEY", "")
    database_url: str = os.getenv("DATABASE_URL", "sqlite:///./smarthospital.db")
    redis_url: str = os.getenv("REDIS_URL", "")
    otel_endpoint: str = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "")
    aoai_endpoint: str = os.getenv("AOAI_ENDPOINT", "")
    aoai_api_key: str = os.getenv("AOAI_API_KEY", "")
    chat_deployment: str = os.getenv("CHAT_DEPLOYMENT", "gpt-5-nano")
    max_tokens_per_request: int = int(os.getenv("MAX_TOKENS_PER_REQUEST", "1000"))
    daily_token_budget: int = int(os.getenv("DAILY_TOKEN_BUDGET", "100000"))
    approval_timeout_min: int = int(os.getenv("APPROVAL_TIMEOUT_MIN", "30"))


@lru_cache(maxsize=8)
def get_settings(service_name: str = "smart-hospital-service") -> Settings:
    return Settings(
        service_name=os.getenv("SERVICE_NAME", service_name),
        jwt_secret=os.getenv("JWT_SECRET", ""),
        patient_ref_hmac_key=os.getenv("PATIENT_REF_HMAC_KEY", "") or _derived_hmac_key(),
    )


def _derived_hmac_key() -> str:
    """No public default: without PATIENT_REF_HMAC_KEY, derive a separate key from the (required) JWT secret."""
    import hashlib
    return hashlib.sha256(("patient-ref-v1:" + os.getenv("JWT_SECRET", "")).encode("utf-8")).hexdigest()


def ensure_non_default_jwt_secret() -> None:
    """Refuse to start service if JWT_SECRET is missing or shorter than 32 chars."""
    secret = os.getenv("JWT_SECRET", "")
    if len(secret) < 32:
        raise RuntimeError("Refusing to start: JWT_SECRET env var must be set (>= 32 characters).")
