"""Event envelope, Outbox relay, idempotent consumer, DLQ, and traceparent propagation (Section 4.3)."""
from __future__ import annotations

import json
import logging
import os
import threading
import time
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


MAX_DELIVERY_COUNT = int(os.getenv("EVENT_MAX_DELIVERY_COUNT", "3"))
RETRY_BASE_DELAY_S = float(os.getenv("EVENT_RETRY_BASE_DELAY_S", "0.05"))
STREAM_PREFIX = "sh:events:"
DLQ_PREFIX = "sh:dlq:"


def _transport() -> str:
    """servicebus (Azure Service Bus topic) | redis (Redis Streams, durable) | memory (tests, single process)."""
    forced = os.getenv("EVENT_TRANSPORT", "").lower()
    if forced:
        return forced
    if os.getenv("SERVICEBUS_CONNECTION_STRING") or os.getenv("SERVICEBUS_NAMESPACE"):
        return "servicebus"
    if os.getenv("REDIS_URL"):
        return "redis"
    return "memory"


class InMemoryEventBus:
    """Event bus with three transports and the same at-least-once rules on each:

    - publish returns True only when the broker accepted the event (the outbox row stays pending otherwise)
    - each delivery carries `_delivery_count`; a failing handler is retried with backoff
    - after MAX_DELIVERY_COUNT failed deliveries the event goes to the dead-letter queue (and failed_work)
    - redis: Redis Streams with one consumer group per service, so events wait while a consumer is down
      and are read when it comes back (no loss); unacknowledged events are reclaimed and retried
    - servicebus: Azure Service Bus topic `SERVICEBUS_TOPIC`, one subscription per service; Service Bus keeps
      the delivery count and moves the message to its dead-letter sub-queue
    """

    def __init__(self) -> None:
        self.subscribers: dict[str, list[Callable[[dict[str, Any]], None]]] = {}
        self.published: list[dict[str, Any]] = []
        self.dead_letter_queue: list[dict[str, Any]] = []
        self._listener_started = False
        self.service_name = os.getenv("SERVICE_NAME", "unknown-service")

    def subscribe(self, event_type: str, handler: Callable[[dict[str, Any]], None]) -> None:
        self.subscribers.setdefault(event_type, []).append(handler)

    # ------------------------------------------------------------------ publish
    def publish(self, envelope: dict[str, Any], service_name: str) -> bool:
        etype = envelope["event_type"]
        transport = _transport()
        try:
            if transport == "redis":
                import redis
                r = redis.Redis.from_url(os.environ["REDIS_URL"], decode_responses=True)
                r.xadd(f"{STREAM_PREFIX}{etype}", {"envelope": json.dumps(envelope)}, maxlen=100000, approximate=True)
            elif transport == "servicebus":
                self._servicebus_send(envelope)
            else:
                self.deliver_locally(envelope)
        except Exception as exc:  # broker down: keep the outbox row pending, the relay retries it later
            log_event(logging.getLogger(service_name), "event.publish_failed", logging.ERROR,
                      error_code=ErrorCode.EVENT_PUBLISH_FAILED, details={"event_type": etype, "error": type(exc).__name__})
            return False
        self.published.append(envelope)
        SH_EVENTS_PUBLISHED.labels(etype, service_name).inc()
        return True

    # ------------------------------------------------------------- local delivery
    def deliver_locally(self, envelope: dict[str, Any]) -> None:
        """In-process delivery with the same retry and dead-letter rules as the brokers."""
        for handler in self.subscribers.get(envelope["event_type"], []):
            self._deliver_with_retries(handler, envelope)

    def _deliver_with_retries(self, handler: Callable[[dict[str, Any]], None], envelope: dict[str, Any]) -> bool:
        for attempt in range(1, MAX_DELIVERY_COUNT + 1):
            try:
                handler({**envelope, "_delivery_count": attempt})
                return True
            except Exception as exc:
                if attempt == MAX_DELIVERY_COUNT:
                    self._dead_letter(envelope, f"handler failed {attempt} times: {type(exc).__name__}")
                    return False
                time.sleep(RETRY_BASE_DELAY_S * (2 ** (attempt - 1)))
        return False

    def _dead_letter(self, envelope: dict[str, Any], reason: str) -> None:
        etype = str(envelope.get("event_type", "unknown"))
        SH_EVENTS_DEAD_LETTERED.labels(etype, self.service_name).inc()
        self.dead_letter_queue.append({"envelope": envelope, "reason": reason, "service": self.service_name})
        if _transport() == "redis":
            try:
                import redis
                r = redis.Redis.from_url(os.environ["REDIS_URL"], decode_responses=True)
                r.xadd(f"{DLQ_PREFIX}{etype}", {"envelope": json.dumps(envelope), "reason": reason,
                                                "service": self.service_name})
            except Exception:
                pass

    # --------------------------------------------------------------- listeners
    def start_redis_listener(self) -> None:
        """Start the consumer for this service (name kept for compatibility; picks the configured transport)."""
        transport = _transport()
        if self._listener_started or not self.subscribers or transport == "memory":
            return
        self._listener_started = True
        target = self._redis_consume_loop if transport == "redis" else self._servicebus_consume_loop
        threading.Thread(target=target, daemon=True, name=f"events-{transport}").start()

    def _handle_stream_entry(self, r, stream: str, group: str, entry_id: str, fields: dict, delivery_count: int) -> None:
        etype = stream.split(STREAM_PREFIX, 1)[-1]
        try:
            envelope = json.loads(fields.get("envelope", "{}"))
        except ValueError:
            envelope = {"event_type": etype, "raw": fields}
        envelope["_delivery_count"] = delivery_count
        ok = True
        for handler in self.subscribers.get(etype, []):
            try:
                handler(envelope)
            except Exception as exc:
                ok = False
                if delivery_count >= MAX_DELIVERY_COUNT:
                    self._dead_letter(envelope, f"handler failed {delivery_count} times: {type(exc).__name__}")
                    ok = True  # dead-lettered: acknowledge so it is not retried again
        if ok:
            r.xack(stream, group, entry_id)
        # not acknowledged: stays pending and is reclaimed (retried) by the loop below

    def _redis_consume_loop(self) -> None:
        import redis
        group = self.service_name
        consumer = f"{group}-{uuid.uuid4().hex[:6]}"
        while True:
            try:
                r = redis.Redis.from_url(os.environ["REDIS_URL"], decode_responses=True)
                streams = [f"{STREAM_PREFIX}{et}" for et in self.subscribers]
                for stream in streams:
                    try:
                        r.xgroup_create(stream, group, id="0", mkstream=True)
                    except redis.ResponseError:
                        pass  # group already exists: continue where this service stopped (no loss)
                while True:
                    # retries: reclaim entries another delivery did not acknowledge within 5 s
                    for stream in streams:
                        for entry_id, fields in (r.xautoclaim(stream, group, consumer, min_idle_time=5000, count=20)[1] or []):
                            if fields is None:
                                continue
                            info = r.xpending_range(stream, group, min=entry_id, max=entry_id, count=1)
                            count = int(info[0]["times_delivered"]) if info else MAX_DELIVERY_COUNT
                            time.sleep(min(RETRY_BASE_DELAY_S * (2 ** (count - 1)), 2.0))
                            self._handle_stream_entry(r, stream, group, entry_id, fields, count)
                    batch = r.xreadgroup(group, consumer, {s: ">" for s in streams}, count=20, block=2000) or []
                    for stream, entries in batch:
                        for entry_id, fields in entries:
                            self._handle_stream_entry(r, stream, group, entry_id, fields, 1)
            except Exception:
                time.sleep(2.0)

    def _servicebus_client(self):
        from azure.servicebus import ServiceBusClient
        conn = os.getenv("SERVICEBUS_CONNECTION_STRING", "")
        if conn:
            return ServiceBusClient.from_connection_string(conn)
        from azure.identity import DefaultAzureCredential  # managed identity in Azure
        return ServiceBusClient(f"{os.environ['SERVICEBUS_NAMESPACE']}.servicebus.windows.net", DefaultAzureCredential())

    def _servicebus_send(self, envelope: dict[str, Any]) -> None:
        from azure.servicebus import ServiceBusMessage
        topic = os.getenv("SERVICEBUS_TOPIC", "hospital-events")
        with self._servicebus_client() as client, client.get_topic_sender(topic) as sender:
            sender.send_messages(ServiceBusMessage(
                json.dumps(envelope), message_id=envelope["event_id"], subject=envelope["event_type"],
                correlation_id=envelope.get("correlation_id"),
                application_properties={"event_type": envelope["event_type"], "traceparent": envelope.get("traceparent", "")}))

    def _servicebus_consume_loop(self) -> None:
        topic = os.getenv("SERVICEBUS_TOPIC", "hospital-events")
        subscription = os.getenv("SERVICEBUS_SUBSCRIPTION", self.service_name)
        while True:
            try:
                with self._servicebus_client() as client, client.get_subscription_receiver(topic, subscription) as receiver:
                    for msg in receiver:
                        envelope = json.loads(str(msg))
                        etype = envelope.get("event_type", "")
                        handlers = self.subscribers.get(etype, [])
                        if not handlers:
                            receiver.complete_message(msg)
                            continue
                        envelope["_delivery_count"] = msg.delivery_count or 1
                        try:
                            for handler in handlers:
                                handler(envelope)
                            receiver.complete_message(msg)
                        except Exception as exc:
                            if (msg.delivery_count or 1) >= MAX_DELIVERY_COUNT:
                                self._dead_letter(envelope, type(exc).__name__)
                                receiver.dead_letter_message(msg, reason="EVENT_DEAD_LETTER", error_description=type(exc).__name__)
                            else:
                                receiver.abandon_message(msg)  # Service Bus redelivers and counts the delivery
            except Exception:
                time.sleep(5.0)


