"""OpenTelemetry + Prometheus metrics (Section 7.3) and CorrelationIdMiddleware."""
from __future__ import annotations

import logging
import os
import time
import uuid
from typing import Callable

from fastapi import Request, Response
from opentelemetry import propagate, trace
try:
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    _HAS_FASTAPI_INSTRUMENTOR = True
except ImportError:
    _HAS_FASTAPI_INSTRUMENTOR = False
try:
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    _HAS_OTEL_SDK = True
except ImportError:
    _HAS_OTEL_SDK = False
from prometheus_client import Counter, Gauge, Histogram, generate_latest, CONTENT_TYPE_LATEST
from starlette.middleware.base import BaseHTTPMiddleware

from common.logging import correlation_id_ctx, log_event, trace_id_ctx, user_role_ctx

# 18 Custom Metrics from Section 7.3 Telemetry Catalogue
SH_APPOINTMENTS_BOOKED = Counter("sh_appointments_booked_total", "Booking volume", ["channel", "department"])
SH_APPOINTMENTS_NOSHOW = Counter("sh_appointments_noshow_total", "No-show rate", ["department"])
SH_OPD_WAIT_MS = Histogram("sh_opd_wait_ms", "Time from check-in to consultation start", ["department"])
SH_LAB_TURNAROUND_MS = Histogram("sh_lab_turnaround_ms", "Order to result time", ["test_group"])
SH_LAB_CRITICAL_ALERTS = Counter("sh_lab_critical_alerts_total", "Critical-value handling", ["status"])
SH_PRESCRIPTIONS_ISSUED = Counter("sh_prescriptions_issued_total", "Prescription volume")
SH_PHARMACY_STOCK_LOW = Counter("sh_pharmacy_stock_low_total", "Stock risk", ["category"])
SH_BEDS_OCCUPANCY_RATIO = Gauge("sh_beds_occupancy_ratio", "Bed capacity ratio", ["ward"])
SH_INVOICES_GENERATED = Counter("sh_invoices_generated_total", "Billing throughput", ["type"])
SH_EVENTS_PUBLISHED = Counter("sh_events_published_total", "Events published", ["event_type", "service"])
SH_EVENTS_CONSUMED = Counter("sh_events_consumed_total", "Events consumed", ["event_type", "service"])
SH_EVENTS_DEAD_LETTERED = Counter("sh_events_dead_lettered_total", "Failed messages", ["event_type", "service"])
SH_EVENTS_LATENCY_MS = Histogram("sh_events_latency_ms", "Publish to consume latency", ["event_type"])
SH_AGENT_RUNS = Counter("sh_agent_runs_total", "Agent reliability", ["agent", "status"])
SH_AGENT_DURATION_MS = Histogram("sh_agent_duration_ms", "Agent response time", ["agent"])
SH_AGENT_GUARDRAIL_BLOCKS = Counter("sh_agent_guardrail_blocks_total", "Safety rules firing", ["agent", "rule"])
SH_AGENT_APPROVALS = Counter("sh_agent_approvals_total", "Human-in-the-loop behaviour", ["agent", "outcome"])
SH_AGENT_APPROVAL_WAIT_MS = Histogram("sh_agent_approval_wait_ms", "Delay waiting for a human", ["agent"])
SH_LLM_TOKENS = Counter("sh_llm_tokens_total", "Token use and cost", ["deployment", "kind", "agent"])
SH_LLM_ERRORS = Counter("sh_llm_errors_total", "Model reliability", ["code", "deployment"])
SH_AUTH_FAILURES = Counter("sh_auth_failures_total", "Security signal", ["reason", "service"])

# Standard RED HTTP metrics
HTTP_REQUESTS = Counter("http_requests_total", "HTTP request count", ["service", "method", "route", "status"])
HTTP_DURATION_MS = Histogram("http_request_duration_ms", "HTTP request duration ms", ["service", "method", "route"])


def setup_telemetry(service_name: str, app=None) -> trace.Tracer:
    """Configure OpenTelemetry tracer + FastAPIInstrumentor (Azure Monitor and/or OTLP/Jaeger)."""
    os.environ.setdefault("OTEL_SERVICE_NAME", service_name)
    appinsights_cs = os.getenv("APPLICATIONINSIGHTS_CONNECTION_STRING", "")
    if appinsights_cs:
        try:
            from azure.monitor.opentelemetry import configure_azure_monitor
            configure_azure_monitor(connection_string=appinsights_cs)
        except Exception:
            pass
    elif _HAS_OTEL_SDK:
        provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
        otlp_endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "")
        if otlp_endpoint:
            try:
                from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
                provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=otlp_endpoint, insecure=True)))
            except Exception:
                pass
        trace.set_tracer_provider(provider)
    if app is not None and _HAS_FASTAPI_INSTRUMENTOR:
        try:
            FastAPIInstrumentor().instrument_app(app)
        except Exception:
            pass
    return trace.get_tracer(service_name)


def metrics_response() -> Response:
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


class CorrelationIdMiddleware(BaseHTTPMiddleware):
    """Reads/generates x-correlation-id and trace_id, records RED metrics & structured access logs."""

    def __init__(self, app, service_name: str, logger: logging.Logger) -> None:
        super().__init__(app)
        self.service_name = service_name
        self.logger = logger

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        corr_id = request.headers.get("x-correlation-id") or f"c-{uuid.uuid4().hex[:8]}"
        incoming_tp = request.headers.get("traceparent", "")
        span = trace.get_current_span()
        ctx = span.get_span_context() if span else None
        if incoming_tp and len(incoming_tp.split("-")) >= 2 and len(incoming_tp.split("-")[1]) == 32:
            tid = incoming_tp.split("-")[1]
        elif ctx and ctx.trace_id:
            tid = format(ctx.trace_id, "032x")
        else:
            tid = uuid.uuid4().hex

        extracted_ctx = propagate.extract(dict(request.headers))
        tracer = trace.get_tracer(self.service_name)
        t1 = correlation_id_ctx.set(corr_id)
        t2 = trace_id_ctx.set(tid)
        t3 = user_role_ctx.set("")
        start = time.perf_counter()
        status_code = 500
        try:
            with tracer.start_as_current_span(f"{request.method} {request.url.path}", context=extracted_ctx):
                response = await call_next(request)
            status_code = response.status_code
            response.headers["x-correlation-id"] = corr_id
            response.headers["x-trace-id"] = tid
            if incoming_tp:
                response.headers["traceparent"] = incoming_tp
            return response
        finally:
            dur_ms = (time.perf_counter() - start) * 1000.0
            route = request.url.path
            if route not in ("/health", "/ready", "/metrics"):
                HTTP_REQUESTS.labels(self.service_name, request.method, route, str(status_code)).inc()
                HTTP_DURATION_MS.labels(self.service_name, request.method, route).observe(dur_ms)
                log_event(
                    self.logger,
                    "http.request",
                    operation=f"{request.method} {route}",
                    duration_ms=dur_ms,
                    status=status_code,
                )
            correlation_id_ctx.reset(t1)
            trace_id_ctx.reset(t2)
            user_role_ctx.reset(t3)
