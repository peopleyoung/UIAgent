#!/usr/bin/env python3
"""M4 same-host performance baseline benchmark script (§9 M4).

Collects:
  - >=1000 API latency samples (excluding LLM & OpenCV) -> asserts p95 < 250 ms
  - >=1000 WS metric delivery latency samples -> asserts p95 < 100 ms
  - >=100 1MP JPEG/WebP frame request latency samples -> asserts p95 < 500 ms

Outputs JSON and Markdown summary reports.
"""

from __future__ import annotations

import argparse
import asyncio
import http.client
import json
import math
import socket
import sys
from pathlib import Path
from time import perf_counter
from typing import Any

import cv2
import numpy as np
import uvicorn
import websockets

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))

from uiagent import app as app_module

SAMPLE_PATH = ROOT / "examples" / "02_定子_全局触发_TCP_算法示例版.improject"


def _percentile(samples: list[float], pct: float) -> float:
    ordered = sorted(samples)
    if not ordered:
        return 0.0
    idx = min(len(ordered) - 1, max(0, math.ceil(len(ordered) * pct / 100.0) - 1))
    return ordered[idx]


def _stats(samples: list[float], threshold_ms: float) -> dict[str, Any]:
    p50 = _percentile(samples, 50.0)
    p95 = _percentile(samples, 95.0)
    mx = max(samples) if samples else 0.0
    return {
        "count": len(samples),
        "p50Ms": round(p50, 3),
        "p95Ms": round(p95, 3),
        "maxMs": round(mx, 3),
        "thresholdP95Ms": threshold_ms,
        "passed": p95 < threshold_ms,
    }


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _http_get_sync(port: int, path: str, cookie: str) -> int:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10.0)
    try:
        conn.request("GET", path, headers={"Cookie": f"uiagent_session={cookie}"})
        resp = conn.getresponse()
        resp.read()
        return resp.status
    finally:
        conn.close()


async def _import_sample(port: int, cookie: str, csrf: str) -> str:
    boundary = "----UIAgentBenchBoundary"
    file_bytes = SAMPLE_PATH.read_bytes()
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{SAMPLE_PATH.name}"\r\n'
        "Content-Type: application/json\r\n\r\n"
    ).encode() + file_bytes + f"\r\n--{boundary}--\r\n".encode()

    def _post() -> dict[str, Any]:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30.0)
        try:
            conn.request(
                "POST",
                "/api/v1/schemes/import",
                body=body,
                headers={
                    "Content-Type": f"multipart/form-data; boundary={boundary}",
                    "Cookie": f"uiagent_session={cookie}",
                    "X-CSRF-Token": csrf,
                },
            )
            resp = conn.getresponse()
            raw = resp.read()
            assert resp.status in {200, 201}, f"import failed: {resp.status} {raw[:200]!r}"
            return json.loads(raw.decode("utf-8"))
        finally:
            conn.close()

    data = await asyncio.to_thread(_post)
    return str(data["schemeId"])


