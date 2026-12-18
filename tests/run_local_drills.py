"""Live failure drills against real infrastructure (Docker Redis + a real lab-service process).

Drill 1 - dependency outage: lab-service is killed mid-traffic; callers get fast 503s from the circuit breaker
          instead of hanging; after restart the breaker half-opens and traffic recovers.
Drill 5 - event pipeline outage on Redis Streams:
          5a consumer down while events are published -> nothing lost when it returns
          5b poison event -> 3 deliveries with backoff -> dead-letter stream
          5c broker (Redis) stopped -> outbox rows stay pending -> published after Redis returns
Writes docs/drill_evidence/local_drills.json. Run: python tests/run_local_drills.py
"""
from __future__ import annotations

import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="sh_drills_"))
sys.path.insert(0, str(ROOT))
REDIS_PORT, LAB_PORT, REDIS_NAME = 16380, 18006, "sh-drill-redis"
os.environ.setdefault("JWT_SECRET", secrets.token_hex(32))  # throwaway key for this run only
os.environ["REDIS_URL"] = f"redis://127.0.0.1:{REDIS_PORT}/0"
os.environ["EVENT_RETRY_BASE_DELAY_S"] = "0.05"
os.environ["SERVICE_NAME"] = "drill-consumer"
os.environ["LAB_URL"] = f"http://127.0.0.1:{LAB_PORT}"
os.environ["BILLING_DB_URL"] = f"sqlite:///{TMP / 'billing.db'}"


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sh(*args: str) -> str:
    return subprocess.run(args, capture_output=True, text=True, check=False).stdout.strip()


def wait_port(port: int, up: bool, timeout: float = 30.0) -> float:
    start = time.time()
    while time.time() - start < timeout:
        with socket.socket() as s:
            s.settimeout(0.5)
            is_up = s.connect_ex(("127.0.0.1", port)) == 0
        if is_up == up:
            return time.time() - start
        time.sleep(0.2)
    raise TimeoutError(f"port {port} did not become {'up' if up else 'down'}")


def drill_5() -> dict:
    import redis
    from common.events import InMemoryEventBus, enqueue_outbox, relay_outbox
    from common.db import OutboxEvent

    out: dict = {"started": now()}
    sh("docker", "rm", "-f", REDIS_NAME)
    sh("docker", "run", "-d", "--name", REDIS_NAME, "-p", f"127.0.0.1:{REDIS_PORT}:6379", "redis:7-alpine")
    wait_port(REDIS_PORT, True)
    time.sleep(1.0)
    r = redis.Redis(port=REDIS_PORT, decode_responses=True)

    # 5a consumer down while 20 events are published
    bus = InMemoryEventBus()
    got: list[str] = []
    bus.subscribe("AppointmentBooked", lambda env: got.append(env["event_id"]))
    sent = [f"drill-a-{i}" for i in range(20)]
    for eid in sent:
        assert bus.publish({"event_id": eid, "event_type": "AppointmentBooked", "occurred_at": now()}, "appointment-service")
    t0 = time.time()
    bus.start_redis_listener()  # consumer comes back
    while len(got) < len(sent) and time.time() - t0 < 30:
        time.sleep(0.1)
    out["5a_consumer_outage"] = {"published_while_down": len(sent), "delivered_after_restart": len(set(got) & set(sent)),
                                 "lost": len(set(sent) - set(got)), "drain_seconds": round(time.time() - t0, 2)}

    # 5b poison event
    attempts: list[int] = []

    def poison(env):
        attempts.append(env["_delivery_count"])
        raise RuntimeError("handler bug")

    bus.subscribe("LabResultReady", poison)
    bus._listener_started = False  # restart listener so it reads the new stream
    bus.start_redis_listener()
    bus.publish({"event_id": "drill-poison-1", "event_type": "LabResultReady"}, "lab-service")
    t0 = time.time()
    while r.xlen("sh:dlq:LabResultReady") < 1 and time.time() - t0 < 60:
        time.sleep(0.25)
    out["5b_poison_event"] = {"delivery_attempts": sorted(set(attempts)), "dead_lettered": r.xlen("sh:dlq:LabResultReady"),
                              "seconds_to_dlq": round(time.time() - t0, 2)}

    # 5c broker down: outbox keeps rows pending, relay publishes them after recovery
    from services.billing.app.main import SessionLocal
    sh("docker", "stop", REDIS_NAME)
    wait_port(REDIS_PORT, False)
    with SessionLocal() as db:
        for i in range(5):
            enqueue_outbox(db, event_type="InvoiceGenerated", producer="billing-service", patient_id="PAT-1001", data={"invoice_id": f"INV-DRILL-{i}"})
        db.commit()
        published_while_down = relay_outbox(db, "billing-service", InMemoryEventBus())
        pending_while_down = db.query(OutboxEvent).filter(OutboxEvent.status == "pending").count()
    t_down = time.time()
    sh("docker", "start", REDIS_NAME)
    wait_port(REDIS_PORT, True)
    time.sleep(1.0)
    with SessionLocal() as db:
        published_after = relay_outbox(db, "billing-service", InMemoryEventBus())
        pending_after = db.query(OutboxEvent).filter(OutboxEvent.status == "pending").count()
    out["5c_broker_outage"] = {"published_while_down": published_while_down, "pending_while_down": pending_while_down,
                               "published_after_recovery": published_after, "pending_after_recovery": pending_after,
                               "stream_length_after": r.xlen("sh:events:InvoiceGenerated"),
                               "recovery_seconds": round(time.time() - t_down, 2)}
    sh("docker", "rm", "-f", REDIS_NAME)
    out["finished"] = now()
    return out


