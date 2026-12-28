"""第 1 轮审查修复回归：H1/H2/H4/H5、M6/M7/M8/M9/M10/M11/M12 与 L1。"""

from __future__ import annotations

import asyncio
import copy
import json
import socket
import threading
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import (
    LOOPBACK,
    FakeGlobals,
    FakeQueues,
    build_settings,
    free_port,
    import_example,
    make_ctx,
    make_services,
    manifest_of,
)
from uiagent.a2ui.catalog import A2uiError, parse_response_text
from uiagent.a2ui.protocol import create_surface
from uiagent.a2ui.validator import validate_board
from uiagent.assets.browse import PathSecurityError
from uiagent.assets.path_mapping import PathMapping, resolve_source_path
from uiagent.communication.tcp_server import TcpServer
from uiagent.engine.runtime import _node_state
from uiagent.llm.rules import _finish, apply_rules, card_diff
from uiagent.operators import get_operator
from uiagent.operators.safe_expr import ExpressionError, evaluate

API = "/api/v1"
SUMMARY_FLOW_ID = "a2af2ec4-d67b-4c22-8b43-8ed58d1bdd35"
QUIET = {"queue_trigger_debounce_ms": 600_000}


def node_of(flow: dict[str, Any], op_id: str) -> dict[str, Any]:
    return next(node for node in flow["nodes"] if node["opId"] == op_id)


def flow_by_id(manifest: dict[str, Any], flow_id: str) -> dict[str, Any]:
    return next(item for item in manifest["flows"] if item["id"] == flow_id)


def run_op(op_id: str, ctx: Any, inputs: dict[str, Any] | None = None, params: dict[str, Any] | None = None) -> Any:
    definition = get_operator(op_id)
    assert definition is not None, f"算子未注册：{op_id}"
    return definition.execute(ctx, inputs or {}, params or {})


MANIFEST: dict[str, Any] = {
    "flows": [
        {
            "id": "f1",
            "name": "焊接面",
            "nodes": [
                {
                    "id": "n_bin",
                    "displayName": "二值化",
                    "opId": "indusmind.binarization",
                    "inputPorts": [{"id": "image", "label": "输入图", "valueType": "image"}],
                    "outputPorts": [{"id": "image", "label": "二值化图", "valueType": "image"}],
                    "intermediatePorts": [{"id": "mask", "label": "掩膜", "valueType": "image"}],
                },
                {
                    "id": "n_cc",
                    "displayName": "连通域",
                    "opId": "indusmind.connected-components",
                    "inputPorts": [{"id": "image", "label": "输入图", "valueType": "image"}],
                    "outputPorts": [{"id": "regions", "label": "区域", "valueType": "regions"}],
                    "intermediatePorts": [],
                },
            ],
        }
    ],
    "queues": [{"id": "dq-weld", "name": "焊接面结果队列"}],
    "globals": [{"name": "ProductTotal", "type": "int"}],
}


def kpi(card_id: str, label: str, *, x: int = 0, path: str = "/live/globals/ProductTotal") -> dict[str, Any]:
    return {
        "id": card_id,
        "component": "KpiValue",
        "label": label,
        "value": {"@path": path},
        "unit": "件",
        "tone": "neutral",
        "layout": {"x": x, "y": 0, "w": 3, "h": 2},
    }


def document(*cards: dict[str, Any]) -> dict[str, Any]:
    return {
        "components": [
            {
                "id": "root",
                "component": "BoardGrid",
                "columns": 12,
                "rowHeight": 96,
                "children": [card["id"] for card in cards],
            },
            *cards,
        ]
    }


def codes(report: dict[str, Any]) -> set[str]:
    return {item["code"] for item in report["errors"]}


# --------------------------------------------------------------------------- H1 否定式删除/清空


