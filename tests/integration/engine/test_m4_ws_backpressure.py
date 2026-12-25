"""M4 WebSocket control frames, ring-buffer stream.gap resync, and 1013 slow-consumer backpressure tests."""

from __future__ import annotations

import asyncio
import json
import socket
from pathlib import Path
from typing import Any

import uvicorn
import websockets
from uiagent import app as app_module
from uiagent.ws_hub import MAX_OUTBOUND_BYTES, MAX_OUTBOUND_MESSAGES, WSClientQueue
from websockets.exceptions import ConnectionClosed

SAMPLE_PATH = Path(__file__).resolve().parents[3] / "examples" / "02_定子_全局触发_TCP_算法示例版.improject"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def _start_server() -> tuple[uvicorn.Server, asyncio.Task[None], int]:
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
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.02)
    return server, task, port


async def _stop_server(server: uvicorn.Server, task: asyncio.Task[None]) -> None:
    server.should_exit = True
    await task


def _ensure_scheme_imported() -> str:
    if app_module.scheme is None:
        from fastapi.testclient import TestClient

        operator_sess = app_module.sessions.create("operator")
        with TestClient(app_module.app) as client:
            client.cookies.set("uiagent_session", operator_sess.cookie_token)
            res = client.post(
                "/api/v1/schemes/import",
                files={"file": (SAMPLE_PATH.name, SAMPLE_PATH.read_bytes(), "application/json")},
                headers={"X-CSRF-Token": operator_sess.csrf_token},
            )
            assert res.status_code in {200, 201}, res.text
    assert app_module.scheme is not None
    return app_module.scheme.scheme_id


def test_ws_queue_unit_limits_and_coalescing() -> None:
    q = WSClientQueue(max_messages=4, max_bytes=1024)
    assert q.enqueue({"type": "statistics.updated", "seq": 1, "total": 1})
    assert q.enqueue({"type": "engine.state", "seq": 2, "state": "Running"})
    assert q.enqueue({"type": "engine.state", "seq": 3, "state": "Running"})
    assert q.enqueue({"type": "engine.state", "seq": 4, "state": "Running"})
    # Coalesceable statistics.updated should replace seq 1 instead of overflowing
    assert q.enqueue({"type": "statistics.updated", "seq": 5, "total": 2})
    assert not q.overflowed
    assert q.size == 4
    # Non-coalesceable 5th message overflows
    assert not q.enqueue({"type": "engine.state", "seq": 6, "state": "Idle"})
    assert q.overflowed
    assert q.overflow_gap is not None
    assert q.overflow_gap["type"] == "stream.gap"
    assert q.overflow_gap["reason"] == "slow_consumer_queue_messages"


def test_ws_control_frames_contract() -> None:
    """Verify welcome, subscribe, unsubscribe, ack, and heartbeat control frames."""
    scheme_id = _ensure_scheme_imported()
    session = app_module.sessions.create("operator")

    async def run() -> None:
        server, task, port = await _start_server()
        try:
            uri = f"ws://127.0.0.1:{port}/ws/v1/schemes/{scheme_id}"
            headers = {"Cookie": f"uiagent_session={session.cookie_token}"}
            async with websockets.connect(uri, origin="http://localhost:5188", additional_headers=headers) as ws:
                welcome = json.loads(await asyncio.wait_for(ws.recv(), 5.0))
                assert welcome["type"] == "welcome"
                for key in ("connectionId", "sessionId", "seq", "schemeRevision", "parameterRevision", "statsEpoch", "manifestRevision", "serverTime"):
                    assert key in welcome

                await ws.send(json.dumps({
                    "type": "subscribe",
                    "topics": ["engine", "statistics"],
                    "clientId": "00000000-0000-4000-8000-000000000001",
                    "sinceSeq": welcome["seq"],
                }))

                # Heartbeat
                await ws.send(json.dumps({"type": "heartbeat"}))
                hb = json.loads(await asyncio.wait_for(ws.recv(), 5.0))
                assert hb["type"] == "heartbeat"
                assert "serverTime" in hb and "deadline" in hb and isinstance(hb["seq"], int)

                # Ack
                await ws.send(json.dumps({"type": "ack", "clientSeq": welcome["seq"]}))
                ack = json.loads(await asyncio.wait_for(ws.recv(), 5.0))
                assert ack["type"] == "ack"
                assert ack["clientSeq"] == welcome["seq"]
                assert isinstance(ack["seq"], int)

                # Unsubscribe from statistics
                await ws.send(json.dumps({"type": "unsubscribe", "topics": ["statistics"], "clientSeq": welcome["seq"] + 1}))
                unsub_ack = json.loads(await asyncio.wait_for(ws.recv(), 5.0))
                assert unsub_ack["type"] == "ack"
                assert unsub_ack["clientSeq"] == welcome["seq"] + 1

                # Broadcast statistics (filtered out) and engine (delivered)
                await app_module._broadcast({"type": "statistics.updated", "total": 99})
                await app_module._broadcast({"type": "engine.state", "state": "Idle"})
                received = json.loads(await asyncio.wait_for(ws.recv(), 5.0))
                assert received["type"] == "engine.state"
        finally:
            await _stop_server(server, task)

    asyncio.run(run())