event_bus = InMemoryEventBus()


def relay_outbox(db: Session, service_name: str, bus: InMemoryEventBus = event_bus) -> int:
    """Publish pending outbox rows; a row is marked sent only after the broker accepted it."""
    rows = db.query(OutboxEvent).filter(OutboxEvent.status == "pending").order_by(OutboxEvent.id).limit(50).all()
    count = 0
    for row in rows:
        envelope = json.loads(row.payload)
        if not bus.publish(envelope, service_name):
            break  # broker unavailable: keep this and later rows pending, in order
        row.status = "sent"
        row.sent_at = datetime.now(timezone.utc)
        count += 1
    if count:
        db.commit()
    return count


def start_outbox_relay(session_factory, service_name: str, interval_s: float = 2.0,
                       bus: InMemoryEventBus = event_bus) -> threading.Thread:
    """Background relay: publishes rows left pending (for example while the broker was down)."""
    def _loop() -> None:
        while True:
            time.sleep(interval_s)
            try:
                with session_factory() as db:
                    relay_outbox(db, service_name, bus)
            except Exception:
                pass

    thread = threading.Thread(target=_loop, daemon=True, name=f"outbox-relay-{service_name}")
    thread.start()
    return thread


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
        attempt = int(envelope.get("_delivery_count", MAX_DELIVERY_COUNT))
        if attempt < MAX_DELIVERY_COUNT:
            log_event(logger, "event.retry", logging.WARNING, error_code=ErrorCode.EVENT_PUBLISH_FAILED,
                      details={"event_type": etype, "attempt": attempt})
            raise  # the bus redelivers it with backoff; dead-lettered after the last attempt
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
