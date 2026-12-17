"""Local API Gateway mirroring Azure API Management (JWT check, rate limit, correlation-id, proxy)."""
from __future__ import annotations

import os
import time
import uuid
from collections import defaultdict
import httpx
from fastapi import Request, Response
from fastapi.responses import HTMLResponse
from opentelemetry import propagate

from common.auth import decode_access_token
from common.errors import ErrorCode, PlatformError
from common.resilience import CircuitBreaker, with_retry_and_timeout
from common.logging import trace_id_ctx
from common.service_factory import create_service_app

SERVICE_NAME = "api-gateway"
app = create_service_app(SERVICE_NAME, title="Smart Hospital API Gateway")
_BREAKERS: dict[str, CircuitBreaker] = {}  # one breaker per downstream service

ROUTE_MAP = {
    "/v1/auth": os.getenv("IDENTITY_URL", "http://identity-service:8001"),
    "/v1/roles": os.getenv("IDENTITY_URL", "http://identity-service:8001"),
    "/v1/patients": os.getenv("PATIENT_URL", "http://patient-service:8002"),
    "/v1/doctors": os.getenv("DOCTOR_URL", "http://doctor-staff-service:8003"),
    "/v1/slots": os.getenv("DOCTOR_URL", "http://doctor-staff-service:8003"),
    "/v1/appointments": os.getenv("APPOINTMENT_URL", "http://appointment-service:8004"),
    "/v1/waiting-list": os.getenv("APPOINTMENT_URL", "http://appointment-service:8004"),
    "/v1/encounters": os.getenv("EMR_URL", "http://emr-service:8005"),
    "/v1/prescriptions": os.getenv("EMR_URL", "http://emr-service:8005"),
    "/v1/lab": os.getenv("LAB_URL", "http://lab-service:8006"),
    "/v1/pharmacy": os.getenv("PHARMACY_URL", "http://pharmacy-service:8007"),
    "/v1/dispense": os.getenv("PHARMACY_URL", "http://pharmacy-service:8007"),
    "/v1/stock": os.getenv("PHARMACY_URL", "http://pharmacy-service:8007"),
    "/v1/invoices": os.getenv("BILLING_URL", "http://billing-service:8008"),
    "/v1/claims": os.getenv("BILLING_URL", "http://billing-service:8008"),
    "/v1/admissions": os.getenv("BED_URL", "http://bed-ward-service:8009"),
    "/v1/beds": os.getenv("BED_URL", "http://bed-ward-service:8009"),
    "/v1/notifications": os.getenv("NOTIFICATION_URL", "http://notification-service:8010"),
    "/v1/agent": os.getenv("ORCHESTRATOR_URL", "http://orchestrator-agent:8020"),
}

_RATE_BUCKET: dict[str, list[float]] = defaultdict(list)
RATE_LIMIT_PER_MIN = int(os.getenv("GATEWAY_RATE_LIMIT", "120"))