def test_rules_refuse_negated_delete_and_clear() -> None:
    board = document(kpi("kpi_total", "产品总数"), kpi("kpi_weld", "焊接面", x=3))
    for instruction in (
        "不要删除 焊接面",
        "别删 焊接面",
        "不要删掉产品总数",
        "勿删",
        "无需删除",
        "不要清空看板",
        "别清空画布",
        "不要把焊接面删掉",
        "删除第 1 张卡片，不要删除产品总数",
    ):
        assert apply_rules(instruction, MANIFEST, board) is None, instruction


def test_rules_still_apply_plain_delete_and_clear() -> None:
    board = document(kpi("kpi_total", "产品总数"), kpi("kpi_weld", "焊接面", x=3))
    deleted = apply_rules("删除 焊接面", MANIFEST, board)
    assert deleted is not None
    assert [card["id"] for card in deleted["board"]["components"] if card["id"] != "root"] == ["kpi_total"]
    assert deleted["diff"]["removed"] == 1

    cleared = apply_rules("清空画布", MANIFEST, board)
    assert cleared is not None
    assert [card["id"] for card in cleared["board"]["components"]] == ["root"]


def test_rules_refuse_delete_with_long_adverbial_negation() -> None:
    """否定词与删除动词之间的状语超过 12 字时仍必须判定为否定，绝不能误删。"""
    board = document(kpi("kpi_total", "产品总数"), kpi("kpi_weld", "焊接面", x=3))
    for instruction in (
        "不要在当前看板已经排满的情况下删除第 3 张卡片",
        "别把那些暂时还用不上的历史卡片删掉",
        "不用在还没有确认方案之前就把焊接面移除",
    ):
        assert apply_rules(instruction, MANIFEST, board) is None, instruction


def test_rules_delete_is_not_exempted_by_negation_in_another_clause() -> None:
    """否定词在前一个分句里时，后面的删除照常执行。"""
    board = document(kpi("kpi_total", "产品总数"), kpi("kpi_weld", "焊接面", x=3), kpi("kpi_ng", "NG 数", x=6))

    third = apply_rules("删除第 3 张卡片", MANIFEST, board)
    assert third is not None
    assert [card["id"] for card in third["board"]["components"] if card["id"] != "root"] == ["kpi_total", "kpi_weld"]

    second = apply_rules("不要等了，删除第 2 张", MANIFEST, board)
    assert second is not None
    assert [card["id"] for card in second["board"]["components"] if card["id"] != "root"] == ["kpi_total", "kpi_ng"]


# --------------------------------------------------------------------------- H2 安全表达式


def test_if_is_lazy_and_never_evaluates_the_untaken_branch() -> None:
    assert evaluate("if(x > 0, 100 / x, 0)", {"x": 0}) == 0
    assert evaluate("if(x > 0, 100 / x, 0)", {"x": 4}) == 25
    with pytest.raises(ExpressionError) as excinfo:
        evaluate("100 / x", {"x": 0})
    assert excinfo.value.code == "EXPRESSION_DIV_BY_ZERO"


def test_and_or_short_circuit() -> None:
    assert evaluate("x != 0 and 100 / x > 1", {"x": 0}) is False
    assert evaluate("x == 0 or 100 / x > 1", {"x": 0}) is True
    assert evaluate("x != 0 and 100 / x > 1", {"x": 4}) is True


def test_repeat_and_concat_results_are_capped_before_allocation() -> None:
    with pytest.raises(ExpressionError) as excinfo:
        evaluate("a * 100000000", {"a": "x"})
    assert excinfo.value.code == "EXPRESSION_RESULT_TOO_LARGE"

    with pytest.raises(ExpressionError) as excinfo:
        evaluate("[1, 2] * 100000", {})
    assert excinfo.value.code == "EXPRESSION_RESULT_TOO_LARGE"

    with pytest.raises(ExpressionError) as excinfo:
        evaluate("a + b", {"a": "x" * 60_000, "b": "y" * 60_000})
    assert excinfo.value.code == "EXPRESSION_RESULT_TOO_LARGE"

    assert evaluate("a + b", {"a": "x" * 10, "b": "y" * 10}) == "x" * 10 + "y" * 10


# --------------------------------------------------------------------------- H4 活绑定校验


