"""Generate all 6 Grafana Dashboard JSON files required by Section 7.6."""
from __future__ import annotations

import json
from pathlib import Path

OUT_DIR = Path(__file__).parent / "grafana" / "provisioning" / "dashboards" / "json"
OUT_DIR.mkdir(parents=True, exist_ok=True)


def _panel(pid: int, title: str, expr: str, x: int, y: int, w: int = 12, h: int = 8, ptype: str = "timeseries") -> dict:
    return {
        "id": pid,
        "type": ptype,
        "title": title,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "datasource": {"type": "prometheus", "uid": "prometheus"},
        "targets": [{"refId": "A", "expr": expr, "legendFormat": "{{service}} {{agent}} {{event_type}} {{reason}}"}],
    }


def _dashboard(uid: str, title: str, panels: list[dict]) -> dict:
    return {
        "uid": uid,
        "title": title,
        "schemaVersion": 39,
        "version": 1,
        "refresh": "10s",
        "time": {"from": "now-1h", "to": "now"},
        "panels": panels,
    }


DASHBOARDS = {
    "01_platform_health.json": _dashboard("sh-platform-health", "1. Platform and Service Health", [
        _panel(1, "Service Up Status", 'up{job="smart-hospital"}', 0, 0, 8, 8, "stat"),
        _panel(2, "SLO: Availability >= 99.5%", 'avg(up{job="smart-hospital"}) * 100', 8, 0, 8, 8, "gauge"),
        _panel(3, "Request Rate by Service (req/s)", 'sum(rate(http_requests_total[1m])) by (service)', 16, 0, 8, 8),
        _panel(4, "5xx Failure Rate by Service (SLO < 1%)", 'sum(rate(http_requests_total{status=~"5.."}[5m])) by (service)', 0, 8),
        _panel(5, "p95 Latency (ms) by Service (SLO < 800ms)", 'histogram_quantile(0.95, sum(rate(http_request_duration_ms_bucket[5m])) by (le, service))', 12, 8),
    ]),
    "02_api_dependency_perf.json": _dashboard("sh-api-perf", "2. API and Dependency Performance", [
        _panel(1, "p95 Latency by Route (ms)", 'histogram_quantile(0.95, sum(rate(http_request_duration_ms_bucket[5m])) by (le, route))', 0, 0),
        _panel(2, "Requests by Route", 'sum(rate(http_requests_total[1m])) by (route, method)', 12, 0),
        _panel(3, "4xx/5xx Errors by Route", 'sum(rate(http_requests_total{status=~"4..|5.."}[5m])) by (route, status)', 0, 8, 24, 8),
    ]),
    "03_clinical_operations.json": _dashboard("sh-clinical-ops", "3. Clinical Operations", [
        _panel(1, "Appointments Booked", 'sum(sh_appointments_booked_total) by (channel, department)', 0, 0, 12, 8, "stat"),
        _panel(2, "Critical Lab Alerts", 'sum(sh_lab_critical_alerts_total) by (status)', 12, 0, 12, 8, "stat"),
        _panel(3, "Bed Occupancy Ratio by Ward", 'sh_beds_occupancy_ratio', 0, 8, 12, 8, "gauge"),
        _panel(4, "Prescriptions & Low Stock Alerts", 'sum(sh_prescriptions_issued_total) or sum(sh_pharmacy_stock_low_total)', 12, 8),
    ]),
    "04_messaging_workflow.json": _dashboard("sh-messaging", "4. Messaging and Workflow", [
        _panel(1, "Events Published", 'sum(rate(sh_events_published_total[5m])) by (event_type)', 0, 0),
        _panel(2, "Events Consumed", 'sum(rate(sh_events_consumed_total[5m])) by (event_type)', 12, 0),
        _panel(3, "Dead-Lettered Events", 'sum(sh_events_dead_lettered_total) by (event_type, service)', 0, 8, 8, 8, "stat"),
        _panel(4, "SLO: Event Delivery Without DLQ >= 99.9%", '(1 - (sum(sh_events_dead_lettered_total) / clamp_min(sum(sh_events_published_total), 1))) * 100', 8, 8, 8, 8, "gauge"),
        _panel(5, "Event End-to-End Latency p95 (ms)", 'histogram_quantile(0.95, sum(rate(sh_events_latency_ms_bucket[5m])) by (le, event_type))', 16, 8, 8, 8),
    ]),
    "05_agents_llm.json": _dashboard("sh-agents-llm", "5. Agents and LLM", [
        _panel(1, "Agent Runs by Agent & Status", 'sum(sh_agent_runs_total) by (agent, status)', 0, 0),
        _panel(2, "Agent Duration p95 (ms)", 'histogram_quantile(0.95, sum(rate(sh_agent_duration_ms_bucket[5m])) by (le, agent))', 12, 0),
        _panel(3, "Guardrail Blocks by Rule", 'sum(sh_agent_guardrail_blocks_total) by (agent, rule)', 0, 8),
        _panel(4, "Human Approvals & LLM Errors", 'sum(sh_agent_approvals_total) by (agent, outcome)', 12, 8),
    ]),
    "06_security_audit.json": _dashboard("sh-security-audit", "6. Security and Audit", [
        _panel(1, "Auth & 403 Failures by Reason", 'sum(sh_auth_failures_total) by (reason, service)', 0, 0),
        _panel(2, "401 / 403 HTTP Responses", 'sum(rate(http_requests_total{status=~"401|403"}[5m])) by (service, status)', 12, 0),
    ]),
}

for fname, data in DASHBOARDS.items():
    (OUT_DIR / fname).write_text(json.dumps(data, indent=2), encoding="utf-8")
    print(f"Wrote {fname}")
