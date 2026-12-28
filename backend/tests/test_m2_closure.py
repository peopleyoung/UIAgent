"""M2 后端收口契约：同源防护、批量运行、在线改参重跑、导出覆盖、规则编排、草稿撤销栈、消息路径。"""

from __future__ import annotations

import ipaddress
import time
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from conftest import import_example, manifest_of
from uiagent.a2ui.protocol import board_document
from uiagent.api.origin import origin_allowed, request_hosts
from uiagent.llm.rules import apply_rules, card_diff

API = "/api/v1"
WS = "/api/v1/ws"
LAN = str(ipaddress.IPv4Address(0xAC1042F9))
WEB_PORT = 5188


def wait_for(predicate: Callable[[], Any], timeout: float = 20.0, interval: float = 0.05) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    return None


def node_of(flow: dict[str, Any], op_id: str) -> dict[str, Any]:
    return next(node for node in flow["nodes"] if node["opId"] == op_id)


def cards_of(board: dict[str, Any]) -> list[dict[str, Any]]:
    return [item for item in board["components"] if item["id"] != "root"]


def recent_runs(client: TestClient, limit: int = 200) -> list[dict[str, Any]]:
    return client.get(f"{API}/runs/recent", params={"limit": limit}).json()["runs"]


# --------------------------------------------------------------------------- 同源防护


def test_origin_allowed_unit() -> None:
    hosts = [f"{LAN}:{WEB_PORT}", "testserver"]
    assert origin_allowed(f"http://{LAN}:{WEB_PORT}", hosts, ()) is True
    assert origin_allowed(f"http://{LAN}:{WEB_PORT}/", hosts, ()) is True
    assert origin_allowed("http://evil.example.com", hosts, ()) is False
    assert origin_allowed(f"http://{LAN}:9999", hosts, ()) is False
    assert origin_allowed("null", hosts, ()) is False
    assert origin_allowed(None, hosts, ()) is True
    assert origin_allowed("", hosts, ()) is True
    assert origin_allowed("http://evil.example.com", hosts, ("http://evil.example.com",)) is True
    assert origin_allowed(f"http://{LAN}:9999", hosts, (f"http://{LAN}:9999",)) is True
    assert origin_allowed(f"https://{LAN}:{WEB_PORT}", hosts, ()) is True


def test_request_hosts_prefers_forwarded() -> None:
    assert request_hosts({"host": "a:1", "x-forwarded-host": "b:2"}) == ["b:2", "a:1"]
    assert request_hosts({"host": "a:1"}) == [None, "a:1"]


def test_mutating_request_requires_same_origin(make_client: Any) -> None:
    client: TestClient = make_client()
    import_example(client)
    url = f"{API}/stats/reset"

    same = client.post(url, headers={"Host": f"{LAN}:{WEB_PORT}", "Origin": f"http://{LAN}:{WEB_PORT}"})
    assert same.status_code == 200, same.text

    forwarded = client.post(
        url,
        headers={"Host": "backend:8000", "X-Forwarded-Host": f"{LAN}:{WEB_PORT}", "Origin": f"http://{LAN}:{WEB_PORT}"},
    )
    assert forwarded.status_code == 200, forwarded.text

    assert client.post(url).status_code == 200

    for origin in ("http://evil.example.com", f"http://{LAN}:9999"):
        blocked = client.post(url, headers={"Host": f"{LAN}:{WEB_PORT}", "Origin": origin})
        assert blocked.status_code == 403, blocked.text
        assert blocked.json()["code"] == "ORIGIN_FORBIDDEN"
        assert blocked.json()["details"]["origin"] == origin

    assert client.get(f"{API}/state", headers={"Origin": "http://evil.example.com"}).status_code == 200


def test_allowed_origins_whitelist_allows_foreign_origin(make_client: Any) -> None:
    client: TestClient = make_client(allowed_origins=(f"http://{LAN}:9999",))
    import_example(client)
    allowed = client.post(f"{API}/stats/reset", headers={"Origin": f"http://{LAN}:9999"})
    assert allowed.status_code == 200, allowed.text
    blocked = client.post(f"{API}/stats/reset", headers={"Origin": "http://evil.example.com"})
    assert blocked.status_code == 403


