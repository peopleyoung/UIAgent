"""通信测试：数据队列、事件规则匹配、真实 socket 的 TCP 服务端与端到端触发。"""

from __future__ import annotations

import asyncio
import socket
import time
from typing import Any

from fastapi.testclient import TestClient

from conftest import LOOPBACK, free_port, import_example, manifest_of
from uiagent.communication.queues import DataQueueManager
from uiagent.communication.rules import build_send_text, extract_fields, match_event, match_events
from uiagent.communication.tcp_server import TcpServer
from uiagent.recipe.models import (
    CommunicationReceiveEvent,
    CommunicationSendEvent,
    DataQueue,
    DataQueueColumn,
    ReceiveEventField,
    ReceiveEventRule,
    SendEventItem,
)

API = "/api/v1"
QUIET = {"queue_trigger_debounce_ms": 600_000}


def queue(queue_id: str = "dq", *, name: str = "", rows: int = 4, trigger: bool = False) -> DataQueue:
    return DataQueue(
        id=queue_id,
        name=name or queue_id,
        cacheRows=rows,
        asyncTrigger=trigger,
        triggerFlowIds=["flow-1"] if trigger else [],
        columns=[DataQueueColumn(name="结果", type="string")],
    )


def event(**overrides: Any) -> CommunicationReceiveEvent:
    base: dict[str, Any] = {
        "id": "e1",
        "name": "事件",
        "separator": ",",
        "fields": [ReceiveEventField(name="in1"), ReceiveEventField(name="in2")],
        "rules": [
            ReceiveEventRule(field="in1", op="equal", value="weld_surface"),
            ReceiveEventRule(field="in2", op="equal", value="trigger"),
        ],
    }
    base.update(overrides)
    return CommunicationReceiveEvent(**base)


# --------------------------------------------------------------------------- 数据队列


def test_queue_push_and_take() -> None:
    manager = DataQueueManager()
    manager.configure([queue()])
    info = manager.push("dq", {"结果": "OK"})
    assert info == {"queueId": "dq", "queueName": "dq", "depth": 1, "asyncTrigger": False}
    rows, ok = manager.take("dq", 1, 50)
    assert ok is True
    assert rows == [{"结果": "OK"}]
    assert manager.depth("dq") == 0


def test_queue_resolves_by_name() -> None:
    manager = DataQueueManager()
    manager.configure([queue("dq-weld", name="焊接面结果队列")])
    manager.push("焊接面结果队列", "a")
    assert manager.depth("dq-weld") == 1
    assert manager.snapshot()[0]["name"] == "焊接面结果队列"


def test_queue_take_times_out_when_empty() -> None:
    manager = DataQueueManager()
    manager.configure([queue()])
    started = time.monotonic()
    rows, ok = manager.take("dq", 1, 60)
    assert (rows, ok) == ([], False)
    assert time.monotonic() - started >= 0.05


def test_queue_ring_buffer_drops_oldest() -> None:
    manager = DataQueueManager()
    manager.configure([queue(rows=2)])
    for value in ("a", "b", "c"):
        manager.push("dq", value)
    snapshot = manager.snapshot()[0]
    assert snapshot["depth"] == 2
    assert snapshot["pushed"] == 3
    assert snapshot["dropped"] == 1
    assert snapshot["lastRow"] == "c"
    assert manager.take("dq", 5, 10)[0] == ["b", "c"]


def test_queue_unknown_reference_raises() -> None:
    manager = DataQueueManager()
    manager.configure([queue()])
    for call in (lambda: manager.push("ghost", 1), lambda: manager.take("ghost", 1, 0)):
        try:
            call()
        except KeyError as exc:
            assert "数据队列不存在" in str(exc)
        else:  # pragma: no cover - 断言失败路径
            raise AssertionError("未知队列应抛 KeyError")


def test_queue_push_callback_receives_state() -> None:
    seen: list[tuple[str, Any]] = []
    manager = DataQueueManager(on_push=lambda state, payload: seen.append((state.id, payload)))
    manager.configure([queue(trigger=True)])
    manager.push("dq", 42)
    assert seen == [("dq", 42)]


def test_queue_clear_resets_counters() -> None:
    manager = DataQueueManager()
    manager.configure([queue()])
    manager.push("dq", 1)
    manager.take("dq", 1, 10)
    manager.clear()
    snapshot = manager.snapshot()[0]
    assert (snapshot["depth"], snapshot["pushed"], snapshot["taken"], snapshot["dropped"]) == (0, 0, 0, 0)