def drill_1() -> dict:
    from common import service_client
    from common.errors import PlatformError
    from common.resilience import CircuitBreaker
    from common.auth import create_access_token

    service_client.BREAKERS["lab"] = CircuitBreaker(failure_threshold=5, reset_timeout_s=5.0)
    auth = f"Bearer {create_access_token('drill-doctor', 'doctor')}"
    env = {**os.environ, "SERVICE_NAME": "lab-service", "LAB_DB_URL": f"sqlite:///{TMP / 'lab.db'}"}
    env.pop("REDIS_URL", None)

    def start_lab():
        p = subprocess.Popen([sys.executable, "-m", "uvicorn", "services.lab.app.main:app", "--port", str(LAB_PORT)],
                             cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        wait_port(LAB_PORT, True)
        return p

    def call() -> tuple[str, float]:
        t = time.perf_counter()
        try:
            resp = service_client.call_service("lab", "GET", "/v1/lab/orders", auth_header=auth, timeout=1.0, base_delay_s=0.05)
            return str(resp.status_code), (time.perf_counter() - t) * 1000
        except PlatformError as exc:
            return f"{exc.status_code} {exc.error_code}", (time.perf_counter() - t) * 1000

    out: dict = {"started": now()}
    lab = start_lab()
    out["before"] = [call()[0] for _ in range(3)]
    lab.terminate(); lab.wait(10)
    wait_port(LAB_PORT, False)
    during = [call() for _ in range(6)]
    out["during_outage"] = [{"result": r, "ms": round(ms, 1)} for r, ms in during]
    out["breaker_open"] = service_client.BREAKERS["lab"].opened_at is not None
    t_restart = time.time()
    lab = start_lab()
    time.sleep(max(0.0, 5.2 - (time.time() - t_restart)))  # breaker reset timeout
    out["after_recovery"] = [call()[0] for _ in range(3)]
    out["recovery_seconds"] = round(time.time() - t_restart, 2)
    lab.terminate(); lab.wait(10)
    out["finished"] = now()
    return out


if __name__ == "__main__":
    results = {"drill_1_dependency_outage": drill_1(), "drill_5_event_pipeline_outage": drill_5()}
    dest = ROOT / "docs" / "drill_evidence" / "local_drills.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(json.dumps(results, indent=2))