@app.get("/", response_class=HTMLResponse)
def demo_ui() -> str:
    return """<!doctype html>
<html><head><title>Smart Hospital Platform</title>
<style>body{font-family:system-ui;max-width:860px;margin:2rem auto;padding:0 1rem;background:#0f172a;color:#e2e8f0}
.card{background:#1e293b;padding:1rem;border-radius:10px;margin-bottom:1rem}input,select,button{padding:.5rem;margin:.25rem;border-radius:6px;border:1px solid #334155;background:#0f172a;color:#fff}
button{background:#2563eb;border:none;cursor:pointer}pre{background:#020617;padding:1rem;border-radius:8px;overflow:auto}</style></head>
<body><h1>CityCare Smart Hospital Platform</h1>
<div class="card"><h3>1. Sign In (Synthetic Persona)</h3>
<select id="user"><option value="patient1">patient1 (Patient)</option><option value="doctor1">doctor1 (Doctor)</option>
<option value="nurse1">nurse1 (Nurse)</option><option value="reception1">reception1 (Receptionist)</option>
<option value="pharma1">pharma1 (Pharmacist)</option><option value="billing1">billing1 (Billing)</option></select>
<button onclick="login()">Login</button> <span id="authStatus">Not signed in</span></div>
<div class="card"><h3>2. AI Agent Chat (Orchestrator)</h3>
<input id="q" style="width:70%" placeholder="e.g. I need a skin doctor tomorrow morning" />
<button onclick="chat()">Send</button>
<button onclick="approve()" id="appBtn" style="display:none;background:#16a34a">Approve Pending Action</button>
<pre id="out"></pre></div>
<script>
let token='', lastThread='';
async function login(){
  const u=document.getElementById('user').value;
  const r=await fetch('/v1/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:u,password:'pass123'})});
  const d=await r.json(); token=d.access_token||'';
  document.getElementById('authStatus').innerText=token?('Signed in as '+d.role):'Login failed';
}
async function chat(){
  const q=document.getElementById('q').value;
  const r=await fetch('/v1/agent/chat',{method:'POST',headers:{'Content-Type':'application/json','Authorization':'Bearer '+token},body:JSON.stringify({query:q})});
  const d=await r.json(); lastThread=d.thread_id||'';
  document.getElementById('appBtn').style.display=d.waiting_approval?'inline-block':'none';
  document.getElementById('out').innerText=JSON.stringify(d,null,2);
}
async function approve(){
  const r=await fetch('/v1/agent/approvals/'+lastThread,{method:'POST',headers:{'Content-Type':'application/json','Authorization':'Bearer '+token},body:JSON.stringify({approved:true,reason:'UI approval'})});
  document.getElementById('out').innerText=JSON.stringify(await r.json(),null,2);
  document.getElementById('appBtn').style.display='none';
}
</script></body></html>"""


@app.api_route("/{full_path:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def gateway_proxy(full_path: str, request: Request) -> Response:
    path = f"/{full_path}"
    target_base = next((base for prefix, base in ROUTE_MAP.items() if path.startswith(prefix)), None)
    if not target_base:
        raise PlatformError(404, ErrorCode.NOT_FOUND, f"No route for {path}")

    # Rate limit by client IP
    now = time.monotonic()
    client_ip = request.client.host if request.client else "unknown"
    _RATE_BUCKET[client_ip] = [t for t in _RATE_BUCKET[client_ip] if now - t < 60.0]
    if len(_RATE_BUCKET[client_ip]) >= RATE_LIMIT_PER_MIN:
        raise PlatformError(429, ErrorCode.LLM_RATE_LIMIT, "Gateway rate limit exceeded")
    _RATE_BUCKET[client_ip].append(now)

    # Validate JWT on protected paths
    if not path.startswith("/v1/auth/login"):
        auth_hdr = request.headers.get("authorization", "")
        if not auth_hdr.lower().startswith("bearer "):
            raise PlatformError(401, ErrorCode.AUTH_INVALID, "Bearer token required at gateway")
        decode_access_token(auth_hdr.split(" ", 1)[1].strip())

    corr_id = request.headers.get("x-correlation-id") or f"c-{uuid.uuid4().hex[:8]}"
    headers = dict(request.headers)
    headers["x-correlation-id"] = corr_id
    propagate.inject(headers)
    if "traceparent" not in headers:
        tid = trace_id_ctx.get("") or uuid.uuid4().hex
        headers["traceparent"] = f"00-{tid}-{uuid.uuid4().hex[:16]}-01"
    headers.pop("host", None)

    url = f"{target_base}{path}"
    if request.url.query:
        url = f"{url}?{request.url.query}"
    body = await request.body()
    breaker = _BREAKERS.setdefault(target_base, CircuitBreaker(failure_threshold=5, reset_timeout_s=30.0))

    async def _forward() -> httpx.Response:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.request(request.method, url, headers=headers, content=body)
        if r.status_code in (502, 503, 504):
            raise httpx.TransportError(f"upstream {r.status_code}")
        return r

    # breaker open -> 503 straight away; GET is safe to repeat so it is retried with backoff,
    # writes are sent once (no double booking)
    resp = await with_retry_and_timeout(_forward, retries=2 if request.method == "GET" else 0,
                                        timeout_s=15.0, breaker=breaker)
    return Response(content=resp.content, status_code=resp.status_code, media_type=resp.headers.get("content-type"))
