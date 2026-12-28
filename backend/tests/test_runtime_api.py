"""运行时 REST 契约测试：系统与方案、运行与在线改参、节点结果与帧、统计、资产、通信、看板与 AI。"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from conftest import EXAMPLE_NAME, SAMPLE_IMAGES, STATION_DIRS, import_example, manifest_of

API = "/api/v1"
# 关闭队列异步触发，避免后台汇总流程干扰统计与运行记录断言
QUIET = {"queue_trigger_debounce_ms": 600_000}


def wait_for(predicate: Callable[[], Any], timeout: float = 15.0, interval: float = 0.05) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    return None


def node_of(flow: dict[str, Any], op_id: str) -> dict[str, Any]:
    return next(node for node in flow["nodes"] if node["opId"] == op_id)


def board_with(*cards: dict[str, Any]) -> dict[str, Any]:
    return {
        "formatVersion": 1,
        "protocolVersion": "1.0",
        "catalogId": "https://uiagent.local/catalogs/vision/v1",
        "surfaceId": "board",
        "title": "测试看板",
        "note": "",
        "components": [
            {
                "id": "root",
                "component": "BoardGrid",
                "columns": 12,
                "rowHeight": 96,
                "children": [card["id"] for card in cards],
            },
            *cards,
        ],
    }


def kpi_card(card_id: str = "kpi_total", **extra: Any) -> dict[str, Any]:
    card: dict[str, Any] = {
        "id": card_id,
        "component": "KpiValue",
        "label": "产品总数",
        "value": {"@path": "/live/globals/ProductTotal"},
        "unit": "件",
        "tone": "neutral",
        "layout": {"x": 0, "y": 0, "w": 6, "h": 2},
    }
    card.update(extra)
    return card


def error_codes(response: Any) -> set[str]:
    body = response.json()
    details = body.get("details") or {}
    items = details.get("errors") or []
    return {item.get("code", "") for item in items if isinstance(item, dict)}


# --------------------------------------------------------------------------- 系统与方案


def test_health_reports_unloaded_scheme(client: TestClient) -> None:
    body = client.get(f"{API}/health").json()
    assert body["status"] == "ok"
    assert body["schemeLoaded"] is False
    assert body["schemeId"] is None
    assert body["tcp"]["running"] is False
    assert body["llm"]["configured"] is False
    assert "count" in body["frames"]


def test_operators_catalog_lists_fourteen_plugins(client: TestClient) -> None:
    body = client.get(f"{API}/operators").json()
    ids = [item["opId"] for item in body["operators"]]
    assert body["count"] == 14
    assert len(set(ids)) == 14
    assert all(item["opId"].startswith("indusmind.") for item in body["operators"])
    assert all(
        {"opId", "displayName", "paramsSchema", "inputPorts", "outputPorts"} <= set(item) for item in body["operators"]
    )


def test_examples_endpoint_lists_real_example(client: TestClient) -> None:
    body = client.get(f"{API}/examples").json()
    names = {item["name"] for item in body["examples"]}
    assert EXAMPLE_NAME in names
    entry = next(item for item in body["examples"] if item["name"] == EXAMPLE_NAME)
    assert entry["sizeBytes"] > 10_000


def test_import_example_loads_scheme(client: TestClient) -> None:
    imported = import_example(client)
    assert imported["flows"] == 4
    assert imported["nodes"] == 51
    assert imported["sourceName"] == EXAMPLE_NAME
    assert imported["diagnostics"] == []

    current = client.get(f"{API}/schemes/current").json()
    assert current["loaded"] is True
    assert current["flows"] == 4
    assert current["nodes"] == 51
    assert current["schemeId"] == imported["schemeId"]

    listed = client.get(f"{API}/schemes").json()
    assert listed["activeId"] == imported["schemeId"]
    assert [item["id"] for item in listed["schemes"]] == [imported["schemeId"]]


def test_import_example_rejects_unknown_and_traversal(client: TestClient) -> None:
    missing = client.post(f"{API}/schemes/import-example", json={"name": "不存在.improject"})
    assert missing.status_code == 404
    assert missing.json()["code"] == "NOT_FOUND"

    traversal = client.post(f"{API}/schemes/import-example", json={"name": "../../etc/passwd"})
    assert traversal.status_code == 404
    assert client.get(f"{API}/health").json()["schemeLoaded"] is False


def test_import_json_and_export_roundtrip(client: TestClient, example_path: Path) -> None:
    content = example_path.read_text(encoding="utf-8")
    response = client.post(f"{API}/schemes/import-json", json={"content": content, "sourceName": "roundtrip.improject"})
    assert response.status_code == 200, response.text
    assert response.json()["sourceName"] == "roundtrip.improject"

    exported = client.get(f"{API}/schemes/export").json()
    assert exported["schemaVersion"] == 6
    assert len(exported["project"]["flows"]) == 4

    restored = client.post(f"{API}/schemes/restore")
    assert restored.status_code == 200
    assert restored.json()["restored"] is True


def test_import_multipart_file(client: TestClient, example_path: Path) -> None:
    response = client.post(
        f"{API}/schemes/import",
        files={"file": (EXAMPLE_NAME, example_path.read_bytes(), "application/json")},
    )
    assert response.status_code == 200, response.text
    assert response.json()["flows"] == 4


def test_import_rejects_broken_json(client: TestClient) -> None:
    response = client.post(f"{API}/schemes/import", files={"file": ("bad.improject", b"not json", "application/json")})
    assert response.status_code == 422
    assert response.json()["code"] == "RECIPE_INVALID"


def test_manifest_endpoint_matches_recipe(client: TestClient) -> None:
    import_example(client)
    manifest = manifest_of(client)
    assert manifest["schemaVersion"] == 6
    assert [flow["nodeCount"] for flow in manifest["flows"]] == [10, 10, 10, 21]
    assert [queue["id"] for queue in manifest["queues"]] == ["dq-weld", "dq-crown", "dq-outer"]
    assert {item["name"] for item in manifest["globals"]} == {"ProductTotal", "ProductOK"}
    assert all(node["supported"] for flow in manifest["flows"] for node in flow["nodes"])


def test_manifest_without_scheme_returns_422(client: TestClient) -> None:
    response = client.get(f"{API}/manifest")
    assert response.status_code == 422
    assert response.json()["code"] == "RECIPE_INVALID"


# --------------------------------------------------------------------------- 运行与状态


def test_state_before_run_is_idle(client: TestClient) -> None:
    import_example(client)
    live = client.get(f"{API}/state").json()["live"]
    assert live["scheme"]["flows"] == 4
    assert len(live["nodes"]) == 51
    assert set(live["queues"]) == {"dq-weld", "dq-crown", "dq-outer"}
    assert live["globals"] == {"ProductTotal": 0, "ProductOK": 0}
    assert all(node["meta"]["status"] == "idle" for node in live["nodes"].values())
    assert live["continuous"]["running"] is False


def test_run_ok_root_yields_ok(make_client: Any) -> None:
    client = make_client(roots_key="ok", **QUIET)
    import_example(client)
    manifest = manifest_of(client)
    flow = manifest["flows"][0]

    record = client.post(f"{API}/runs", json={"flowId": flow["id"]}).json()
    assert record["status"] == "ok"
    assert record["summary"] == {
        "total": 10,
        "ok": 10,
        "ng": 0,
        "error": 0,
        "skipped": 0,
        "empty": 0,
        "unsupported": 0,
    }
    assert record["flowName"] == "焊接面"
    assert record["trigger"] == {"kind": "manual", "source": "api"}
    assert [node["status"] for node in record["nodes"]] == ["ok"] * 10

    load = node_of(flow, "indusmind.image-load")
    result = client.get(f"{API}/nodes/{load['id']}/result").json()
    info = result["intermediates"]["source_info"]
    assert info["origin"] == "basename-fallback"
    assert info["fileName"] == "ok_001.png"
    assert info["total"] == 6
    assert result["outputs"]["image"]["kind"] == "image"

    condition = node_of(flow, "indusmind.condition-check")
    assert client.get(f"{API}/nodes/{condition['id']}/result").json()["outputs"]["ok_ng"] is True


def test_run_ng_root_yields_ng(make_client: Any) -> None:
    client = make_client(roots_key="ng", **QUIET)
    import_example(client)
    flow = manifest_of(client)["flows"][0]

    record = client.post(f"{API}/runs", json={"flowId": flow["id"]}).json()
    assert record["status"] == "ng"
    assert record["summary"]["ng"] == 1
    assert record["summary"]["ok"] == 9

    condition = node_of(flow, "indusmind.condition-check")
    result = client.get(f"{API}/nodes/{condition['id']}/result").json()
    assert result["status"] == "ng"
    assert result["okNg"] is False
    assert result["outputs"]["ok_ng"] is False


def test_run_accepts_flow_name(make_client: Any) -> None:
    client = make_client(**QUIET)
    import_example(client)
    record = client.post(f"{API}/runs", json={"flowId": "皇冠面"}).json()
    assert record["flowName"] == "皇冠面"
    assert record["status"] == "ok"


def test_run_unknown_flow_returns_404(client: TestClient) -> None:
    import_example(client)
    response = client.post(f"{API}/runs", json={"flowId": "不存在的流程"})
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


def test_run_without_scheme_returns_422(client: TestClient) -> None:
    response = client.post(f"{API}/runs", json={"flowId": "焊接面"})
    assert response.status_code == 422
    assert response.json()["code"] == "RECIPE_INVALID"


# --------------------------------------------------------------------------- 在线改参


def test_node_params_exposes_schema_and_overrides(make_client: Any) -> None:
    client = make_client(**QUIET)
    import_example(client)
    flow = manifest_of(client)["flows"][0]
    node = node_of(flow, "indusmind.binarization")

    body = client.get(f"{API}/nodes/{node['id']}/params").json()
    assert body["nodeId"] == node["id"]
    assert body["opId"] == "indusmind.binarization"
    assert body["overrides"] == {}
    assert body["recipeParams"]["method"]["value"] == "otsu"
    keys = {spec["key"] for spec in body["schema"]}
    assert {"method", "threshold", "invert"} <= keys


def test_online_param_override_changes_verdict(make_client: Any) -> None:
    client = make_client(roots_key="ok", **QUIET)
    import_example(client)
    flow = manifest_of(client)["flows"][0]
    condition = node_of(flow, "indusmind.condition-check")

    assert client.post(f"{API}/runs", json={"flowId": flow["id"]}).json()["status"] == "ok"

    updated = client.put(f"{API}/nodes/{condition['id']}/params", json={"values": {"conditions": "integer1,5,10"}})
    assert updated.status_code == 200
    assert updated.json()["overrides"] == {"conditions": "integer1,5,10"}
    assert client.post(f"{API}/runs", json={"flowId": flow["id"]}).json()["status"] == "ng"

    manifest = manifest_of(client)
    entry = next(
        item
        for item in node_of(manifest["flows"][0], "indusmind.condition-check")["params"]
        if item["key"] == "conditions"
    )
    assert entry["overridden"] is True
    assert entry["value"] == "integer1,5,10"

    cleared = client.delete(f"{API}/nodes/{condition['id']}/params", params={"keys": "conditions"})
    assert cleared.json()["overrides"] == {}
    assert client.post(f"{API}/runs", json={"flowId": flow["id"]}).json()["status"] == "ok"


def test_param_override_rejects_unknown_key(make_client: Any) -> None:
    client = make_client(**QUIET)
    import_example(client)
    node = node_of(manifest_of(client)["flows"][0], "indusmind.connected-components")

    response = client.put(f"{API}/nodes/{node['id']}/params", json={"values": {"nope": 1}})
    assert response.status_code == 400
    assert response.json()["code"] == "PARAM_INVALID"
    assert "PARAM_UNKNOWN" in error_codes(response)


def test_param_override_rejects_out_of_range(make_client: Any) -> None:
    client = make_client(**QUIET)
    import_example(client)
    node = node_of(manifest_of(client)["flows"][0], "indusmind.connected-components")

    response = client.put(f"{API}/nodes/{node['id']}/params", json={"values": {"max_area": 10**13}})
    assert response.status_code == 400
    assert "MAX_VIOLATION" in error_codes(response)


def test_param_reset_clears_all_overrides(make_client: Any) -> None:
    client = make_client(**QUIET)
    import_example(client)
    node = node_of(manifest_of(client)["flows"][0], "indusmind.binarization")
    client.put(f"{API}/nodes/{node['id']}/params", json={"values": {"invert": True, "threshold": 128}})

    body = client.delete(f"{API}/nodes/{node['id']}/params").json()
    assert body["overrides"] == {}
    assert client.get(f"{API}/nodes/{node['id']}/params").json()["overrides"] == {}


def test_params_for_unknown_node_return_404(client: TestClient) -> None:
    import_example(client)
    assert client.get(f"{API}/nodes/ghost/params").status_code == 404


# --------------------------------------------------------------------------- 节点结果与帧


def test_node_result_before_run_returns_404(client: TestClient) -> None:
    import_example(client)
    node = node_of(manifest_of(client)["flows"][0], "indusmind.to-gray")
    response = client.get(f"{API}/nodes/{node['id']}/result")
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


def test_node_result_unknown_node_returns_404(client: TestClient) -> None:
    import_example(client)
    assert client.get(f"{API}/nodes/ghost/result").status_code == 404


def test_frame_endpoint_serves_png(make_client: Any) -> None:
    client = make_client(**QUIET)
    import_example(client)
    flow = manifest_of(client)["flows"][0]
    client.post(f"{API}/runs", json={"flowId": flow["id"]})

    display = node_of(flow, "indusmind.region-display")
    image = client.get(f"{API}/nodes/{display['id']}/result").json()["outputs"]["image"]
    response = client.get(image["imageUrl"])
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.headers["cache-control"] == "no-store"
    assert response.content.startswith(b"\x89PNG")
    assert image["width"] > 0 and image["height"] > 0


def test_frame_unknown_id_returns_404(client: TestClient) -> None:
    response = client.get(f"{API}/frames/frm_missing")
    assert response.status_code == 404


# --------------------------------------------------------------------------- 统计与运行记录


def test_stats_track_runs_and_reset(make_client: Any) -> None:
    client = make_client(**QUIET)
    import_example(client)
    flow = manifest_of(client)["flows"][0]
    client.post(f"{API}/runs", json={"flowId": flow["id"]})

    stats = client.get(f"{API}/stats").json()
    assert stats["runsTotal"] == 1
    assert stats["flows"][flow["id"]]["runs"] == 1
    assert stats["flows"][flow["id"]]["count_ok"] == 1
    assert stats["flows"][flow["id"]]["lastStatus"] == "ok"
    assert stats["lastRun"]["flowId"] == flow["id"]

    after = client.post(f"{API}/stats/reset").json()
    assert after["runsTotal"] == 0
    assert after["flows"][flow["id"]]["runs"] == 0
    assert after["lastRun"] is None


def test_recent_runs_respects_limit(make_client: Any) -> None:
    client = make_client(**QUIET)
    import_example(client)
    flow = manifest_of(client)["flows"][0]
    client.post(f"{API}/runs", json={"flowId": flow["id"]})
    client.post(f"{API}/runs", json={"flowId": flow["id"]})

    runs = client.get(f"{API}/runs/recent?limit=1").json()["runs"]
    assert len(runs) == 1
    assert runs[0]["flowId"] == flow["id"]
    assert runs[0]["status"] == "ok"
    assert runs[0]["trigger"]["kind"] == "manual"
    assert runs[0]["summary"]["total"] == 10


def test_recent_runs_without_scheme_is_empty(client: TestClient) -> None:
    assert client.get(f"{API}/runs/recent").json() == {"runs": []}


def test_continuous_run_start_and_stop(make_client: Any) -> None:
    client = make_client(**QUIET)
    import_example(client)
    flow = manifest_of(client)["flows"][0]

    started = client.post(f"{API}/runs/continuous", json={"flowIds": [flow["id"]]}).json()
    assert started == {"running": True, "flows": [flow["id"]], "intervalMs": 50}
    assert client.get(f"{API}/state").json()["live"]["continuous"]["running"] is True

    def has_continuous_run() -> Any:
        runs = client.get(f"{API}/runs/recent?limit=50").json()["runs"]
        return [item for item in runs if item["trigger"].get("kind") == "continuous"]

    assert wait_for(has_continuous_run), "连续运行应至少产生一次运行记录"

    stopped = client.post(f"{API}/runs/continuous/stop").json()
    assert stopped["running"] is False
    assert client.get(f"{API}/state").json()["live"]["continuous"]["running"] is False


def test_queue_push_triggers_summary_flow(make_client: Any) -> None:
    client = make_client()
    import_example(client)
    manifest = manifest_of(client)
    summary = manifest["flows"][3]
    for flow in manifest["flows"][:3]:
        assert client.post(f"{API}/runs", json={"flowId": flow["id"]}).json()["status"] == "ok"

    def summary_run() -> Any:
        runs = client.get(f"{API}/runs/recent?limit=50").json()["runs"]
        return [item for item in runs if item["flowId"] == summary["id"]]

    runs = wait_for(summary_run)
    assert runs, "三个工位队列入队后应异步触发汇总流程"
    assert runs[0]["trigger"]["kind"] == "queue"

    queues = {item["id"]: item for item in client.get(f"{API}/communication/queues").json()["queues"]}
    assert queues["dq-weld"]["pushed"] >= 1
    assert queues["dq-weld"]["taken"] >= 1
    assert client.get(f"{API}/state").json()["live"]["globals"]["ProductTotal"] >= 1


# --------------------------------------------------------------------------- 输入源资产


def test_assets_roots_and_browse(make_client: Any, sample_dirs: dict[str, Path]) -> None:
    client = make_client()
    roots = client.get(f"{API}/assets/roots").json()["roots"]
    assert len(roots) == 2
    assert roots[0]["path"] == str(sample_dirs["ok"].resolve())
    assert roots[0]["exists"] is True
    assert roots[0]["subdirCount"] == 3

    body = client.get(f"{API}/assets/browse", params={"path": str(sample_dirs["ok"])}).json()
    assert {item["name"] for item in body["directories"]} == set(STATION_DIRS)
    assert body["imageCount"] == 0
    station = client.get(f"{API}/assets/browse", params={"path": body["directories"][0]["path"]}).json()
    assert station["imageCount"] == 6


def test_browse_rejects_path_outside_roots(client: TestClient) -> None:
    response = client.get(f"{API}/assets/browse", params={"path": "/etc"})
    assert response.status_code == 400
    assert response.json()["code"] == "PATH_FORBIDDEN"


def test_browse_rejects_missing_directory(make_client: Any, sample_dirs: dict[str, Path]) -> None:
    client = make_client()
    response = client.get(f"{API}/assets/browse", params={"path": str(sample_dirs["ok"] / "不存在")})
    assert response.status_code == 400
    assert response.json()["code"] == "PATH_FORBIDDEN"


def test_upload_input_set_saves_images(client: TestClient) -> None:
    source = SAMPLE_IMAGES / STATION_DIRS[0]
    files = [("files", (path.name, path.read_bytes(), "image/png")) for path in sorted(source.glob("ok_*.png"))[:2]]
    response = client.post(f"{API}/assets/input-sets", files=files)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert len(body["saved"]) == 2
    assert body["rejected"] == []
    assert Path(body["path"]).is_dir()
    assert sorted(item["name"] for item in body["saved"]) == ["ok_001.png", "ok_002.png"]


def test_upload_rejects_non_image(client: TestClient) -> None:
    response = client.post(f"{API}/assets/input-sets", files=[("files", ("fake.png", b"not an image", "image/png"))])
    assert response.status_code == 400
    assert response.json()["code"] == "BAD_REQUEST"
    assert "不是可解码的图像文件" in response.json()["message"]


def test_upload_rejects_oversized_file(client: TestClient) -> None:
    payload = b"\x00" * (1024 * 1024 + 16)
    response = client.post(f"{API}/assets/input-sets", files=[("files", ("big.png", payload, "image/png"))])
    assert response.status_code == 400
    assert "超过上限" in response.json()["message"]


def test_upload_rejects_too_many_files(client: TestClient) -> None:
    source = SAMPLE_IMAGES / STATION_DIRS[0]
    data = sorted(source.glob("ok_*.png"))[0].read_bytes()
    files = [("files", (f"img_{index}.png", data, "image/png")) for index in range(9)]
    response = client.post(f"{API}/assets/input-sets", files=files)
    assert response.status_code == 400
    assert "文件数量" in response.json()["message"]


def test_upload_sanitizes_traversal_filename(client: TestClient) -> None:
    source = SAMPLE_IMAGES / STATION_DIRS[0]
    data = sorted(source.glob("ok_*.png"))[0].read_bytes()
    response = client.post(
        f"{API}/assets/input-sets",
        files=[("files", ("../../evil name.png", data, "image/png"))],
    )
    assert response.status_code == 200, response.text
    saved = response.json()["saved"][0]
    assert "/" not in saved["name"] and ".." not in saved["name"]
    assert Path(saved["path"]).parent == Path(response.json()["path"])


def test_source_override_and_clear(make_client: Any, sample_dirs: dict[str, Path]) -> None:
    client = make_client(roots_key="ok", **QUIET)
    import_example(client)
    flow = manifest_of(client)["flows"][0]
    load = node_of(flow, "indusmind.image-load")
    target = str(sample_dirs["ok"] / STATION_DIRS[1])

    updated = client.put(f"{API}/nodes/{load['id']}/source", json={"path": target})
    assert updated.status_code == 200
    assert updated.json()["sourcePath"] == str(Path(target).resolve())

    client.post(f"{API}/runs", json={"flowId": flow["id"]})
    info = client.get(f"{API}/nodes/{load['id']}/result").json()["intermediates"]["source_info"]
    assert info["origin"] == "override"
    assert info["resolvedPath"] == str(Path(target).resolve())

    cleared = client.delete(f"{API}/nodes/{load['id']}/source").json()
    assert cleared["sourcePath"] is None
    client.post(f"{API}/runs", json={"flowId": flow["id"]})
    info_after = client.get(f"{API}/nodes/{load['id']}/result").json()["intermediates"]["source_info"]
    assert info_after["origin"] == "basename-fallback"


def test_source_override_rejects_path_outside_roots(make_client: Any) -> None:
    client = make_client(**QUIET)
    import_example(client)
    load = node_of(manifest_of(client)["flows"][0], "indusmind.image-load")
    response = client.put(f"{API}/nodes/{load['id']}/source", json={"path": "/etc"})
    assert response.status_code == 400
    assert response.json()["code"] == "PATH_FORBIDDEN"


# --------------------------------------------------------------------------- 通信


def test_communication_status_and_queues(client: TestClient) -> None:
    import_example(client)
    body = client.get(f"{API}/communication/status").json()
    assert body["tcp"]["running"] is False
    assert body["tcp"]["hostPort"] == client.app.state.settings.tcp_host_port
    assert [item["id"] for item in body["queues"]] == ["dq-weld", "dq-crown", "dq-outer"]
    assert all(item["depth"] == 0 for item in body["queues"])
    assert client.get(f"{API}/communication/queues").json() == {"queues": body["queues"]}


def test_communication_send_without_clients(client: TestClient) -> None:
    response = client.post(f"{API}/communication/send", json={"text": "OK,1"})
    assert response.status_code == 200
    assert response.json() == {"sent": True, "recipients": 0, "bytes": 4}


def test_tcp_simulated_receive_triggers_flow(make_client: Any) -> None:
    client = make_client(**QUIET)
    import_example(client)
    flow = manifest_of(client)["flows"][1]

    response = client.post(f"{API}/communication/simulate-receive", json={"text": "crown_surface,trigger"})
    assert response.json() == {"accepted": True, "text": "crown_surface,trigger"}

    def tcp_run() -> Any:
        runs = client.get(f"{API}/runs/recent?limit=50").json()["runs"]
        return [item for item in runs if item["trigger"].get("kind") == "tcp"]

    runs = wait_for(tcp_run)
    assert runs, "TCP 触发事件应产生一次流程运行"
    assert runs[0]["flowId"] == flow["id"]
    assert runs[0]["trigger"]["text"] == "crown_surface,trigger"
    assert runs[0]["status"] == "ok"


def test_tcp_unmatched_line_is_recorded(make_client: Any) -> None:
    client = make_client(**QUIET)
    import_example(client)
    client.post(f"{API}/communication/simulate-receive", json={"text": "hello"})

    tcp = client.get(f"{API}/communication/status").json()["tcp"]
    assert tcp["lastReceived"] == "hello"
    assert tcp["rx"][-1]["text"] == "hello"
    assert tcp["rx"][-1]["source"] == "simulated"
    assert client.get(f"{API}/runs/recent").json()["runs"] == []


# --------------------------------------------------------------------------- 看板


def test_board_requires_scheme(client: TestClient) -> None:
    response = client.get(f"{API}/board")
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


def test_board_default_draft_and_publish(client: TestClient) -> None:
    import_example(client)
    board = client.get(f"{API}/board").json()
    components = board["draft"]["components"]
    assert board["published"] is None
    assert components[0]["id"] == "root"
    assert components[0]["component"] == "BoardGrid"
    assert len(components) == 12
    assert board["versions"] == []

    published = client.post(f"{API}/board/publish", json={"note": "首次发布"}).json()
    assert published["version"] == 1
    assert published["validation"]["ok"] is True
    versions = client.get(f"{API}/board/versions").json()["versions"]
    assert [item["version"] for item in versions] == [1]
    assert versions[0]["note"] == "首次发布"
    assert client.get(f"{API}/board").json()["published"] is not None


def test_board_template_undo_and_rollback(client: TestClient) -> None:
    import_example(client)
    client.get(f"{API}/board")
    client.post(f"{API}/board/publish", json={"note": "v1"})

    template = client.post(f"{API}/board/template").json()
    assert template["validation"]["ok"] is True
    assert [item["id"] for item in template["board"]["components"]] == ["root", "kpi_total", "btn_run"]

    undone = client.post(f"{API}/board/undo").json()
    assert undone["restoredFrom"] == "history"
    assert undone["remaining"] == 0
    assert len(undone["board"]["components"]) == 12

    empty = client.post(f"{API}/board/undo")
    assert empty.status_code == 400
    assert empty.json()["code"] == "UNDO_EMPTY"

    rolled = client.post(f"{API}/board/rollback", json={"version": 1}).json()
    assert rolled["restoredFrom"] == 1
    assert rolled["version"] == 2
    assert len(rolled["board"]["components"]) == 12


def test_board_rollback_unknown_version_returns_400(client: TestClient) -> None:
    import_example(client)
    client.get(f"{API}/board")
    response = client.post(f"{API}/board/rollback", json={"version": 99})
    assert response.status_code == 400
    assert response.json()["code"] == "BOARD_VERSION_NOT_FOUND"


def test_board_export_import_roundtrip(client: TestClient) -> None:
    import_example(client)
    client.get(f"{API}/board")
    exported = client.get(f"{API}/board/export").json()
    assert exported["protocolVersion"] == "1.0"

    response = client.post(f"{API}/board/import", json={"document": exported})
    assert response.status_code == 200, response.text
    assert response.json()["validation"]["ok"] is True

    bad = client.post(f"{API}/board/import", json={"document": {"title": "无组件"}})
    assert bad.status_code == 400
    assert bad.json()["code"] == "BOARD_IMPORT_INVALID"


def test_board_messages_are_a2ui_v1(client: TestClient) -> None:
    import_example(client)
    messages = client.get(f"{API}/board/messages").json()["messages"]
    assert len(messages) == 2
    assert [message["version"] for message in messages] == ["1.0", "1.0"]
    surface = messages[0]["createSurface"]
    assert surface["surfaceId"] == "board"
    assert surface["catalogId"] == "https://uiagent.local/catalogs/vision/v1"
    assert surface["components"][0]["id"] == "root"
    assert "nodes" in messages[1]["updateDataModel"]["value"]


def test_board_accepts_valid_custom_draft(client: TestClient) -> None:
    import_example(client)
    response = client.put(f"{API}/board/draft", json={"board": board_with(kpi_card())})
    assert response.status_code == 200, response.text
    assert response.json()["validation"]["ok"] is True
    assert client.get(f"{API}/board").json()["draft"]["title"] == "测试看板"


def test_board_rejects_empty_components(client: TestClient) -> None:
    import_example(client)
    response = client.put(f"{API}/board/draft", json={"board": {"components": []}})
    assert response.status_code == 400
    assert response.json()["code"] == "BOARD_INVALID"
    assert "COMPONENTS_EMPTY" in error_codes(response)


def test_board_rejects_unknown_component(client: TestClient) -> None:
    import_example(client)
    card = kpi_card(card_id="weird", component="Hologram")
    response = client.put(f"{API}/board/draft", json={"board": board_with(card)})
    assert response.status_code == 400
    assert "COMPONENT_UNKNOWN" in error_codes(response)


def test_board_rejects_function_call_binding(client: TestClient) -> None:
    import_example(client)
    card = kpi_card(value={"@call": "sum", "args": ["/live/globals/ProductTotal"]})
    response = client.put(f"{API}/board/draft", json={"board": board_with(card)})
    assert response.status_code == 400
    assert "FUNCTION_CALL_FORBIDDEN" in error_codes(response)


def test_board_rejects_binding_outside_live(client: TestClient) -> None:
    import_example(client)
    card = kpi_card(value={"@path": "/secrets/token"})
    response = client.put(f"{API}/board/draft", json={"board": board_with(card)})
    assert response.status_code == 400
    assert "BINDING_PATH_INVALID" in error_codes(response)


def test_board_rejects_overlapping_layout(client: TestClient) -> None:
    import_example(client)
    first = kpi_card(card_id="kpi_a")
    second = kpi_card(card_id="kpi_b")
    response = client.put(f"{API}/board/draft", json={"board": board_with(first, second)})
    assert response.status_code == 400
    assert "LAYOUT_OVERLAP" in error_codes(response)


def test_board_rejects_action_outside_whitelist(client: TestClient) -> None:
    import_example(client)
    card = {
        "id": "btn_bad",
        "component": "ActionButton",
        "label": "危险操作",
        "action": {"event": {"name": "scheme.delete", "context": {}}},
        "layout": {"x": 0, "y": 0, "w": 6, "h": 2},
    }
    response = client.put(f"{API}/board/draft", json={"board": board_with(card)})
    assert response.status_code == 400
    assert "ACTION_NOT_ALLOWED" in error_codes(response)


def test_board_validate_reports_without_writing(client: TestClient) -> None:
    import_example(client)
    report = client.post(f"{API}/board/validate", json={"board": board_with(kpi_card())}).json()
    assert report["ok"] is True
    assert report["errors"] == []

    broken = client.post(
        f"{API}/board/validate",
        json={"board": board_with(kpi_card(value={"@path": "/live/globals/ProductTotal"}), kpi_card(card_id="dup"))},
    ).json()
    assert broken["ok"] is False
    assert {item["code"] for item in broken["errors"]} >= {"LAYOUT_OVERLAP"}
    assert len(client.get(f"{API}/board").json()["draft"]["components"]) == 12


# --------------------------------------------------------------------------- AI


def test_ai_prompt_contains_official_sections(client: TestClient) -> None:
    body = client.get(f"{API}/ai/prompt").json()
    assert len(body["baseRules"]) > 1000
    assert "VisionImage" in body["catalogInstructions"]
    assert "BoardGrid" in body["catalogInstructions"]
    prompt = body["systemPrompt"]
    for token in (
        '"reply"',
        '"ops"',
        '"op":"add"',
        '"op":"remove"',
        '"op":"update"',
        '"op":"replace"',
        '"op":"clear"',
        '"replace":true',
        '"widgets"',
        '"match"',
    ):
        assert token in prompt, token
    assert "/live/nodes/<nodeId>/outputs/<portId>" not in prompt, "模型不再手写绑定路径，绑定由后端编译"


def test_ai_ping_without_gateway_returns_502(client: TestClient) -> None:
    response = client.post(f"{API}/ai/ping", json={"prompt": "hi"})
    assert response.status_code == 502
    assert response.json()["code"] == "LLM_NOT_CONFIGURED"


def test_ai_board_without_gateway_returns_502(client: TestClient) -> None:
    import_example(client)
    response = client.post(f"{API}/ai/board", json={"instruction": "生成一个看板"})
    assert response.status_code == 502
    assert response.json()["code"] == "LLM_NOT_CONFIGURED"


def test_ai_board_rejects_empty_instruction(client: TestClient) -> None:
    import_example(client)
    response = client.post(f"{API}/ai/board", json={"instruction": "   "})
    assert response.status_code == 400
    assert response.json()["code"] == "INSTRUCTION_EMPTY"


def test_json_body_shape_is_stable(client: TestClient) -> None:
    body = client.get(f"{API}/health").json()
    assert json.dumps(body, ensure_ascii=False)
    assert set(body) == {
        "status",
        "version",
        "schemeLoaded",
        "schemeId",
        "schemeName",
        "tcp",
        "frames",
        "llm",
        "bindError",
    }
    assert body["bindError"] is None