def test_validator_accepts_declared_live_bindings() -> None:
    board = document(
        kpi("kpi_total", "产品总数"),
        {
            "id": "img",
            "component": "VisionImage",
            "title": "二值化图",
            "imageId": {"@path": "/live/nodes/n_bin/outputs/image"},
            "layout": {"x": 3, "y": 0, "w": 4, "h": 6},
        },
        {
            "id": "table",
            "component": "RegionTable",
            "title": "区域",
            "rows": {"@path": "/live/nodes/n_cc/outputs/regions"},
            "layout": {"x": 7, "y": 0, "w": 5, "h": 4},
        },
        {
            "id": "queue",
            "component": "TextValue",
            "label": "队列",
            "text": {"@path": "/live/queues/dq-weld"},
            "layout": {"x": 0, "y": 2, "w": 3, "h": 4},
        },
    )
    report = validate_board(board, MANIFEST)
    assert not (codes(report) & {"BINDING_TARGET_MISSING", "BINDING_TYPE_MISMATCH", "BINDING_PATH_UNKNOWN"})


def test_validator_rejects_missing_live_targets() -> None:
    board = document(
        kpi("kpi_ghost", "幽灵", path="/live/globals/Ghost"),
        {
            "id": "img",
            "component": "VisionImage",
            "title": "不存在的节点",
            "imageId": {"@path": "/live/nodes/n_ghost/outputs/image"},
            "layout": {"x": 3, "y": 0, "w": 4, "h": 6},
        },
        {
            "id": "queue",
            "component": "TextValue",
            "label": "队列",
            "text": {"@path": "/live/queues/dq-ghost"},
            "layout": {"x": 0, "y": 2, "w": 3, "h": 4},
        },
    )
    report = validate_board(board, MANIFEST)
    assert report["ok"] is False
    assert "BINDING_TARGET_MISSING" in codes(report)
    assert len([item for item in report["errors"] if item["code"] == "BINDING_TARGET_MISSING"]) == 3


def test_validator_rejects_type_incompatible_binding() -> None:
    board = document(kpi("kpi_image", "图像绑到 KPI", path="/live/nodes/n_bin/outputs/image"))
    report = validate_board(board, MANIFEST)
    assert report["ok"] is False
    assert "BINDING_TYPE_MISMATCH" in codes(report)
    mismatch = next(item for item in report["errors"] if item["code"] == "BINDING_TYPE_MISMATCH")
    assert mismatch["prop"] == "value"
    assert mismatch["valueType"] == "image"


# --------------------------------------------------------------------------- H5 未支持算子


def test_node_meta_exposes_unsupported_status_and_error_code(make_client: Any) -> None:
    client: TestClient = make_client(roots_key="ok")
    import_example(client)
    runtime = client.app.state.runtime
    flow = runtime.parsed.project.flows[0]
    node = flow.nodes[0]
    result = {
        "status": "unsupported",
        "okNg": None,
        "durationMs": 0.0,
        "finishedAt": 1.0,
        "warnings": [],
        "runId": "run_x",
        "error": {
            "code": "UNSUPPORTED_OPERATOR",
            "message": f"算子未注册：{node.operator.id}",
            "details": {"opId": node.operator.id},
        },
    }
    meta = _node_state(node, flow, result, runtime.frames)["meta"]
    assert meta["status"] == "unsupported"
    assert meta["error"]["code"] == "UNSUPPORTED_OPERATOR"
    assert meta["errorCode"] == "UNSUPPORTED_OPERATOR"
    assert meta["opId"] == node.operator.id


def test_state_node_meta_shape_after_a_real_run(make_client: Any) -> None:
    client: TestClient = make_client(roots_key="ok")
    import_example(client)
    manifest = manifest_of(client)
    flow = manifest["flows"][0]
    client.post(f"{API}/runs", json={"flowId": flow["id"]})

    node = node_of(flow, "indusmind.binarization")
    meta = client.get(f"{API}/state").json()["live"]["nodes"][node["id"]]["meta"]
    assert meta["status"] == "ok"
    assert meta["error"] is None
    assert meta["errorCode"] is None
    assert set(meta) >= {
        "nodeId",
        "flowId",
        "flowName",
        "opId",
        "displayName",
        "status",
        "okNg",
        "durationMs",
        "updatedAt",
        "warnings",
        "error",
        "errorCode",
        "runId",
    }