def test_queue_take_waits_for_late_push() -> None:
    manager = DataQueueManager()
    manager.configure([queue()])

    def push_later() -> None:
        time.sleep(0.05)
        manager.push("dq", "late")

    import threading

    threading.Thread(target=push_later, daemon=True).start()
    rows, ok = manager.take("dq", 1, 2000)
    assert ok is True
    assert rows == ["late"]


# --------------------------------------------------------------------------- 事件规则


def test_extract_fields_by_separator() -> None:
    assert extract_fields("weld_surface,trigger", event()) == {"in1": "weld_surface", "in2": "trigger"}
    assert extract_fields("only_one", event()) == {"in1": "only_one", "in2": ""}


def test_extract_fields_by_fixed_length() -> None:
    fixed = event(
        fields=[
            ReceiveEventField(name="head", start=0, length=4),
            ReceiveEventField(name="tail", start=4, length=0),
        ]
    )
    assert extract_fields("ABCDrest", fixed) == {"head": "ABCD", "tail": "rest"}


def test_extract_fields_without_fields_is_empty() -> None:
    assert extract_fields("anything", event(fields=[])) == {}


def test_match_event_requires_all_rules() -> None:
    assert match_event("weld_surface,trigger", event()) is True
    assert match_event("crown_surface,trigger", event()) is False
    assert match_event("weld_surface,stop", event()) is False


def test_match_event_without_rules_is_false() -> None:
    assert match_event("weld_surface,trigger", event(rules=[])) is False


def test_match_event_supports_all_operators() -> None:
    def single(op: str, value: str) -> bool:
        return match_event("weld_surface,trigger", event(rules=[ReceiveEventRule(field="in1", op=op, value=value)]))

    assert single("equal", "weld_surface") is True
    assert single("not-equal", "crown_surface") is True
    assert single("contains", "weld") is True
    assert single("starts-with", "weld_") is True
    assert single("ends-with", "surface") is True
    assert single("unknown-op", "weld_surface") is False


def test_match_event_unknown_field_is_false() -> None:
    rule = ReceiveEventRule(field="ghost", op="equal", value="x")
    assert match_event("weld_surface,trigger", event(rules=[rule])) is False


def test_match_events_returns_every_hit() -> None:
    second = event(id="e2", rules=[ReceiveEventRule(field="in2", op="equal", value="trigger")])
    hits = match_events("weld_surface,trigger", [event(), second])
    assert [item.id for item in hits] == ["e1", "e2"]
    assert match_events("nothing", [event(), second]) == []


def test_build_send_text_joins_items() -> None:
    send = CommunicationSendEvent(
        id="s1",
        separator=",",
        items=[SendEventItem(name="in1"), SendEventItem(name="in2")],
    )
    assert build_send_text(send, {"in1": "OK", "in2": 1}) == "OK,1"
    assert build_send_text(send, {"in1": "OK"}) == "OK,"


# --------------------------------------------------------------------------- 真实 socket 的 TCP 服务端


def test_tcp_server_receives_and_broadcasts() -> None:
    received: list[str] = []

    async def main() -> dict[str, Any]:
        server = TcpServer(LOOPBACK, 0, max_line_bytes=1024, on_line=received.append)
        await server.start()
        port = server.bound_port
        assert port > 0
        reader, writer = await asyncio.open_connection(LOOPBACK, port)
        writer.write(b"weld_surface,trigger\r\n")
        await writer.drain()
        for _ in range(100):
            if received:
                break
            await asyncio.sleep(0.01)
        sent = server.broadcast("OK,1\r\n")
        line = await asyncio.wait_for(reader.readline(), timeout=5)
        status = server.status()
        writer.close()
        await server.stop()
        return {"received": list(received), "sent": sent, "line": line, "status": status}

    result = asyncio.run(main())
    assert result["received"] == ["weld_surface,trigger"]
    assert result["sent"] == 1
    assert result["line"] == b"OK,1\r\n"
    assert result["status"]["running"] is True
    assert result["status"]["lastReceived"] == "weld_surface,trigger"
    assert result["status"]["rx"][-1]["source"] == "socket"