def test_ws_after_lt_oldest_seq_triggers_stream_gap_and_snapshot() -> None:
    """When reconnecting with after < oldest_seq, server sends stream.gap then snapshot."""
    scheme_id = _ensure_scheme_imported()
    session = app_module.sessions.create("operator")

    async def run() -> None:
        # Fill ring buffer past 1000 so oldest_seq > 10
        for i in range(1050):
            await app_module._broadcast({"type": "engine.state", "state": "Idle", "idx": i})
        oldest_seq = int(app_module.events[0]["seq"])
        assert oldest_seq > 10
        stale_after = oldest_seq - 10

        server, task, port = await _start_server()
        try:
            uri = f"ws://127.0.0.1:{port}/ws/v1/schemes/{scheme_id}?after={stale_after}"
            headers = {"Cookie": f"uiagent_session={session.cookie_token}"}
            async with websockets.connect(uri, origin="http://localhost:5188", additional_headers=headers) as ws:
                welcome = json.loads(await asyncio.wait_for(ws.recv(), 5.0))
                assert welcome["type"] == "welcome"

                await ws.send(json.dumps({"type": "subscribe", "topics": ["engine", "queues", "statistics"]}))

                gap = json.loads(await asyncio.wait_for(ws.recv(), 5.0))
                assert gap["type"] == "stream.gap"
                assert gap["reason"] == "ring_buffer_evicted"
                assert gap["fromSeq"] == stale_after + 1
                assert gap["toSeq"] == oldest_seq - 1
                assert gap["droppedCount"] >= 1

                snap = json.loads(await asyncio.wait_for(ws.recv(), 5.0))
                assert snap["type"] == "snapshot"
                assert snap["seq"] >= oldest_seq
                for key in ("schemeRevision", "parameterRevision", "statsEpoch", "dataModel", "queues", "engine"):
                    assert key in snap
        finally:
            await _stop_server(server, task)

    asyncio.run(run())


def test_ws_slow_consumer_256_message_limit_closes_1013_without_blocking_normal_client() -> None:
    """Slow consumer hitting 256-message limit gets stream.gap + 1013; normal client keeps receiving."""
    scheme_id = _ensure_scheme_imported()
    session = app_module.sessions.create("operator")

    async def run() -> None:
        server, task, port = await _start_server()
        try:
            uri = f"ws://127.0.0.1:{port}/ws/v1/schemes/{scheme_id}"
            headers = {"Cookie": f"uiagent_session={session.cookie_token}"}
            async with websockets.connect(uri, origin="http://localhost:5188", additional_headers=headers) as slow_ws:
                w1 = json.loads(await asyncio.wait_for(slow_ws.recv(), 5.0))
                assert w1["type"] == "welcome"
                await slow_ws.send(json.dumps({"type": "subscribe", "topics": ["engine"], "sinceSeq": w1["seq"]}))
                await asyncio.sleep(0.05)
                slow_subs_before = set(app_module._subscribers)
                assert len(slow_subs_before) >= 1
                slow_sub = next(iter(slow_subs_before))

                async with websockets.connect(uri, origin="http://localhost:5188", additional_headers=headers) as normal_ws:
                    w2 = json.loads(await asyncio.wait_for(normal_ws.recv(), 5.0))
                    assert w2["type"] == "welcome"
                    await normal_ws.send(json.dumps({"type": "subscribe", "topics": ["engine"], "sinceSeq": w2["seq"]}))
                    await asyncio.sleep(0.05)

                    normal_received: list[dict[str, Any]] = []

                    async def drain_normal() -> None:
                        while True:
                            raw = await normal_ws.recv()
                            msg = json.loads(raw)
                            normal_received.append(msg)
                            if msg.get("marker") == "after_overflow":
                                return

                    drain_task = asyncio.create_task(drain_normal())

                    for i in range(MAX_OUTBOUND_MESSAGES + 1):
                        slow_sub.enqueue({"type": "engine.state", "seq": app_module._event_seq + i + 1, "state": "Running", "idx": i})
                    app_module._subscribers.discard(slow_sub)

                    # Slow consumer must receive stream.gap and close with 1013
                    gap_seen = False
                    close_code: int | None = None
                    try:
                        while True:
                            msg = json.loads(await asyncio.wait_for(slow_ws.recv(), 5.0))
                            if msg.get("type") == "stream.gap":
                                assert msg["reason"] == "slow_consumer_queue_messages"
                                gap_seen = True
                    except ConnectionClosed as exc:
                        close_code = exc.rcvd.code if exc.rcvd is not None else None
                    assert gap_seen, "expected stream.gap before 1013 close"
                    assert close_code == 1013, f"expected close code 1013, got {close_code}"

                    # Normal client continues receiving live events unaffected
                    await app_module._broadcast({"type": "engine.state", "state": "Idle", "marker": "after_overflow"})
                    await asyncio.wait_for(drain_task, 5.0)
                    assert any(m.get("marker") == "after_overflow" for m in normal_received)
        finally:
            await _stop_server(server, task)

    asyncio.run(run())