# --------------------------------------------------------------------------- M6 统计重置


def test_reset_stats_resets_recipe_stat_globals(make_client: Any) -> None:
    client: TestClient = make_client(roots_key="ok")
    import_example(client)
    runtime = client.app.state.runtime
    for name, value in (("ProductTotal", 7), ("ProductOK", 5), ("ProductNG", 2), ("ProductRate", 71.4)):
        runtime.set_global(name, value)

    body = client.post(f"{API}/stats/reset").json()
    assert body["runsTotal"] == 0
    assert body["lastRun"] is None

    globals_now = client.get(f"{API}/state").json()["live"]["globals"]
    assert globals_now["ProductTotal"] == 0
    assert globals_now["ProductOK"] == 0
    assert globals_now["ProductNG"] == 0
    assert globals_now["ProductRate"] == 0


# --------------------------------------------------------------------------- M7 运行入口与别名


def test_run_rejects_unknown_and_incomplete_modes(make_client: Any) -> None:
    client: TestClient = make_client(roots_key="ok")
    import_example(client)

    unknown = client.post(f"{API}/runs", json={"mode": "everything"})
    assert unknown.status_code == 400
    assert unknown.json()["code"] == "BAD_REQUEST"

    assert client.post(f"{API}/runs", json={"mode": "node"}).status_code == 400
    assert client.post(f"{API}/runs", json={"mode": "flow"}).status_code == 400


def test_run_stop_is_an_alias_of_continuous_stop(make_client: Any) -> None:
    client: TestClient = make_client(roots_key="ok")
    import_example(client)
    assert client.post(f"{API}/runs/stop").json() == {"running": False, "flows": []}

    started = client.post(f"{API}/runs/continuous", json={"intervalMs": 50}).json()
    assert started["running"] is True
    stopped = client.post(f"{API}/runs/stop").json()
    assert stopped["running"] is False
    assert stopped["flows"] == started["flows"]


def test_post_node_params_matches_put_and_supports_scope(make_client: Any) -> None:
    client: TestClient = make_client(roots_key="ok")
    import_example(client)
    flow = manifest_of(client)["flows"][0]
    node = node_of(flow, "indusmind.binarization")

    put = client.put(f"{API}/nodes/{node['id']}/params", json={"values": {"invert": True}})
    post = client.post(f"{API}/nodes/{node['id']}/params", json={"values": {"invert": True}})
    assert put.status_code == 200
    assert post.status_code == 200
    assert post.json()["overrides"] == {"invert": True}
    assert post.json()["scope"] == "none"

    scoped = client.post(
        f"{API}/nodes/{node['id']}/params",
        json={"values": {"invert": True}, "scope": "node"},
    )
    assert scoped.status_code == 200, scoped.text
    body = scoped.json()
    assert body["scope"] == "node"
    assert body["run"]["scope"] == "node"
    # 现场流程的上游是图像节点，不进缓存 → 必须明确回退为整流程重跑并写明原因。
    assert body["fallback"] == "upstream-rerun"
    assert body["run"]["missingUpstream"]


def test_node_scope_rerun_reuses_cached_upstream_when_available(make_client: Any) -> None:
    client: TestClient = make_client(roots_key="ok", **QUIET)
    import_example(client)
    manifest = manifest_of(client)
    summary = flow_by_id(manifest, SUMMARY_FLOW_ID)
    runtime = client.app.state.runtime

    for queue_name, face in (
        ("焊接面结果队列", "焊接面"),
        ("皇冠面结果队列", "皇冠面"),
        ("外圆面结果队列", "外圆面"),
    ):
        runtime.queues.push(queue_name, {"结果": f"{face}结果:true,缺陷区域个数:0"})

    record = client.post(f"{API}/runs", json={"mode": "flow", "flowId": SUMMARY_FLOW_ID}).json()
    assert record["status"] == "ok"

    node = node_of(summary, "indusmind.format-text")
    body = client.post(f"{API}/nodes/{node['id']}/params", json={"values": {}, "scope": "node"}).json()
    assert body["scope"] == "node"
    assert body["fallback"] is None
    assert body["run"]["reusedUpstream"]
    assert body["run"]["missingUpstream"] == []


