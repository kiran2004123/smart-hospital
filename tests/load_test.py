"""Lightweight concurrent load test verifying p95 < 800ms SLO against the live gateway."""
from __future__ import annotations

import statistics
import time
from concurrent.futures import ThreadPoolExecutor
import httpx

BASE = "http://127.0.0.1:8000"


def run_load_test(requests_count: int = 50, workers: int = 10) -> None:
    login = httpx.post(f"{BASE}/v1/auth/login", json={"username": "reception1", "password": "pass123"}, timeout=10.0)
    login.raise_for_status()
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    latencies_ms: list[float] = []
    errors = 0

    def _hit(_i: int) -> None:
        nonlocal errors
        t0 = time.perf_counter()
        r = httpx.get(f"{BASE}/v1/slots?department=Dermatology", headers=headers, timeout=10.0)
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)
        if r.status_code >= 500:
            errors += 1

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(_hit, range(requests_count)))

    latencies_ms.sort()
    p95 = latencies_ms[int(len(latencies_ms) * 0.95) - 1]
    print(f"Requests={requests_count}, Errors(5xx)={errors}, p50={statistics.median(latencies_ms):.1f}ms, p95={p95:.1f}ms (SLO < 800ms)")
    assert errors == 0
    assert p95 < 800.0


if __name__ == "__main__":
    import sys
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 200
    w = int(sys.argv[2]) if len(sys.argv) > 2 else 20
    run_load_test(requests_count=n, workers=w)
