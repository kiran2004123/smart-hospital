"""Event envelope, Outbox relay, idempotent consumer, DLQ, and traceparent propagation (Section 4.3)."""
from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Callable

from sqlalchemy.orm import Session

from common.db import FailedWork, OutboxEvent, ProcessedEvent
from common.errors import ErrorCode
from common.logging import correlation_id_ctx, log_event, pseudonymise_patient_id, trace_id_ctx
from common.telemetry import SH_EVENTS_CONSUMED, SH_EVENTS_DEAD_LETTERED, SH_EVENTS_LATENCY_MS, SH_EVENTS_PUBLISHED


def build_event_envelope(
    *,
    event_type: str,
    producer: str,
    data: dict[str, Any],
    patient_id: str | None = None,
    event_version: int = 1,
    event_id: str | None = None,
) -> dict[str, Any]:
    """Build Section 4.3 compliant event envelope with no PII/PHI free text."""
    tid = trace_id_ctx.get("") or uuid.uuid4().hex
    span_id = uuid.uuid4().hex[:16]
    return {
        "event_id": event_id or f"evt-{uuid.uuid4().hex[:12]}",
        "event_type": event_type,
        "event_version": event_version,
        "occurred_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "producer": producer,
        "correlation_id": correlation_id_ctx.get("") or f"c-{uuid.uuid4().hex[:8]}",
        "traceparent": f"00-{tid}-{span_id}-01",
        "patient_ref": pseudonymise_patient_id(patient_id) if patient_id else "",
        "data": data,
    }


def enqueue_outbox(
    db: Session,
    *,
    event_type: str,
    producer: str,
    data: dict[str, Any],
    patient_id: str | None = None,
    event_id: str | None = None,
) -> dict[str, Any]:
    """Write event to outbox_events in the same DB transaction as the business entity."""
    envelope = build_event_envelope(
        event_type=event_type,
        producer=producer,
        data=data,
        patient_id=patient_id,
        event_id=event_id,
    )
    row = OutboxEvent(
        event_id=envelope["event_id"],
        event_type=event_type,
        payload=json.dumps(envelope),
        status="pending",
    )
    db.add(row)
    return envelope


class InMemoryEventBus:
    """Process-local event bus + automatic Redis Pub/Sub bridge when REDIS_URL is set."""

    def __init__(self) -> None:
        self.subscribers: dict[str, list[Callable[[dict[str, Any]], None]]] = {}
        self.published: list[dict[str, Any]] = []
        self.dead_letter_queue: list[dict[str, Any]] = []
        self._listener_started = False

    def subscribe(self, event_type: str, handler: Callable[[dict[str, Any]], None]) -> None:
        self.subscribers.setdefault(event_type, []).append(handler)

    def publish(self, envelope: dict[str, Any], service_name: str) -> None:
        etype = envelope["event_type"]
        self.published.append(envelope)
        SH_EVENTS_PUBLISHED.labels(etype, service_name).inc()
        redis_url = os.getenv("REDIS_URL", "")
        if redis_url:
            try:
                import redis
                r = redis.Redis.from_url(redis_url, decode_responses=True)
                r.publish(f"sh:events:{etype}", json.dumps(envelope))
                return
            except Exception:
                pass
        for handler in self.subscribers.get(etype, []):
            handler(envelope)

    def start_redis_listener(self) -> None:
        redis_url = os.getenv("REDIS_URL", "")
        if not redis_url or self._listener_started or not self.subscribers:
            return
        self._listener_started = True

        def _listen() -> None:
            import time
            import redis
            while True:
                try:
                    r = redis.Redis.from_url(redis_url, decode_responses=True)
                    pubsub = r.pubsub()
                    channels = [f"sh:events:{et}" for et in self.subscribers.keys()]
                    pubsub.subscribe(*channels)
                    for msg in pubsub.listen():
                        if msg.get("type") != "message":
                            continue
                        etype = msg["channel"].split("sh:events:", 1)[-1]
                        envelope = json.loads(msg["data"])
                        for handler in self.subscribers.get(etype, []):
                            handler(envelope)
                except Exception:
                    time.sleep(2.0)

        t = threading.Thread(target=_listen, daemon=True)
        t.start()


event_bus = InMemoryEventBus()


def relay_outbox(db: Session, service_name: str, bus: InMemoryEventBus = event_bus) -> int:
    """Publish pending outbox rows and mark them sent."""
    rows = db.query(OutboxEvent).filter(OutboxEvent.status == "pending").limit(50).all()
    count = 0
    for row in rows:
        envelope = json.loads(row.payload)
        bus.publish(envelope, service_name)
        row.status = "sent"
        row.sent_at = datetime.now(timezone.utc)
        count += 1
    if count:
        db.commit()
    return count


def consume_idempotently(
    db: Session,
    envelope: dict[str, Any],
    service_name: str,
    logger: logging.Logger,
    handler: Callable[[dict[str, Any]], None],
    bus: InMemoryEventBus = event_bus,
) -> bool:
    """Validate envelope, enforce idempotency, record metrics, or send malformed events to DLQ."""
    required = {"event_id", "event_type", "occurred_at", "correlation_id", "traceparent", "data"}
    if not required.issubset(envelope.keys()):
        etype = str(envelope.get("event_type", "unknown"))
        SH_EVENTS_DEAD_LETTERED.labels(etype, service_name).inc()
        dlq_entry = {"envelope": envelope, "reason": "malformed_envelope", "service": service_name}
        bus.dead_letter_queue.append(dlq_entry)
        db.add(
            FailedWork(
                work_type="dead_letter",
                ref_id=str(envelope.get("event_id", "unknown")),
                payload=json.dumps(envelope),
                error_code=ErrorCode.EVENT_DEAD_LETTER,
                error_message="Malformed event envelope missing required fields",
            )
        )
        db.commit()
        log_event(logger, "event.dead_lettered", logging.ERROR, error_code=ErrorCode.EVENT_DEAD_LETTER)
        return False

    eid = envelope["event_id"]
    etype = envelope["event_type"]
    if db.query(ProcessedEvent).filter(ProcessedEvent.event_id == eid).first():
        return False  # duplicate delivery safely ignored

    try:
        handler(envelope)
        db.add(ProcessedEvent(event_id=eid, event_type=etype))
        db.commit()
        SH_EVENTS_CONSUMED.labels(etype, service_name).inc()
        try:
            occurred = datetime.fromisoformat(str(envelope["occurred_at"]).replace("Z", "+00:00"))
            delay_ms = max(0.0, (datetime.now(timezone.utc) - occurred).total_seconds() * 1000.0)
        except Exception:
            delay_ms = 0.0
        SH_EVENTS_LATENCY_MS.labels(etype).observe(delay_ms)
        return True
    except Exception as exc:
        db.rollback()
        SH_EVENTS_DEAD_LETTERED.labels(etype, service_name).inc()
        bus.dead_letter_queue.append({"envelope": envelope, "reason": str(exc), "service": service_name})
        db.add(
            FailedWork(
                work_type="dead_letter",
                ref_id=eid,
                payload=json.dumps(envelope),
                error_code=ErrorCode.EVENT_DEAD_LETTER,
                error_message=str(exc),
            )
        )
        db.commit()
        log_event(logger, "event.dead_lettered", logging.ERROR, error_code=ErrorCode.EVENT_DEAD_LETTER)
        return False