def test_node_latest_and_runs_latest_aliases(make_client: Any) -> None:
    client: TestClient = make_client(roots_key="ok")
    import_example(client)
    flow = manifest_of(client)["flows"][0]
    record = client.post(f"{API}/runs", json={"flowId": flow["id"]}).json()

    node = node_of(flow, "indusmind.binarization")
    result = client.get(f"{API}/nodes/{node['id']}/result")
    latest = client.get(f"{API}/nodes/{node['id']}/latest")
    assert latest.status_code == 200
    assert latest.json() == result.json()

    run = client.get(f"{API}/runs/latest").json()["run"]
    assert run["runId"] == record["runId"]


# --------------------------------------------------------------------------- M9 解析回退与历史


def _good_message() -> dict[str, Any]:
    return create_surface(
        "board",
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
    )


def test_parse_response_text_falls_back_to_fence_and_bare_json() -> None:
    payload = json.dumps([_good_message()], ensure_ascii=False)
    fenced = "好的，看板如下：\n```json\n" + payload + "\n```"
    bare = "看板：\n" + payload + "\n以上。"

    for text in (fenced, bare):
        messages = parse_response_text(text)
        assert messages
        assert messages[0]["createSurface"]["components"][0]["id"] == "root"


def test_parse_response_text_does_not_swallow_prose_braces() -> None:
    with pytest.raises(A2uiError):
        parse_response_text("这里没有看板 {只是普通说明}，也不是 JSON。")


def test_parse_response_text_tries_every_candidate() -> None:
    """前一个候选不是看板时必须继续往后试，不能因为「捞到一段 JSON」就放弃。"""
    payload = json.dumps([_good_message()], ensure_ascii=False)
    for text in (
        "先给个占位数组 [1, 2, 3]，真正的看板在这里：\n" + payload,
        '占位对象 {"a": 1}，真正的看板在这里：\n' + payload,
        "```json\n这是数组：\n" + payload + "\n```",
    ):
        messages = parse_response_text(text)
        assert messages, text
        assert messages[0]["createSurface"]["components"][0]["id"] == "root"


def test_parse_response_text_reports_failure_when_no_candidate_compiles() -> None:
    with pytest.raises(A2uiError) as excinfo:
        parse_response_text('只有占位：[1, 2, 3] 和 {"a": 1}，没有看板。')
    assert excinfo.value.code == "A2UI_PARSE_FAILED"


# --------------------------------------------------------------------------- M10 卡片签名


def test_moving_a_card_counts_as_a_change() -> None:
    before = document(kpi("kpi_total", "产品总数"), kpi("kpi_weld", "焊接面", x=3))
    after = document(kpi("kpi_total", "产品总数"), kpi("kpi_weld", "焊接面", x=6))
    assert card_diff(before, after) == {"added": 0, "removed": 0, "changed": 1, "total": 2, "applied": 1}


def test_changing_a_title_counts_as_a_change() -> None:
    before = document(kpi("kpi_total", "产品总数"))
    after = document(kpi("kpi_total", "合格数"))
    diff = card_diff(before, after)
    assert diff["changed"] == 1
    assert diff["applied"] == 1


def test_receipt_reports_adjusted_cards() -> None:
    before = document(kpi("kpi_total", "产品总数"), kpi("kpi_weld", "焊接面", x=3))
    after = copy.deepcopy(before)
    after["components"][2]["layout"]["x"] = 6

    result = _finish(before, after, "已按本地规则处理：焊接面。", MANIFEST)
    assert result is not None
    assert result["diff"]["changed"] == 1
    assert result["appliedCount"] == 1
    assert "调整 1" in result["reply"]