def test_ws_handshake_origin_outcomes(make_client: Any) -> None:
    client: TestClient = make_client()
    with client.websocket_connect(f"{WS}?snapshot=false") as ws:
        assert ws.receive_json()["type"] == "hello"

    for origin in ("http://evil.example.com", f"http://{LAN}:{WEB_PORT}"):
        with pytest.raises(WebSocketDisconnect) as excinfo:
            with client.websocket_connect(WS, headers={"origin": origin}):
                pass
        assert excinfo.value.code == 4403

    whitelisted = make_client(allowed_origins=(f"http://{LAN}:{WEB_PORT}",))
    with whitelisted.websocket_connect(WS, headers={"origin": f"http://{LAN}:{WEB_PORT}"}) as ws:
        assert ws.receive_json()["type"] == "hello"


# --------------------------------------------------------------------------- 批量运行与连续运行


def test_batch_runs_with_flow_ids(make_client: Any) -> None:
    client: TestClient = make_client(roots_key="ok")
    import_example(client)
    manifest = manifest_of(client)
    ids = [flow["id"] for flow in manifest["flows"][:2]]

    body = client.post(f"{API}/runs", json={"flowIds": ids, "trigger": {"kind": "manual", "source": "batch"}}).json()
    assert body["batch"] is True
    assert body["flowIds"] == ids
    assert [run["flowId"] for run in body["runs"]] == ids
    assert body["trigger"] == {"kind": "manual", "source": "batch"}
    assert body["summary"]["total"] == sum(run["summary"]["total"] for run in body["runs"])
    assert body["status"] in {"ok", "ng", "error", "partial"}


def test_batch_all_covers_externally_triggerable_flows(make_client: Any) -> None:
    client: TestClient = make_client(roots_key="ok")
    import_example(client)
    manifest = manifest_of(client)
    station_ids = [flow["id"] for flow in manifest["flows"][:3]]
    summary_id = manifest["flows"][3]["id"]

    explicit = client.post(f"{API}/runs", json={"flowId": "all"}).json()
    assert explicit["batch"] is True
    assert explicit["flowIds"] == station_ids
    assert summary_id not in explicit["flowIds"]

    omitted = client.post(f"{API}/runs", json={}).json()
    assert omitted["flowIds"] == station_ids


def test_single_flow_id_stays_backward_compatible(make_client: Any) -> None:
    client: TestClient = make_client(roots_key="ok")
    import_example(client)
    flow_id = manifest_of(client)["flows"][0]["id"]

    record = client.post(f"{API}/runs", json={"flowId": flow_id}).json()
    assert "batch" not in record
    assert record["flowId"] == flow_id
    assert record["runId"]
    assert record["summary"]["total"] >= 1


def test_batch_unknown_flow_rejects_without_partial_runs(make_client: Any) -> None:
    client: TestClient = make_client(roots_key="ok")
    import_example(client)
    flow_id = manifest_of(client)["flows"][0]["id"]
    before = len(recent_runs(client))

    response = client.post(f"{API}/runs", json={"flowIds": [flow_id, "ghost-flow"]})
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"
    assert len(recent_runs(client)) == before


