"""Factory to build standard FastAPI microservices with /health, /ready, /metrics, and telemetry."""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from common.config import ensure_non_default_jwt_secret
from common.errors import PlatformError
from common.logging import correlation_id_ctx, setup_logging
from common.telemetry import CorrelationIdMiddleware, metrics_response, setup_telemetry


def create_service_app(
    service_name: str,
    title: str | None = None,
    readiness_check: Callable[[], bool] | None = None,
) -> FastAPI:
    ensure_non_default_jwt_secret()
    logger = setup_logging(service_name)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        from common.events import event_bus
        event_bus.start_redis_listener()
        yield

    app = FastAPI(title=title or service_name, version="1.0.0", lifespan=lifespan)
    tracer = setup_telemetry(service_name, app=app)
    app.state.service_name = service_name
    app.state.logger = logger
    app.state.tracer = tracer
    app.add_middleware(CorrelationIdMiddleware, service_name=service_name, logger=logger)

    @app.exception_handler(PlatformError)
    async def platform_error_handler(_request: Request, exc: PlatformError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error_code": exc.error_code,
                "message": exc.message,
                "retryable": exc.retryable,
                "correlation_id": correlation_id_ctx.get(""),
                "details": exc.details,
            },
        )

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "service": service_name}

    @app.get("/ready")
    def ready() -> JSONResponse:
        ok = readiness_check() if readiness_check else True
        return JSONResponse(
            status_code=200 if ok else 503,
            content={"status": "ready" if ok else "not_ready", "service": service_name},
        )

    @app.get("/metrics")
    def metrics():
        return metrics_response()

    return app