# --------------------------------------------------------------------------- M11 通信与变量算子


def test_receive_data_row_num_exposes_all_rows(tmp_path: Path) -> None:
    queues = FakeQueues()
    queues.push("dq", {"结果": "a"})
    queues.push("dq", {"结果": "b"})
    ctx = make_ctx(make_services(build_settings(tmp_path), queues=queues), node_id="n1")

    result = run_op(
        "indusmind.receive-data",
        ctx,
        {},
        {"source": "data-queue", "data_queue": "dq", "outputs": "out0#0", "row_num": 2, "split_info": ","},
    )
    assert result.outputs["rows"] == [{"结果": "a"}, {"结果": "b"}]
    assert result.outputs["out0"] == "b"
    assert result.intermediates["received"]["rows"] == 2
    assert queues.rows["dq"] == []


def test_receive_data_takes_exactly_row_num_rows(tmp_path: Path) -> None:
    queues = FakeQueues()
    queues.push("dq", {"结果": "a"})
    queues.push("dq", {"结果": "b"})
    ctx = make_ctx(make_services(build_settings(tmp_path), queues=queues), node_id="n1")

    result = run_op(
        "indusmind.receive-data",
        ctx,
        {},
        {"source": "data-queue", "data_queue": "dq", "outputs": "out0#0", "row_num": 1, "split_info": ","},
    )
    assert result.outputs["out0"] == "a"
    assert queues.rows["dq"] == [{"结果": "b"}]


def test_variable_calculation_initialize_resets_before_reading_globals(tmp_path: Path) -> None:
    globals_ = FakeGlobals({"ProductTotal": 5})
    ctx = make_ctx(make_services(build_settings(tmp_path), globals_=globals_))

    result = run_op(
        "indusmind.variable-calculation",
        ctx,
        {},
        {
            "expression": "ProductTotal + 1",
            "name": "ProductTotal",
            "output_type": "int",
            "initial_value": "0",
            "initialize": True,
        },
    )
    assert result.outputs["out_int"] == 1
    assert globals_.values["ProductTotal"] == 1


# --------------------------------------------------------------------------- M12 来源路径越界


def test_resolve_source_path_rejects_escapes(tmp_path: Path) -> None:
    root = tmp_path / "images"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "link").symlink_to(outside, target_is_directory=True)
    mapping = PathMapping(())

    for raw in ("../etc", "/etc/passwd", str(root / "link")):
        with pytest.raises(PathSecurityError) as excinfo:
            resolve_source_path(raw, (root,), mapping)
        assert excinfo.value.code == "PATH_FORBIDDEN", raw

    # Windows 路径的 ".." 不会逃逸：未命中映射表时只取末段目录名挂到图片根目录下。
    traversal = resolve_source_path("H:/data/../../etc", (root,), mapping)
    assert traversal["origin"] == "basename-fallback"
    assert traversal["path"] == (root / "etc").resolve()


def test_resolve_source_path_keeps_windows_mapping_and_fallback(tmp_path: Path) -> None:
    root = tmp_path / "images"
    (root / "weld_surface").mkdir(parents=True)
    mapping = PathMapping.from_env(f"H:/data={root}")

    mapped = resolve_source_path("H:/data/weld_surface", (root,), mapping)
    assert mapped["origin"] == "mapped"
    assert mapped["path"] == (root / "weld_surface").resolve()

    fallback = resolve_source_path("H:/other/weld_surface", (root,), PathMapping(()))
    assert fallback["origin"] == "basename-fallback"
    assert fallback["path"] == (root / "weld_surface").resolve()


# --------------------------------------------------------------------------- L1 TCP 发送侧