async def run_benchmark(api_samples: int, ws_samples: int, frame_samples: int) -> dict[str, Any]:
    port = _free_port()
    config = uvicorn.Config(
        app_module.app,
        host="127.0.0.1",
        port=port,
        lifespan="off",
        log_level="error",
        ws="websockets-sansio",
    )
    server = uvicorn.Server(config)
    server_task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.02)

    admin_sess = app_module.sessions.create("admin")
    cookie = admin_sess.cookie_token

    try:
        scheme_id = await _import_sample(port, cookie, admin_sess.csrf_token)

        # 1. API latency samples (excluding LLM & OpenCV)
        api_latencies: list[float] = []
        endpoints = [
            "/api/v1/health",
            "/api/v1/ready",
            "/api/v1/variables",
            "/api/v1/queues",
        ]

        def _measure_api() -> list[float]:
            out: list[float] = []
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10.0)
            try:
                for i in range(api_samples):
                    ep = endpoints[i % len(endpoints)]
                    t0 = perf_counter()
                    conn.request("GET", ep, headers={"Cookie": f"uiagent_session={cookie}"})
                    resp = conn.getresponse()
                    resp.read()
                    assert resp.status == 200, f"{ep} -> {resp.status}"
                    out.append((perf_counter() - t0) * 1000.0)
            finally:
                conn.close()
            return out

        api_latencies = await asyncio.to_thread(_measure_api)

        # 2. WS metric delivery latency samples
        ws_latencies: list[float] = []
        ws_uri = f"ws://127.0.0.1:{port}/ws/v1/schemes/{scheme_id}"
        async with websockets.connect(
            ws_uri,
            origin="http://localhost:5188",
            additional_headers={"Cookie": f"uiagent_session={cookie}"},
        ) as ws:
            welcome = json.loads(await asyncio.wait_for(ws.recv(), 5.0))
            await ws.send(json.dumps({"type": "subscribe", "topics": ["statistics"], "sinceSeq": welcome["seq"]}))
            await asyncio.sleep(0.05)
            for i in range(ws_samples):
                t0 = perf_counter()
                await app_module._broadcast({"type": "statistics.updated", "total": i + 1, "ok": i + 1, "ng": 0, "rate": 100.0})
                raw = await asyncio.wait_for(ws.recv(), 5.0)
                msg = json.loads(raw)
                assert msg["type"] == "statistics.updated"
                ws_latencies.append((perf_counter() - t0) * 1000.0)

        # 3. 1MP (1024x1024) JPEG/WebP frame request latency samples
        img_arr = np.zeros((1024, 1024, 3), dtype=np.uint8)
        cv2.circle(img_arr, (512, 512), 200, (180, 220, 255), 4)
        frame_id = app_module.frame_store.add(img_arr, source="synthetic", flow_id="bench").frame_id

        def _measure_frames() -> list[float]:
            out: list[float] = []
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10.0)
            try:
                for i in range(frame_samples):
                    fmt = "jpeg" if i % 2 == 0 else "webp"
                    t0 = perf_counter()
                    conn.request("GET", f"/api/v1/frames/{frame_id}?format={fmt}", headers={"Cookie": f"uiagent_session={cookie}"})
                    resp = conn.getresponse()
                    resp.read()
                    assert resp.status == 200, f"frame -> {resp.status}"
                    out.append((perf_counter() - t0) * 1000.0)
            finally:
                conn.close()
            return out

        frame_latencies = await asyncio.to_thread(_measure_frames)
    finally:
        server.should_exit = True
        await server_task

    api_stat = _stats(api_latencies, 250.0)
    ws_stat = _stats(ws_latencies, 100.0)
    frame_stat = _stats(frame_latencies, 500.0)
    return {
        "load": {"apiSamples": api_samples, "wsSamples": ws_samples, "frameSamples": frame_samples, "frameResolution": "1024x1024"},
        "api": api_stat,
        "ws": ws_stat,
        "frame1MP": frame_stat,
        "allPassed": bool(api_stat["passed"] and ws_stat["passed"] and frame_stat["passed"]),
    }


def format_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# UIAgent M4 Same-Host Performance Baseline Report",
        "",
        f"- Load: API={report['load']['apiSamples']}, WS={report['load']['wsSamples']}, 1MP Frames={report['load']['frameSamples']} ({report['load']['frameResolution']})",
        f"- Overall: **{'PASS' if report['allPassed'] else 'FAIL'}**",
        "",
        "| Metric | Samples | p50 (ms) | p95 (ms) | max (ms) | Threshold p95 (ms) | Result |",
        "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for label, key in [("API (non-LLM/CV)", "api"), ("WS Metric Delivery", "ws"), ("1MP JPEG/WebP Frame", "frame1MP")]:
        s = report[key]
        lines.append(
            f"| {label} | {s['count']} | {s['p50Ms']} | {s['p95Ms']} | {s['maxMs']} | < {s['thresholdP95Ms']} | {'PASS' if s['passed'] else 'FAIL'} |"
        )
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Run UIAgent M4 performance baseline benchmark")
    parser.add_argument("--api-samples", type=int, default=1000)
    parser.add_argument("--ws-samples", type=int, default=1000)
    parser.add_argument("--frame-samples", type=int, default=100)
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument("--md-out", type=Path, default=None)
    args = parser.parse_args()

    report = asyncio.run(run_benchmark(args.api_samples, args.ws_samples, args.frame_samples))
    md = format_markdown(report)
    print(md)
    if args.json_out is not None:
        args.json_out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if args.md_out is not None:
        args.md_out.write_text(md, encoding="utf-8")
    return 0 if report["allPassed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
