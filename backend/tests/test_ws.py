"""WebSocket 契约测试：hello/快照、聚合事件流（单调 seq）、ping/pong 与 Origin 校验。"""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from conftest import import_example, manifest_of

WS = "/api/v1/ws"
API = "/api/v1"


def drain_until(ws: Any, wanted: str, limit: int = 30, timeout: float = 15.0) -> list[dict[str, Any]]:
    """读到出现指定事件类型为止；超时即失败，避免测试挂死。"""
    collected: list[dict[str, Any]] = []

    def worker() -> None:
        for _ in range(limit):
            message = ws.receive_json()
            collected.append(message)
            if any(item.get("type") == wanted for item in message.get("events", [])):
                return

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), f"等待事件 {wanted} 超时"
    return collected


def test_ws_hello_and_snapshot(make_client: Any) -> None:
    client: TestClient = make_client()
    import_example(client)
    with client.websocket_connect(WS) as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello"
        assert hello["seq"] >= 1
        assert hello["at"] > 0
        assert hello["schemeId"]
        assert hello["running"] is False
        assert hello["continuous"] == {"running": False, "flows": []}
        assert hello["draftRevision"] >= 0
        assert hello["publishedVersion"] >= 0

        snapshot = ws.receive_json()
        assert snapshot["type"] == "snapshot"
        assert snapshot["seq"] > hello["seq"]
        live = snapshot["dataModel"]
        assert len(live["nodes"]) == 51
        assert set(live["queues"]) == {"dq-weld", "dq-crown", "dq-outer"}
        assert live["scheme"]["flows"] == 4


def test_ws_snapshot_seq_strictly_greater_than_hello_on_reconnect(make_client: Any) -> None:
    """默认 ``?snapshot=true`` 的客户端在 seq 已被前一条连接抬高后，快照仍然必须被收到。"""
    client: TestClient = make_client()
    import_example(client)

    with client.websocket_connect(WS) as first:
        first_hello = first.receive_json()
        first_snapshot = first.receive_json()
    assert first_snapshot["seq"] > first_hello["seq"]

    with client.websocket_connect(WS) as second:
        hello = second.receive_json()
        snapshot = second.receive_json()
    assert hello["seq"] > first_snapshot["seq"]
    assert snapshot["type"] == "snapshot"
    assert snapshot["seq"] > hello["seq"]


def test_ws_hello_reports_published_version(make_client: Any) -> None:
    client: TestClient = make_client()
    import_example(client)
    assert client.post(f"{API}/board/default").status_code == 200
    published = client.post(f"{API}/board/publish", json={})
    assert published.status_code == 200, published.text

    with client.websocket_connect(f"{WS}?snapshot=false") as ws:
        hello = ws.receive_json()
    assert hello["schemeId"]
    assert hello["publishedVersion"] == published.json()["version"]


def test_ws_without_snapshot(make_client: Any) -> None:
    client: TestClient = make_client()
    import_example(client)
    with client.websocket_connect(f"{WS}?snapshot=false") as ws:
        assert ws.receive_json()["type"] == "hello"
        ws.send_json({"type": "ping"})
        assert ws.receive_json()["type"] == "pong"


def test_ws_ping_pong_and_unknown_type(make_client: Any) -> None:
    client: TestClient = make_client()
    with client.websocket_connect(f"{WS}?snapshot=false") as ws:
        ws.receive_json()
        ws.send_json({"type": "ping"})
        pong = ws.receive_json()
        assert pong["type"] == "pong"
        assert pong["seq"] >= 0

        ws.send_json({"type": "explode"})
        error = ws.receive_json()
        assert error["type"] == "error"
        assert "不支持的消息类型" in error["message"]

        ws.send_text("这不是 JSON")
        assert ws.receive_json()["message"] == "非法 JSON"


def test_ws_snapshot_on_request(make_client: Any) -> None:
    client: TestClient = make_client()
    import_example(client)
    with client.websocket_connect(f"{WS}?snapshot=false") as ws:
        ws.receive_json()
        ws.send_json({"type": "snapshot"})
        snapshot = ws.receive_json()
        assert snapshot["type"] == "snapshot"
        assert snapshot["dataModel"]["scheme"]["nodes"] == 51


def test_ws_rejects_foreign_origin(make_client: Any) -> None:
    client: TestClient = make_client(allowed_origins=("http://localhost:5173",))
    with pytest.raises(WebSocketDisconnect) as excinfo:
        with client.websocket_connect(WS, headers={"origin": "http://evil.example"}):
            pass
    assert excinfo.value.code == 4403


def test_ws_accepts_allowed_origin(make_client: Any) -> None:
    client: TestClient = make_client(allowed_origins=("http://localhost:5173",))
    with client.websocket_connect(WS, headers={"origin": "http://localhost:5173"}) as ws:
        assert ws.receive_json()["type"] == "hello"


def test_ws_receives_run_events_with_monotonic_seq(make_client: Any) -> None:
    client: TestClient = make_client(roots_key="ok")
    import_example(client)
    flow = manifest_of(client)["flows"][0]

    with client.websocket_connect(f"{WS}?snapshot=false") as ws:
        ws.receive_json()
        record = client.post(f"{API}/runs", json={"flowId": flow["id"]}).json()
        messages = drain_until(ws, "run.finished")

    batches = [item for item in messages if item["type"] == "batch"]
    assert batches, "运行期间应推送聚合事件"
    seqs = [item["seq"] for item in batches]
    assert seqs == sorted(seqs)
    assert len(set(seqs)) == len(seqs)

    events = [event for batch in batches for event in batch["events"]]
    types = [event["type"] for event in events]
    assert types[0] == "run.started"
    assert types[-1] == "run.finished"
    assert types.count("node.finished") == 10
    assert all(event["runId"] == record["runId"] for event in events if "runId" in event)
    assert all("params" not in event.get("node", {}) for event in events)


def test_ws_receives_param_change_event(make_client: Any) -> None:
    client: TestClient = make_client()
    import_example(client)
    node = manifest_of(client)["flows"][0]["nodes"][0]

    with client.websocket_connect(f"{WS}?snapshot=false") as ws:
        ws.receive_json()
        client.put(f"{API}/nodes/{node['id']}/params", json={"values": {"source_loop": False}})
        messages = drain_until(ws, "params.changed")

    events = [event for batch in messages for event in batch.get("events", [])]
    changed = next(event for event in events if event["type"] == "params.changed")
    assert changed["nodeId"] == node["id"]
    assert changed["overrides"] == {"source_loop": False}


def test_ws_snapshot_matches_rest_state(make_client: Any) -> None:
    client: TestClient = make_client(roots_key="ok")
    import_example(client)
    flow = manifest_of(client)["flows"][0]
    client.post(f"{API}/runs", json={"flowId": flow["id"]})
    time.sleep(0.1)

    with client.websocket_connect(WS) as ws:
        ws.receive_json()
        snapshot = ws.receive_json()["dataModel"]

    rest = client.get(f"{API}/state").json()["live"]
    assert snapshot["nodes"].keys() == rest["nodes"].keys()
    assert snapshot["stats"]["runsTotal"] == rest["stats"]["runsTotal"] == 1
    assert snapshot["queues"]["dq-weld"]["depth"] == rest["queues"]["dq-weld"]["depth"]