def test_continuous_interval_and_immediate_stop(make_client: Any) -> None:
    client: TestClient = make_client(roots_key="ok")
    import_example(client)
    flow_id = manifest_of(client)["flows"][0]["id"]

    too_small = client.post(f"{API}/runs/continuous", json={"flowIds": [flow_id], "intervalMs": 10})
    assert too_small.status_code == 400
    assert too_small.json()["code"] == "BAD_REQUEST"
    assert client.get(f"{API}/state").json()["live"]["continuous"]["running"] is False

    started = client.post(f"{API}/runs/continuous", json={"flowIds": [flow_id], "intervalMs": 120}).json()
    assert started == {"running": True, "flows": [flow_id], "intervalMs": 120}

    def continuous_runs() -> list[dict[str, Any]]:
        return [item for item in recent_runs(client) if item["trigger"].get("kind") == "continuous"]

    assert wait_for(continuous_runs), "连续运行应至少产生一次运行记录"

    stopped = client.post(f"{API}/runs/continuous/stop").json()
    assert stopped["running"] is False
    assert client.get(f"{API}/state").json()["live"]["continuous"]["running"] is False

    settled = len(continuous_runs())
    time.sleep(0.6)
    assert len(continuous_runs()) == settled, "停止后不应再产生新的运行"


# --------------------------------------------------------------------------- 在线改参与重跑


def test_param_rerun_saves_then_runs(make_client: Any) -> None:
    client: TestClient = make_client(roots_key="ok")
    import_example(client)
    flow = manifest_of(client)["flows"][0]
    node = node_of(flow, "indusmind.binarization")
    before = len(recent_runs(client))

    body = client.put(f"{API}/nodes/{node['id']}/params", json={"values": {"threshold": 120}, "rerun": True}).json()
    assert body["nodeId"] == node["id"]
    assert body["overrides"] == {"threshold": 120}
    assert body["run"]["flowId"] == flow["id"]
    assert body["run"]["trigger"] == {"kind": "manual", "source": "param-rerun"}
    assert len(recent_runs(client)) == before + 1


def test_param_rerun_scope_variants(make_client: Any) -> None:
    client: TestClient = make_client(roots_key="ok")
    import_example(client)
    node = node_of(manifest_of(client)["flows"][0], "indusmind.binarization")

    none_scope = client.put(
        f"{API}/nodes/{node['id']}/params", json={"values": {"threshold": 90}, "rerunScope": "none"}
    ).json()
    assert "run" not in none_scope

    before = len(recent_runs(client))
    flow_scope = client.put(
        f"{API}/nodes/{node['id']}/params", json={"values": {"threshold": 95}, "rerunScope": "flow"}
    ).json()
    assert flow_scope["run"]["flowId"]
    assert len(recent_runs(client)) == before + 1

    bad = client.put(f"{API}/nodes/{node['id']}/params", json={"values": {"threshold": 96}, "rerunScope": "galaxy"})
    assert bad.status_code == 400
    assert bad.json()["code"] == "BAD_REQUEST"


def test_param_invalid_value_neither_saves_nor_runs(make_client: Any) -> None:
    client: TestClient = make_client(roots_key="ok")
    import_example(client)
    node = node_of(manifest_of(client)["flows"][0], "indusmind.binarization")
    before = len(recent_runs(client))

    response = client.put(f"{API}/nodes/{node['id']}/params", json={"values": {"nope": 1}, "rerun": True})
    assert response.status_code == 400
    assert response.json()["code"] == "PARAM_INVALID"
    assert client.get(f"{API}/nodes/{node['id']}/params").json()["overrides"] == {}
    assert len(recent_runs(client)) == before


def test_export_writes_overrides_and_original_flag(make_client: Any) -> None:
    client: TestClient = make_client()
    import_example(client)
    node = node_of(manifest_of(client)["flows"][0], "indusmind.binarization")

    def raw_node(document: dict[str, Any]) -> dict[str, Any]:
        for flow in document["project"]["flows"]:
            for item in flow["nodes"]:
                if item["id"] == node["id"]:
                    return item
        raise AssertionError("导出结果缺少节点")

    original = client.get(f"{API}/schemes/export", params={"original": True}).json()
    original_params = raw_node(original)["parameters"]
    assert original_params["threshold"]["value"] != 120

    client.put(f"{API}/nodes/{node['id']}/params", json={"values": {"threshold": 120}})

    exported = raw_node(client.get(f"{API}/schemes/export").json())["parameters"]
    assert exported["threshold"]["value"] == 120
    assert exported["threshold"]["type"] == original_params["threshold"]["type"]
    assert exported["method"] == original_params["method"]

    still_original = raw_node(client.get(f"{API}/schemes/export", params={"original": True}).json())["parameters"]
    assert still_original["threshold"]["value"] == original_params["threshold"]["value"]


