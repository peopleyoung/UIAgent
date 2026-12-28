"""方案代次契约：切换/恢复会清空帧缓存，响应与广播里绝不出现必然 404 的旧帧 URL。"""

from __future__ import annotations

import threading
from typing import Any

from fastapi.testclient import TestClient

from conftest import import_example, manifest_of

API = "/api/v1"
WS = "/api/v1/ws"


def drain_until(
    ws: Any, wanted: str, *, epoch: int | None = None, limit: int = 40, timeout: float = 15.0
) -> list[dict[str, Any]]:
    """读到出现指定事件（可要求代次）为止；超时即失败，避免测试挂死。"""
    collected: list[dict[str, Any]] = []

    def hit(message: dict[str, Any]) -> bool:
        for item in message.get("events", []):
            if item.get("type") != wanted:
                continue
            if epoch is None or item.get("epoch") == epoch:
                return True
        return False

    def worker() -> None:
        for _ in range(limit):
            message = ws.receive_json()
            collected.append(message)
            if hit(message):
                return

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), f"等待事件 {wanted} 超时"
    return collected


def image_values(value: Any) -> list[dict[str, Any]]:
    """收集数据模型里所有图像端口值。"""
    found: list[dict[str, Any]] = []
    if isinstance(value, dict):
        if value.get("kind") == "image":
            found.append(value)
        for item in value.values():
            found.extend(image_values(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(image_values(item))
    return found


def live_of(client: TestClient) -> dict[str, Any]:
    response = client.get(f"{API}/state")
    assert response.status_code == 200, response.text
    return response.json()["live"]


def test_schemes_current_reports_epoch(make_client: Any) -> None:
    client: TestClient = make_client()
    first = import_example(client)
    assert first["epoch"] >= 1
    assert client.get(f"{API}/schemes/current").json()["epoch"] == first["epoch"]


def test_scheme_switch_expires_frame_urls_and_bumps_epoch(make_client: Any) -> None:
    client: TestClient = make_client(roots_key="ok")
    first = import_example(client)
    flow = manifest_of(client)["flows"][0]
    assert client.post(f"{API}/runs", json={"flowId": flow["id"]}).status_code == 200

    before = live_of(client)
    assert before["scheme"]["epoch"] == first["epoch"]
    images = image_values(before["nodes"])
    assert images and all(item["imageUrl"] for item in images)
    assert client.get(images[0]["imageUrl"]).status_code == 200

    second = import_example(client)
    assert second["epoch"] == first["epoch"] + 1

    after = live_of(client)
    assert after["scheme"]["epoch"] == second["epoch"]
    for item in image_values(after["nodes"]):
        assert item["imageUrl"] is None
        assert item["expired"] is True
    assert client.get(f"{API}/frames/{images[0]['imageId']}").status_code == 404

    messages = client.get(f"{API}/board/messages", params={"source": "draft"}).json()
    assert messages["epoch"] == second["epoch"]
    for message in messages["messages"]:
        update = message.get("updateDataModel")
        if not update:
            continue
        for item in image_values(update["value"]):
            assert item["imageUrl"] is None


def test_restore_scheme_expires_frame_urls_and_bumps_epoch(make_client: Any) -> None:
    client: TestClient = make_client(roots_key="ok")
    first = import_example(client)
    flow = manifest_of(client)["flows"][0]
    assert client.post(f"{API}/runs", json={"flowId": flow["id"]}).status_code == 200

    before = live_of(client)
    images = image_values(before["nodes"])
    assert images and all(item["imageUrl"] for item in images)

    restored = client.post(f"{API}/schemes/restore", json={})
    assert restored.status_code == 200, restored.text
    payload = restored.json()
    assert payload["restored"] is True
    assert payload["epoch"] == first["epoch"] + 1

    after = live_of(client)
    assert after["scheme"]["epoch"] == payload["epoch"]
    for item in image_values(after["nodes"]):
        assert item["imageUrl"] is None
    assert client.get(f"{API}/frames/{images[0]['imageId']}").status_code == 404


def test_ws_broadcasts_scheme_changed_with_epoch(make_client: Any) -> None:
    client: TestClient = make_client()
    first = import_example(client)

    with client.websocket_connect(f"{WS}?snapshot=false") as ws:
        ws.receive_json()
        second = import_example(client)
        messages = drain_until(ws, "scheme.changed", epoch=second["epoch"])

    events = [event for message in messages for event in message.get("events", [])]
    changed = next(event for event in events if event["type"] == "scheme.changed" and event["epoch"] == second["epoch"])
    assert changed["epoch"] == second["epoch"] == first["epoch"] + 1
    assert changed["schemeId"] == second["schemeId"]