def test_tcp_server_rejects_extra_connections() -> None:
    async def main() -> dict[str, Any]:
        server = TcpServer(LOOPBACK, 0, max_connections=1, on_line=lambda text: None)
        await server.start()
        port = server.bound_port
        first_reader, first_writer = await asyncio.open_connection(LOOPBACK, port)
        await asyncio.sleep(0.05)
        second_reader, second_writer = await asyncio.open_connection(LOOPBACK, port)
        data = await asyncio.wait_for(second_reader.read(16), timeout=5)
        status = server.status()
        first_writer.close()
        second_writer.close()
        await server.stop()
        return {"data": data, "rejected": status["rejected"], "connections": status["connections"]}

    result = asyncio.run(main())
    assert result["data"] == b""
    assert result["rejected"] == 1


def test_tcp_server_drops_oversized_line() -> None:
    seen: list[str] = []

    async def main() -> dict[str, Any]:
        server = TcpServer(LOOPBACK, 0, max_line_bytes=32, on_line=seen.append)
        await server.start()
        port = server.bound_port
        reader, writer = await asyncio.open_connection(LOOPBACK, port)
        writer.write(b"x" * 200 + b"\n")
        await writer.drain()
        data = await asyncio.wait_for(reader.read(16), timeout=5)
        status = server.status()
        writer.close()
        await server.stop()
        return {"data": data, "errors": status["errors"], "seen": list(seen)}

    result = asyncio.run(main())
    assert result["data"] == b""
    assert result["errors"] >= 1
    assert result["seen"] == []


def test_tcp_server_simulate_receive_marks_source() -> None:
    seen: list[str] = []

    async def main() -> dict[str, Any]:
        server = TcpServer(LOOPBACK, 0, on_line=seen.append)
        await server.start()
        await server.simulate_receive("hello")
        await server.stop()
        return server.status()

    status = asyncio.run(main())
    assert seen == ["hello"]
    assert status["rx"][-1] == {"at": status["rx"][-1]["at"], "text": "hello", "source": "simulated", "peer": None}
    assert status["running"] is False


def test_tcp_server_handler_exception_does_not_break_connection() -> None:
    calls: list[str] = []

    def boom(text: str) -> None:
        calls.append(text)
        if text == "bad":
            raise RuntimeError("处理失败")

    async def main() -> list[str]:
        server = TcpServer(LOOPBACK, 0, on_line=boom)
        await server.start()
        reader, writer = await asyncio.open_connection(LOOPBACK, server.bound_port)
        writer.write(b"bad\n")
        await writer.drain()
        writer.write(b"good\n")
        await writer.drain()
        for _ in range(100):
            if len(calls) >= 2:
                break
            await asyncio.sleep(0.01)
        writer.close()
        await server.stop()
        return calls

    assert asyncio.run(main()) == ["bad", "good"]


# --------------------------------------------------------------------------- 端到端：真实 socket 触发现场流程


def _recv_line(sock: socket.socket, timeout: float = 5.0) -> bytes:
    sock.settimeout(timeout)
    buffer = b""
    while not buffer.endswith(b"\n"):
        chunk = sock.recv(4096)
        if not chunk:
            break
        buffer += chunk
    return buffer


def test_app_tcp_socket_triggers_flow_and_receives_result(make_client: Any) -> None:
    port = free_port()
    client: TestClient = make_client(roots_key="ok", tcp_port=port, **QUIET)
    import_example(client)
    flow = manifest_of(client)["flows"][0]

    status = client.get(f"{API}/communication/status").json()["tcp"]
    assert status["running"] is True
    assert status["port"] == port

    with socket.create_connection((LOOPBACK, port), timeout=5) as sock:
        sock.sendall(b"weld_surface,trigger\n")

        def tcp_run() -> Any:
            runs = client.get(f"{API}/runs/recent?limit=50").json()["runs"]
            return [item for item in runs if item["trigger"].get("kind") == "tcp"]

        deadline = time.monotonic() + 15
        runs: list[dict[str, Any]] = []
        while time.monotonic() < deadline:
            runs = tcp_run()
            if runs:
                break
            time.sleep(0.05)

        assert runs, "真实 socket 收到的触发行应运行流程"
        assert runs[0]["flowId"] == flow["id"]
        assert runs[0]["status"] == "ok"

        payload = _recv_line(sock)
        assert payload.endswith(b"\r\n")
        assert "焊接面结果" in payload.decode("utf-8")

        sent = client.post(f"{API}/communication/send", json={"text": "MANUAL,1"}).json()
        assert sent["recipients"] == 1
        assert _recv_line(sock) == b"MANUAL,1"

    final = client.get(f"{API}/communication/status").json()["tcp"]
    assert final["lastReceived"] == "weld_surface,trigger"
    assert final["rx"][-1]["source"] == "socket"
    assert final["errors"] == 0