def test_ws_slow_consumer_4mib_byte_limit_closes_1013_without_blocking_engine() -> None:
    """Slow consumer hitting 4 MiB byte limit gets stream.gap + 1013; normal client & engine stay unblocked."""
    scheme_id = _ensure_scheme_imported()
    session = app_module.sessions.create("operator")

    async def run() -> None:
        server, task, port = await _start_server()
        try:
            uri = f"ws://127.0.0.1:{port}/ws/v1/schemes/{scheme_id}"
            headers = {"Cookie": f"uiagent_session={session.cookie_token}"}
            async with websockets.connect(uri, origin="http://localhost:5188", additional_headers=headers) as slow_ws:
                w1 = json.loads(await asyncio.wait_for(slow_ws.recv(), 5.0))
                await slow_ws.send(json.dumps({"type": "subscribe", "topics": ["engine", "frames"], "sinceSeq": w1["seq"]}))
                await asyncio.sleep(0.05)
                slow_sub = next(iter(app_module._subscribers))

                async with websockets.connect(uri, origin="http://localhost:5188", additional_headers=headers) as normal_ws:
                    w2 = json.loads(await asyncio.wait_for(normal_ws.recv(), 5.0))
                    await normal_ws.send(json.dumps({"type": "subscribe", "topics": ["engine", "frames"], "sinceSeq": w2["seq"]}))
                    await asyncio.sleep(0.05)

                    # Push large payloads totaling > 4 MiB (< 256 messages, e.g. 5 messages of 1 MiB each)
                    chunk_payload = "x" * (1024 * 1024)
                    overflowed = False
                    for i in range(6):
                        ok = slow_sub.enqueue({
                            "type": "engine.state",
                            "seq": app_module._event_seq + i + 1,
                            "blob": chunk_payload,
                        })
                        if not ok:
                            overflowed = True
                            break
                    assert overflowed and slow_sub.overflow_gap is not None
                    assert slow_sub.overflow_gap["reason"] == "slow_consumer_queue_bytes"
                    assert slow_sub.max_bytes == MAX_OUTBOUND_BYTES
                    app_module._subscribers.discard(slow_sub)

                    gap_seen = False
                    close_code: int | None = None
                    try:
                        while True:
                            msg = json.loads(await asyncio.wait_for(slow_ws.recv(), 5.0))
                            if msg.get("type") == "stream.gap":
                                assert msg["reason"] == "slow_consumer_queue_bytes"
                                gap_seen = True
                    except ConnectionClosed as exc:
                        close_code = exc.rcvd.code if exc.rcvd is not None else None
                    assert gap_seen
                    assert close_code == 1013

                    # Verify vision engine execution and normal client delivery are completely unblocked
                    assert app_module.engine is not None
                    assert app_module.scheme is not None
                    first_flow_id = str(app_module.scheme.flows[0]["id"])
                    result = await app_module.engine.trigger(first_flow_id)
                    assert "runId" in result

                    # Normal client receives engine/frame events from that trigger
                    received = json.loads(await asyncio.wait_for(normal_ws.recv(), 5.0))
                    assert "type" in received
        finally:
            await _stop_server(server, task)

    asyncio.run(run())
