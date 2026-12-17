"""Error taxonomy (Section 7.9) and standard API error responses."""
from __future__ import annotations

from typing import Any
from fastapi import HTTPException


class ErrorCode:
    DEP_TIMEOUT = "DEP_TIMEOUT"
    DEP_UNAVAILABLE = "DEP_UNAVAILABLE"
    DB_ERROR = "DB_ERROR"
    DB_CONFLICT = "DB_CONFLICT"
    EVENT_PUBLISH_FAILED = "EVENT_PUBLISH_FAILED"
    EVENT_DEAD_LETTER = "EVENT_DEAD_LETTER"
    AUTH_INVALID = "AUTH_INVALID"
    AUTH_FORBIDDEN = "AUTH_FORBIDDEN"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    LLM_RATE_LIMIT = "LLM_RATE_LIMIT"
    LLM_TIMEOUT = "LLM_TIMEOUT"
    GUARDRAIL_BLOCKED = "GUARDRAIL_BLOCKED"
    APPROVAL_EXPIRED = "APPROVAL_EXPIRED"
    CONFIG_ERROR = "CONFIG_ERROR"
    NOT_FOUND = "NOT_FOUND"


class PlatformError(HTTPException):
    """Typed platform exception with error code and retryability metadata."""

    def __init__(
        self,
        status_code: int,
        error_code: str,
        message: str,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.error_code = error_code
        self.message = message
        self.retryable = retryable
        self.details = details or {}
        super().__init__(
            status_code=status_code,
            detail={
                "error_code": error_code,
                "message": message,
                "retryable": retryable,
                "details": self.details,
            },
        )
