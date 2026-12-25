"""M4 real loopback TCP listener integration & framing stress tests (100x4 protocols + fragmented/coalesced)."""

from __future__ import annotations

import asyncio
from collections import Counter
from pathlib import Path

from uiagent.communication.tcp_server import TcpServer
from uiagent.schemes import import_scheme

SAMPLE_PATH = Path(__file__).resolve().parents[2] / "examples" / "02_定子_全局触发_TCP_算法示例版.improject"


def _sample_tcp_protocols() -> tuple[list[dict[str, object]], list[dict[str, object]], list[tuple[str, str]]]:
    scheme = import_scheme(SAMPLE_PATH)
    receive_events = list(scheme.project.get("communicationReceiveEvents", []))
    triggers = list(scheme.project.get("communicationTriggers", []))
    assert len(receive_events) == 4
    assert len(triggers) == 4

    # Build canonical trigger line for each receive event from its rules
    event_by_id = {str(ev["id"]): ev for ev in receive_events}
    protocols: list[tuple[str, str]] = []
    for trig in triggers:
        ev = event_by_id[str(trig["eventId"])]
        fields = [str(f["name"]) for f in ev.get("fields", [])]
        rule_values = {str(r["field"]): str(r["value"]) for r in ev.get("rules", [])}
        line = ",".join(rule_values.get(name, "") for name in fields)
        protocols.append((str(trig["id"]), line))
    return receive_events, triggers, protocols


def test_m4_loopback_tcp_400_triggers_four_protocols() -> None:
    """100 consecutive triggers for each of the 4 sample protocols (400 total) on real loopback TCP."""
    receive_events, triggers, protocols = _sample_tcp_protocols()

    async def run() -> None:
        routed: Counter[str] = Counter()

        async def on_trigger(trigger: dict[str, object], text: str) -> str:
            tid = str(trigger["id"])
            routed[tid] += 1
            return f"OK:{tid}\r\n"

        server = TcpServer(receive_events, triggers, on_trigger, host="127.0.0.1", port=0)
        await server.start()
        assert server.server is not None
        port = server.server.sockets[0].getsockname()[1]
        try:
            async def run_protocol(tid: str, line: str) -> None:
                # TcpServer enforces 50 msg/s per connection; run two 50-frame connections = 100 triggers per protocol
                for _batch in range(2):
                    reader, writer = await asyncio.open_connection("127.0.0.1", port)
                    try:
                        for _ in range(50):
                            writer.write(f"{line}\r\n".encode())
                            await writer.drain()
                            reply = await asyncio.wait_for(reader.readline(), timeout=5.0)
                            assert reply == f"OK:{tid}\r\n".encode()
                    finally:
                        writer.close()
                        await writer.wait_closed()

            await asyncio.gather(*(run_protocol(tid, line) for tid, line in protocols))
        finally:
            await server.stop()

        assert sum(routed.values()) == 400
        for tid, _ in protocols:
            assert routed[tid] == 100

    asyncio.run(run())


def test_m4_loopback_tcp_fragmented_and_coalesced_frames() -> None:
    """At least 5 fragmented (half-packet) and 5 coalesced (sticky multi-frame) TCP scenarios."""
    receive_events, triggers, protocols = _sample_tcp_protocols()

    async def run() -> None:
        routed: Counter[str] = Counter()

        async def on_trigger(trigger: dict[str, object], text: str) -> str:
            tid = str(trigger["id"])
            routed[tid] += 1
            return f"ACK:{tid}\n"

        server = TcpServer(receive_events, triggers, on_trigger, host="127.0.0.1", port=0)
        await server.start()
        assert server.server is not None
        port = server.server.sockets[0].getsockname()[1]
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            try:
                # 6 fragmented (half-packet) sends split across 3 TCP writes each
                for idx in range(6):
                    tid, line = protocols[idx % len(protocols)]
                    raw = f"{line}\r\n".encode()
                    part1, part2, part3 = raw[:3], raw[3:7], raw[7:]
                    for part in (part1, part2, part3):
                        writer.write(part)
                        await writer.drain()
                        await asyncio.sleep(0.005)
                    reply = await asyncio.wait_for(reader.readline(), timeout=5.0)
                    assert reply == f"ACK:{tid}\n".encode()

                # 6 coalesced (sticky) multi-frame sends (each batch packs all 4 protocols in one write)
                for _ in range(6):
                    combined = "".join(f"{line}\n" for _, line in protocols).encode()
                    writer.write(combined)
                    await writer.drain()
                    for tid, _ in protocols:
                        reply = await asyncio.wait_for(reader.readline(), timeout=5.0)
                        assert reply == f"ACK:{tid}\n".encode()
            finally:
                writer.close()
                await writer.wait_closed()
        finally:
            await server.stop()

        assert sum(routed.values()) == 6 + 6 * 4

    asyncio.run(run())
