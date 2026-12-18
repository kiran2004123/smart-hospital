"""A2A (Agent2Agent) protocol layer: agent card discovery + JSON-RPC 2.0 `message/send`.

- GET  /.well-known/agent-card.json  -> AgentCard (skills = the 7 specialised agents, bearer JWT security)
- POST /a2a/{agent}                  -> JSON-RPC 2.0 request, method "message/send", returns an A2A Task
- send_a2a_message(...)              -> A2A client used by the orchestrator chains (HTTP when A2A_BASE_URL is
                                        set, otherwise the same JSON-RPC call in-process)
Input guardrails (prompt injection, red flags) run before any agent; agents needing approval return
state "input-required" so a human must approve through the orchestrator.
"""
from __future__ import annotations

import os
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request

from agents.guardrails.safety import detect_prompt_injection, detect_red_flags
from agents.specialized import AGENTS
from common.auth import CurrentUser, get_current_user
from common.service_client import outbound_headers

router = APIRouter()
A2A_PROTOCOL_VERSION = "0.3.0"


def agent_card(base_url: str) -> dict[str, Any]:
    return {
        "protocolVersion": A2A_PROTOCOL_VERSION,
        "name": "smart-hospital-orchestrator",
        "description": "Smart Hospital multi-agent orchestrator with human approval and clinical guardrails.",
        "url": f"{base_url}/a2a",
        "preferredTransport": "JSONRPC",
        "version": "1.0.0",
        "capabilities": {"streaming": False, "pushNotifications": False, "stateTransitionHistory": False},
        "securitySchemes": {"bearer": {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"}},
        "security": [{"bearer": []}],
        "defaultInputModes": ["text/plain", "application/json"],
        "defaultOutputModes": ["application/json"],
        "skills": [
            {"id": a.name, "name": a.name.replace("_", " ").title(), "description": a.description,
             "tags": [a.autonomy_level], "url": f"{base_url}/a2a/{a.name}"}
            for a in AGENTS.values()
        ],
    }


@router.get("/.well-known/agent-card.json")
def get_agent_card(request: Request) -> dict:
    return agent_card(str(request.base_url).rstrip("/"))


def _rpc_error(rpc_id: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": code, "message": message}}


@router.post("/a2a/{agent_name}")
async def a2a_jsonrpc(agent_name: str, request: Request, user: CurrentUser = Depends(get_current_user)) -> dict:
    try:
        body = await request.json()
    except ValueError:
        return _rpc_error(None, -32700, "Parse error")
    rpc_id = body.get("id")
    if body.get("jsonrpc") != "2.0" or body.get("method") != "message/send":
        return _rpc_error(rpc_id, -32601, "Method not found (supported: message/send)")
    agent = AGENTS.get(agent_name)
    if agent is None:
        return _rpc_error(rpc_id, -32001, f"Unknown agent '{agent_name}'")
    params = body.get("params") or {}
    message = params.get("message") or {}
    text = " ".join(p.get("text", "") for p in message.get("parts", []) if p.get("kind") == "text").strip()
    data = next((p.get("data") for p in message.get("parts", []) if p.get("kind") == "data"), {}) or {}
    if not text:
        return _rpc_error(rpc_id, -32602, "Invalid params: message needs a text part")

    task_id, context_id = str(uuid.uuid4()), message.get("contextId") or str(uuid.uuid4())
    if detect_prompt_injection(text):
        state, result = "rejected", {"blocked": True, "reason": "prompt_injection"}
    elif detect_red_flags(text):
        state, result = "completed", {"red_flag": True, "message": "Emergency red flag: escalate to the triage nurse now."}
    else:
        context = {**data, "auth_header": request.headers.get("authorization", ""), "caller_role": user.role}
        import anyio
        resp = await anyio.to_thread.run_sync(agent.run, text, context)  # agents do blocking service calls
        result = resp.model_dump()
        state = "input-required" if resp.needs_approval else "completed"
    return {
        "jsonrpc": "2.0",
        "id": rpc_id,
        "result": {
            "kind": "task",
            "id": task_id,
            "contextId": context_id,
            "status": {"state": state},
            "artifacts": [{"artifactId": str(uuid.uuid4()), "name": f"{agent_name}-result", "parts": [{"kind": "data", "data": result}]}],
            "metadata": {"agent": agent_name, "requested_by_role": user.role},
        },
    }


def send_a2a_message(agent_name: str, text: str, data: dict[str, Any] | None = None, auth_header: str = "") -> dict[str, Any]:
    """A2A client: send `message/send` to another agent and return the Task."""
    payload = {
        "jsonrpc": "2.0",
        "id": str(uuid.uuid4()),
        "method": "message/send",
        "params": {"message": {"role": "user", "messageId": str(uuid.uuid4()), "kind": "message",
                               "parts": [{"kind": "text", "text": text}, {"kind": "data", "data": data or {}}]}},
    }
    headers = outbound_headers(auth_header)
    base = os.getenv("A2A_BASE_URL", "").rstrip("/")
    if base:
        import httpx
        resp = httpx.post(f"{base}/a2a/{agent_name}", json=payload, headers=headers, timeout=30.0)
    else:
        from fastapi.testclient import TestClient
        from agents.orchestrator.app.main import app
        resp = TestClient(app).post(f"/a2a/{agent_name}", json=payload, headers=headers)
    body = resp.json()
    if resp.status_code != 200 or "error" in body:
        raise ValueError(f"A2A call to {agent_name} failed: {body.get('error') or resp.status_code}")
    return body["result"]
