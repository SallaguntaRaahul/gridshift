"""Closed-loop load test: N concurrent clients hammer one endpoint for T seconds.

Usage: uv run python scripts/loadtest.py --url http://localhost:8000 --concurrency 32 --seconds 20
Reports p50/p95/p99 latency and throughput for /v1/schedule and /v1/forecast/{ba}.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import random
import time

import httpx
import numpy as np


async def _client_loop(client: httpx.AsyncClient, make_req, stop: float, lat: list[float], errors: list[int]) -> None:
    while time.perf_counter() < stop:
        method, path, body = make_req()
        t0 = time.perf_counter()
        r = await client.request(method, path, json=body)
        lat.append(time.perf_counter() - t0)
        if r.status_code != 200:
            errors.append(r.status_code)


async def run(url: str, name: str, make_req, concurrency: int, seconds: float) -> dict[str, object]:
    lat: list[float] = []
    errors: list[int] = []
    limits = httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency)
    async with httpx.AsyncClient(base_url=url, limits=limits, timeout=10) as client:
        for _ in range(20):  # warm-up: fill the cache, open connections
            m, p, b = make_req()
            await client.request(m, p, json=b)
        start = time.perf_counter()
        stop = start + seconds
        await asyncio.gather(*(_client_loop(client, make_req, stop, lat, errors) for _ in range(concurrency)))
        elapsed = time.perf_counter() - start
    a = np.array(lat) * 1000
    return {
        "endpoint": name,
        "concurrency": concurrency,
        "seconds": round(elapsed, 1),
        "requests": len(a),
        "errors": len(errors),
        "rps": round(len(a) / elapsed, 1),
        "p50_ms": round(float(np.percentile(a, 50)), 2),
        "p95_ms": round(float(np.percentile(a, 95)), 2),
        "p99_ms": round(float(np.percentile(a, 99)), 2),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--concurrency", type=int, default=32)
    ap.add_argument("--seconds", type=float, default=20)
    args = ap.parse_args()

    forecast = httpx.get(f"{args.url}/v1/forecast/CISO").json()
    horizon_end = forecast["points"][-1]["valid_at"]

    def sched():
        return (
            "POST",
            "/v1/schedule",
            {
                "ba": "CISO",
                "duration_hours": random.choice([1, 2, 4, 8]),
                "deadline": horizon_end,
                "risk": random.choice(["p50", "p90"]),
            },
        )

    def fc():
        return ("GET", "/v1/forecast/CISO", None)

    results = [
        asyncio.run(run(args.url, "POST /v1/schedule", sched, args.concurrency, args.seconds)),
        asyncio.run(run(args.url, "GET /v1/forecast/{ba}", fc, args.concurrency, args.seconds)),
    ]
    env = {"python": platform.python_version(), "machine": platform.machine(), "system": platform.system()}
    print(json.dumps({"env": env, "results": results}, indent=2))


if __name__ == "__main__":
    main()