def test_broadcast_drops_connection_closed_by_peer() -> None:
    async def main() -> dict[str, Any]:
        server = TcpServer(LOOPBACK, 0, on_line=lambda text: None)
        await server.start()
        _reader, writer = await asyncio.open_connection(LOOPBACK, server.bound_port)
        await asyncio.sleep(0.05)
        assert server.connection_count() == 1
        writer.close()
        await writer.wait_closed()
        await asyncio.sleep(0.1)
        count = server.connection_count()
        recipients = server.broadcast("迟到的消息\r\n")
        await server.stop()
        return {"count": count, "recipients": recipients}

    result = asyncio.run(main())
    assert result["count"] == 0
    assert result["recipients"] == 0


def test_outbox_is_bounded_and_drops_slow_consumers() -> None:
    async def main() -> dict[str, Any]:
        server = TcpServer(LOOPBACK, 0, outbox_max_items=2, on_line=lambda text: None)
        await server.start()
        _reader, writer = await asyncio.open_connection(LOOPBACK, server.bound_port)
        await asyncio.sleep(0.05)
        connection = next(iter(server._connections.values()))
        for payload in (b"a", b"b", b"c"):
            server._enqueue(connection, payload)
        status = server.status()
        writer.close()
        await server.stop()
        return status

    status = asyncio.run(main())
    assert status["connections"] == 0
    assert status["dropped"] >= 1


def test_tcp_bind_failure_is_exposed_in_status_and_health(make_client: Any) -> None:
    port = free_port()
    blocker = socket.socket()
    blocker.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    blocker.bind((LOOPBACK, port))
    blocker.listen(1)
    try:
        client: TestClient = make_client(roots_key="ok", tcp_port=port)
        status = client.get(f"{API}/communication/status").json()
        assert status["tcp"]["running"] is False
        assert status["bindError"]
        health = client.get(f"{API}/health").json()
        assert health["bindError"]
    finally:
        blocker.close()


def _drain_until(ws: Any, wanted: str, limit: int = 30, timeout: float = 15.0) -> list[dict[str, Any]]:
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


def test_board_read_endpoints_do_not_touch_the_draft(make_client: Any) -> None:
    client: TestClient = make_client(roots_key="ok")
    import_example(client)
    assert client.post(f"{API}/board/default").status_code == 200

    before = client.get(f"{API}/board/draft").json()
    assert before["draft"] is not None
    assert client.get(f"{API}/board/published").json() == {"published": None, "version": 0}
    template = client.get(f"{API}/board/template").json()["template"]
    assert template["components"]
    assert client.get(f"{API}/board/draft").json() == before


def test_board_messages_published_is_404_until_published(make_client: Any) -> None:
    client: TestClient = make_client(roots_key="ok")
    import_example(client)

    response = client.get(f"{API}/board/messages", params={"source": "published"})
    assert response.status_code == 404
    assert response.json()["code"] == "BOARD_NOT_PUBLISHED"

    assert client.post(f"{API}/board/default").status_code == 200
    assert client.post(f"{API}/board/publish", json={}).status_code == 200
    assert client.get(f"{API}/board/messages", params={"source": "published"}).status_code == 200


def test_board_draft_and_publish_events_are_broadcast(make_client: Any) -> None:
    client: TestClient = make_client(roots_key="ok")
    import_example(client)

    with client.websocket_connect(f"{API}/ws?snapshot=false") as ws:
        assert ws.receive_json()["type"] == "hello"
        client.post(f"{API}/board/default", headers={"X-Client-Id": "editor-1"})
        draft_messages = _drain_until(ws, "board.draft.updated")
        client.post(f"{API}/board/publish", json={"note": "v"}, headers={"X-Client-Id": "editor-1"})
        publish_messages = _drain_until(ws, "board.published")

    draft_event = next(
        event for batch in draft_messages for event in batch.get("events", []) if event["type"] == "board.draft.updated"
    )
    assert draft_event["origin"] == "editor-1"
    assert draft_event["version"] >= 1
    assert draft_event["schemeId"]

    publish_event = next(
        event for batch in publish_messages for event in batch.get("events", []) if event["type"] == "board.published"
    )
    assert publish_event["origin"] == "editor-1"
    assert publish_event["note"] == "v"
    assert publish_event["version"] >= 1
