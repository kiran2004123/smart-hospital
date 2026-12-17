"""Resilience helpers: timeouts, exponential backoff retries, and circuit breaker."""
from __future__ import annotations

import asyncio
import time
from typing import Awaitable, Callable, TypeVar

from common.errors import ErrorCode, PlatformError

T = TypeVar("T")


class CircuitBreaker:
    """Simple async circuit breaker for outbound service/LLM calls."""

    def __init__(self, failure_threshold: int = 5, reset_timeout_s: float = 30.0) -> None:
        self.failure_threshold = failure_threshold
        self.reset_timeout_s = reset_timeout_s
        self.failures = 0
        self.opened_at: float | None = None

    def check(self) -> None:
        if self.opened_at is not None:
            if (time.monotonic() - self.opened_at) < self.reset_timeout_s:
                raise PlatformError(503, ErrorCode.DEP_UNAVAILABLE, "Circuit breaker open", retryable=True)
            self.opened_at = None
            self.failures = 0

    def record_success(self) -> None:
        self.failures = 0
        self.opened_at = None

    def record_failure(self) -> None:
        self.failures += 1
        if self.failures >= self.failure_threshold:
            self.opened_at = time.monotonic()


async def with_retry_and_timeout(
    fn: Callable[[], Awaitable[T]],
    *,
    timeout_s: float = 5.0,
    retries: int = 2,
    base_delay_s: float = 0.2,
    breaker: CircuitBreaker | None = None,
) -> T:
    """Execute an async call with timeout, exponential backoff, and optional circuit breaker."""
    if breaker:
        breaker.check()
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            result = await asyncio.wait_for(fn(), timeout=timeout_s)
            if breaker:
                breaker.record_success()
            return result
        except Exception as exc:
            last_exc = exc
            if breaker:
                breaker.record_failure()
            if attempt < retries:
                await asyncio.sleep(base_delay_s * (2**attempt))
    raise PlatformError(504, ErrorCode.DEP_TIMEOUT, f"Dependency call failed: {last_exc}", retryable=True)