# --------------------------------------------------------------------------- 规则编排

RULE_MANIFEST: dict[str, Any] = {
    "flows": [
        {
            "id": "f1",
            "name": "焊接面",
            "nodes": [
                {
                    "id": "n_region",
                    "displayName": "区域显示 1",
                    "opId": "indusmind.region-display",
                    "inputPorts": [{"id": "image", "label": "输入图", "valueType": "image"}],
                    "outputPorts": [
                        {"id": "image", "label": "输出图", "valueType": "image"},
                        {"id": "regions", "label": "区域列表", "valueType": "regions"},
                        {"id": "ok_ng", "label": "判定", "valueType": "boolean"},
                    ],
                    "intermediatePorts": [{"id": "mask", "label": "掩膜", "valueType": "image"}],
                },
                {
                    "id": "n_bin",
                    "displayName": "二值化 1",
                    "opId": "indusmind.binarization",
                    "inputPorts": [{"id": "image", "label": "输入图", "valueType": "image"}],
                    "outputPorts": [{"id": "image", "label": "二值化图", "valueType": "image"}],
                    "intermediatePorts": [],
                },
            ],
        }
    ],
    "queues": [{"id": "dq-weld", "name": "焊接面结果队列"}],
    "globals": [{"name": "ProductTotal", "type": "int"}],
}


