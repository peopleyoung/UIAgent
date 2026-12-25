#!/usr/bin/env python3
"""M4 10Hz metric update stability verification script (§9 M4).

Supports short CI verification (--duration 5) and 15-minute endurance mode (--duration 900).
Verifies continuous 10Hz WebSocket metric updates with zero disconnects, zero crashes,
and bounded memory usage.
"""

from __future__ import annotations

import argparse
import asyncio
import http.client
import json
import socket
import sys
import tracemalloc
from pathlib import Path
from time import monotonic
from typing import Any

import uvicorn
import websockets

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))

from uiagent import app as app_module

SAMPLE_PATH = ROOT / "examples" / "02_定子_全局触发_TCP_算法示例版.improject"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def _import_sample(port: int, cookie: str, csrf: str) -> str:
    boundary = "----UIAgentStabilityBoundary"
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
            assert resp.status in {200, 201}, f"import failed: {resp.status}"
            return json.loads(raw.decode("utf-8"))
        finally:
            conn.close()

    data = await asyncio.to_thread(_post)
    return str(data["schemeId"])


async def run_stability(duration_seconds: float, hz: float) -> dict[str, object]:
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

    tracemalloc.start()
    try:
        scheme_id = await _import_sample(port, cookie, admin_sess.csrf_token)

        ws_uri = f"ws://127.0.0.1:{port}/ws/v1/schemes/{scheme_id}"
        interval = 1.0 / hz
        received = 0
        mem_start, _ = tracemalloc.get_traced_memory()
        deadline = monotonic() + duration_seconds

        async with websockets.connect(
            ws_uri,
            origin="http://localhost:5188",
            additional_headers={"Cookie": f"uiagent_session={cookie}"},
        ) as ws:
            welcome = json.loads(await asyncio.wait_for(ws.recv(), 5.0))
            await ws.send(json.dumps({"type": "subscribe", "topics": ["statistics"], "sinceSeq": welcome["seq"]}))
            await asyncio.sleep(0.05)

            while monotonic() < deadline:
                tick_start = monotonic()
                await app_module._broadcast({"type": "statistics.updated", "total": received + 1, "ok": received + 1, "ng": 0, "rate": 100.0})
                msg = json.loads(await asyncio.wait_for(ws.recv(), 5.0))
                assert msg["type"] == "statistics.updated"
                received += 1
                remaining = interval - (monotonic() - tick_start)
                if remaining > 0:
                    await asyncio.sleep(remaining)

        mem_end, mem_peak = tracemalloc.get_traced_memory()
        mem_growth_mb = (mem_end - mem_start) / (1024 * 1024)
        passed = received >= int(duration_seconds * hz * 0.8) and mem_growth_mb < 32.0
        return {
            "durationSeconds": duration_seconds,
            "targetHz": hz,
            "receivedMessages": received,
            "memoryGrowthMiB": round(mem_growth_mb, 3),
            "memoryPeakMiB": round(mem_peak / (1024 * 1024), 3),
            "passed": passed,
        }
    finally:
        tracemalloc.stop()
        server.should_exit = True
        await server_task


def main() -> int:
    parser = argparse.ArgumentParser(description="Run UIAgent M4 10Hz stability verification")
    parser.add_argument("--duration", type=float, default=5.0, help="Duration in seconds (use 900 for 15-minute endurance)")
    parser.add_argument("--hz", type=float, default=10.0)
    args = parser.parse_args()

    result = asyncio.run(run_stability(args.duration, args.hz))
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