def rule_board() -> dict[str, Any]:
    return board_document(
        [
            {"id": "root", "component": "BoardGrid", "columns": 12, "rowHeight": 96, "children": ["kpi_total"]},
            {
                "id": "kpi_total",
                "component": "KpiValue",
                "label": "产品总数",
                "value": {"@path": "/live/globals/ProductTotal"},
                "unit": "件",
                "tone": "neutral",
                "layout": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
        ],
        title="规则测试看板",
    )


def test_rule_adds_image_and_region_count_cards() -> None:
    result = apply_rules("加一个显示焊接面区域显示输出图像的卡片和它的区域数量KPI", RULE_MANIFEST, rule_board())
    assert result is not None
    assert result["validation"]["ok"] is True
    assert result["appliedCount"] == 2
    cards = cards_of(result["board"])
    assert len(cards) == 3
    components = {card["component"] for card in cards}
    assert components == {"KpiValue", "VisionImage"}
    image = next(card for card in cards if card["component"] == "VisionImage")
    assert image["imageId"] == {"@path": "/live/nodes/n_region/outputs/image/imageId"}
    assert image["verdict"] == {"@path": "/live/nodes/n_region/meta/okNg"}
    count_card = next(card for card in cards if card["component"] == "KpiValue" and card["id"] != "kpi_total")
    assert count_card["value"] == {"@path": "/live/nodes/n_region/outputs/regions/count"}
    assert result["reply"]


def test_rule_adds_ok_ng_lamp_and_global_cards() -> None:
    lamp = apply_rules("加一张焊接面 OK/NG 灯", RULE_MANIFEST, rule_board())
    assert lamp is not None
    new_card = next(card for card in cards_of(lamp["board"]) if card["id"] != "kpi_total")
    assert new_card["component"] == "OkNgLamp"
    assert new_card["value"] == {"@path": "/live/nodes/n_region/outputs/ok_ng"}

    tcp = apply_rules("显示 TCP 通信状态卡片", RULE_MANIFEST, rule_board())
    assert tcp is not None
    assert any(card["value"] == {"@path": "/live/communication"} for card in cards_of(tcp["board"]) if "value" in card)

    queue = apply_rules("显示队列卡片", RULE_MANIFEST, rule_board())
    assert queue is not None
    assert any(
        card.get("value") == {"@path": "/live/queues/dq-weld"} for card in cards_of(queue["board"]) if "value" in card
    )


def test_rule_caps_cards_per_instruction() -> None:
    nodes = [
        {
            "id": f"n{index}",
            "displayName": f"节点{index}",
            "opId": "indusmind.region-display",
            "inputPorts": [],
            "outputPorts": [{"id": "image", "label": "输出图", "valueType": "image"}],
            "intermediatePorts": [],
        }
        for index in range(1, 9)
    ]
    manifest = {
        "flows": [{"id": "f1", "name": "焊接面", "nodes": nodes}],
        "queues": [],
        "globals": [{"name": "ProductTotal", "type": "int"}],
    }
    result = apply_rules("加上节点1节点2节点3节点4节点5节点6节点7节点8的图像卡片", manifest, rule_board())
    assert result is not None
    assert len(cards_of(result["board"])) == 1 + 6


def test_rule_side_by_side_comparison() -> None:
    result = apply_rules("把焊接面二值化后的图和原图放一起对比", RULE_MANIFEST, rule_board())
    assert result is not None
    assert result["appliedCount"] == 2
    cards = [card for card in cards_of(result["board"]) if card["id"] != "kpi_total"]
    assert len(cards) == 2
    assert {card["layout"]["y"] for card in cards} == {2}
    assert sorted(card["layout"]["x"] for card in cards) == [0, 6]
    assert all(card["layout"]["w"] == 6 for card in cards)
    paths = {card["imageId"]["@path"] for card in cards}
    assert paths == {
        "/live/nodes/n_bin/outputs/image/imageId",
        "/live/nodes/n_bin/inputs/image/imageId",
    }


def test_rule_delete_and_clear_take_priority() -> None:
    base = rule_board()
    deleted = apply_rules("删除第 1 张卡片", RULE_MANIFEST, base)
    assert deleted is not None
    assert cards_of(deleted["board"]) == []
    assert deleted["appliedCount"] == 1

    by_title = apply_rules("删除标题包含 产品总数 的卡片", RULE_MANIFEST, base)
    assert by_title is not None
    assert cards_of(by_title["board"]) == []
    assert by_title["appliedCount"] == 1

    cleared = apply_rules("清空画布", RULE_MANIFEST, base)
    assert cleared is not None
    assert len(cleared["board"]["components"]) == 1
    assert cleared["board"]["components"][0]["children"] == []
    assert cleared["appliedCount"] == 1


def test_rule_refuses_mixed_and_modify_instructions() -> None:
    """删除+新增混合、改绑/换卡/移动/「只看」类指令必须整体交给 LLM 意图编排，本地绝不半执行。"""
    base = rule_board()
    for instruction in (
        "删除第 1 张卡片并加上二值化的图像",
        "删掉产品总数，再加一张焊接面的判定灯",
        "把产品总数改成焊接面的区域数量",
        "把焊接面的检测图像换成二值化的图像",
        "把第 1 张卡片移到最上面",
        "把产品总数这张卡片放大一点",
        "只看焊接面的检测图像和判定灯",
    ):
        assert apply_rules(instruction, RULE_MANIFEST, base) is None, instruction


def test_rule_declines_negated_and_ambiguous_instructions() -> None:
    assert apply_rules("不要加一张图像卡片", RULE_MANIFEST, rule_board()) is None
    assert apply_rules("把看板重新整理成上下两栏并给每张卡片加副标题", RULE_MANIFEST, rule_board()) is None
    assert apply_rules("", RULE_MANIFEST, rule_board()) is None
    assert apply_rules("加一张卡片", RULE_MANIFEST, None) is None


def test_rule_result_is_validated_and_deduped() -> None:
    first = apply_rules("加一张焊接面区域显示的输出图像卡片", RULE_MANIFEST, rule_board())
    assert first is not None
    again = apply_rules("加一张焊接面区域显示的输出图像卡片", RULE_MANIFEST, first["board"])
    assert again is not None
    assert len(cards_of(again["board"])) == len(cards_of(first["board"]))
    assert card_diff(first["board"], again["board"])["applied"] == 0


def test_ai_board_route_uses_rules_and_records_history(make_client: Any) -> None:
    client: TestClient = make_client()
    import_example(client)
    client.post(f"{API}/board/template")
    before = len(cards_of(client.get(f"{API}/board").json()["draft"]))
    assert before == 2

    body = client.post(
        f"{API}/ai/board",
        json={
            "instruction": "加一个显示焊接面区域显示输出图像的卡片和它的区域数量KPI",
            "save": True,
        },
    ).json()
    assert body["source"] == "rule"
    assert body["attempts"] == 0
    assert body["llm"] is None
    assert body["appliedCount"] == 2
    assert body["validation"]["ok"] is True
    assert body["reply"]
    assert body["saved"]["draft"] is True
    assert len(cards_of(client.get(f"{API}/board").json()["draft"])) == before + 2

    undone = client.post(f"{API}/board/undo").json()
    assert undone["restoredFrom"] == "history"
    assert len(cards_of(undone["board"])) == before


# --------------------------------------------------------------------------- 草稿撤销栈


def test_draft_history_records_draft_default_and_import(make_client: Any) -> None:
    client: TestClient = make_client()
    import_example(client)
    default = client.get(f"{API}/board").json()["draft"]
    base_count = len(cards_of(default))

    custom = board_document(
        [
            {"id": "root", "component": "BoardGrid", "columns": 12, "rowHeight": 96, "children": ["kpi_total"]},
            {
                "id": "kpi_total",
                "component": "KpiValue",
                "label": "产品总数",
                "value": {"@path": "/live/globals/ProductTotal"},
                "unit": "件",
                "tone": "neutral",
                "layout": {"x": 0, "y": 0, "w": 6, "h": 2},
            },
        ],
        title="自定义草稿",
    )
    saved = client.put(f"{API}/board/draft", json={"board": custom, "recordHistory": True})
    assert saved.status_code == 200, saved.text
    assert len(cards_of(client.get(f"{API}/board").json()["draft"])) == 1

    undone = client.post(f"{API}/board/undo").json()
    assert len(cards_of(undone["board"])) == base_count
    assert undone["remaining"] == 0
    assert "撤销" in undone["hint"]

    client.post(f"{API}/board/default")
    assert len(cards_of(client.get(f"{API}/board").json()["draft"])) == base_count
    client.post(f"{API}/board/import", json={"document": custom})
    assert len(cards_of(client.get(f"{API}/board").json()["draft"])) == 1
    restored = client.post(f"{API}/board/undo").json()
    assert len(cards_of(restored["board"])) == base_count


def test_draft_without_record_history_keeps_stack_empty(make_client: Any) -> None:
    client: TestClient = make_client()
    import_example(client)
    draft = client.get(f"{API}/board").json()["draft"]
    client.put(f"{API}/board/draft", json={"board": draft, "recordHistory": False})

    response = client.post(f"{API}/board/undo")
    assert response.status_code == 400
    assert response.json()["code"] == "UNDO_EMPTY"
    assert len(cards_of(client.get(f"{API}/board").json()["draft"])) == len(cards_of(draft))


def test_draft_history_is_capped(make_client: Any) -> None:
    client: TestClient = make_client()
    import_example(client)
    base = client.get(f"{API}/board").json()["draft"]
    for index in range(51):
        document = dict(base)
        document["title"] = f"草稿 {index}"
        response = client.put(f"{API}/board/draft", json={"board": document, "recordHistory": True})
        assert response.status_code == 200, response.text
        assert response.json()["unchanged"] is False

    first = client.post(f"{API}/board/undo").json()
    assert first["remaining"] == 49
    second = client.post(f"{API}/board/undo").json()
    assert second["remaining"] == 48


def test_saving_identical_draft_is_a_noop(make_client: Any) -> None:
    """L3：与当前草稿规范化等价的保存既不压撤销栈也不重写数据库。"""
    client: TestClient = make_client()
    import_example(client)
    draft = client.get(f"{API}/board").json()["draft"]
    before = client.get(f"{API}/board").json()["draftRevision"]

    saved = client.put(f"{API}/board/draft", json={"board": draft, "recordHistory": True}).json()
    assert saved["unchanged"] is True
    assert saved["revision"] == before
    assert client.get(f"{API}/board").json()["draftRevision"] == before

    undo = client.post(f"{API}/board/undo")
    assert undo.status_code == 400
    assert undo.json()["code"] == "UNDO_EMPTY"


# --------------------------------------------------------------------------- 消息装配


def test_board_messages_write_live_path(make_client: Any) -> None:
    client: TestClient = make_client(roots_key="ok")
    import_example(client)
    client.get(f"{API}/board")

    messages = client.get(f"{API}/board/messages").json()["messages"]
    assert len(messages) == 2
    surface = messages[0]["createSurface"]
    assert surface["surfaceId"] == "board"
    update = messages[1]["updateDataModel"]
    assert update["path"] == "/live"
    assert "live" not in update["value"]
    assert set(update["value"]) >= {"nodes", "queues", "globals", "stats", "trends", "communication"}

    prod = client.get(f"{API}/board/messages", params={"surfaceId": "board-prod", "source": "draft"}).json()["messages"]
    assert prod[0]["createSurface"]["surfaceId"] == "board-prod"
    assert prod[1]["updateDataModel"]["path"] == "/live"


def test_board_messages_source_selects_published_or_draft(make_client: Any) -> None:
    client: TestClient = make_client()
    import_example(client)
    client.get(f"{API}/board")
    published = client.post(f"{API}/board/publish", json={"note": "v1"}).json()["board"]

    custom = board_document(
        [
            {"id": "root", "component": "BoardGrid", "columns": 12, "rowHeight": 96, "children": ["kpi_total"]},
            {
                "id": "kpi_total",
                "component": "KpiValue",
                "label": "产品总数",
                "value": {"@path": "/live/globals/ProductTotal"},
                "unit": "件",
                "tone": "neutral",
                "layout": {"x": 0, "y": 0, "w": 6, "h": 2},
            },
        ],
        title="草稿",
    )
    client.put(f"{API}/board/draft", json={"board": custom})

    draft_messages = client.get(f"{API}/board/messages", params={"source": "draft"}).json()["messages"]
    published_messages = client.get(f"{API}/board/messages", params={"source": "published"}).json()["messages"]
    assert len(draft_messages[0]["createSurface"]["components"]) == 2
    assert len(published_messages[0]["createSurface"]["components"]) == len(published["components"])
    assert len(published_messages[0]["createSurface"]["components"]) > 2


def test_communication_status_reports_host_mapping(make_client: Any) -> None:
    client: TestClient = make_client(tcp_port=0, tcp_host_port=15088)
    status = client.get(f"{API}/communication/status").json()["tcp"]
    assert status["hostPort"] == 15088
    assert status["running"] is False


def test_state_drops_url_for_evicted_frames(make_client: Any) -> None:
    """帧缓存被清空后，/state 不再给出必然 404 的 imageUrl，前端据此显示“图像帧已失效”。"""
    client: TestClient = make_client()
    import_example(client)
    flow = manifest_of(client)["flows"][0]
    client.post(f"{API}/runs", json={"flowId": flow["id"]})

    display = node_of(flow, "indusmind.region-display")
    before = client.get(f"{API}/state").json()["live"]["nodes"][display["id"]]["outputs"]["image"]
    assert before["imageUrl"] == f"/api/v1/frames/{before['imageId']}"
    assert client.get(before["imageUrl"]).status_code == 200

    client.app.state.runtime.frames.clear()

    after = client.get(f"{API}/state").json()["live"]["nodes"][display["id"]]["outputs"]["image"]
    assert after["imageId"] == before["imageId"]
    assert after["imageUrl"] is None
    assert after["expired"] is True
    assert client.get(f"{API}/frames/{before['imageId']}").status_code == 404
