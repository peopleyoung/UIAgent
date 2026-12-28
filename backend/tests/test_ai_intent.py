"""意图/操作编译器单元测试：ops 语义、卡片匹配、排版、解析容错与「绝不编造绑定」。

模型只输出紧凑意图 JSON，这里逐条验证后端确定性编译：增删改换清、复合顺序、全量替换、
未提及卡片逐字段原样保留、root.children 同步、结果必须过 ``validate_board_document``，
以及定位不到流程/节点/端口/卡片时跳过并说明、看板保持不变。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from conftest import build_settings
from uiagent.a2ui.board import validate_board_document
from uiagent.a2ui.catalog import A2uiError
from uiagent.a2ui.protocol import binding, board_document
from uiagent.config import Settings
from uiagent.llm.gateway import LlmGateway
from uiagent.llm.intent import (
    IntentError,
    build_manifest_digest,
    compile_intent,
    compile_widget,
    parse_intent_text,
    resolve_flows,
    resolve_nodes,
    resolve_port,
)
from uiagent.llm.orchestrator import INTENT_RETRY_SKELETON, BoardOrchestrator

SECRET = "sk-test-do-not-print"
HOST = "gateway.local"
BASE_URL = f"https://{HOST}/v1"

MANIFEST: dict[str, Any] = {
    "flows": [
        {
            "id": "f1",
            "name": "焊接面",
            "nodes": [
                {
                    "id": "n_bin",
                    "opId": "indusmind.binarization",
                    "displayName": "二值化 1",
                    "inputPorts": [{"id": "image", "label": "输入图", "valueType": "image"}],
                    "outputPorts": [{"id": "image", "label": "二值图", "valueType": "image"}],
                    "intermediatePorts": [{"id": "mask", "label": "前景掩膜", "valueType": "gray_image"}],
                },
                {
                    "id": "n_cc",
                    "opId": "indusmind.connected-components",
                    "displayName": "连通域分析 1",
                    "inputPorts": [{"id": "image", "label": "输入图", "valueType": "image"}],
                    "outputPorts": [{"id": "regions", "label": "区域列表", "valueType": "regions"}],
                    "intermediatePorts": [],
                },
                {
                    "id": "n_judge",
                    "opId": "indusmind.condition",
                    "displayName": "条件判定 2",
                    "inputPorts": [{"id": "integer1", "label": "输入", "valueType": "integer"}],
                    "outputPorts": [{"id": "ok_ng", "label": "判定结果", "valueType": "boolean"}],
                    "intermediatePorts": [],
                },
            ],
        },
        {
            "id": "f2",
            "name": "皇冠面",
            "nodes": [
                {
                    "id": "n_bin2",
                    "opId": "indusmind.binarization",
                    "displayName": "二值化 2",
                    "inputPorts": [{"id": "image", "label": "输入图", "valueType": "image"}],
                    "outputPorts": [{"id": "image", "label": "二值图", "valueType": "image"}],
                    "intermediatePorts": [],
                },
                {
                    "id": "n_judge2",
                    "opId": "indusmind.condition",
                    "displayName": "条件判定 1",
                    "inputPorts": [],
                    "outputPorts": [{"id": "ok_ng", "label": "判定结果", "valueType": "boolean"}],
                    "intermediatePorts": [],
                },
            ],
        },
    ],
    "queues": [{"id": "dq-weld", "name": "焊接面结果队列"}],
    "globals": [
        {"name": "ProductTotal", "type": "int", "comment": "累计检测总数"},
        {"name": "ProductOK", "type": "int"},
        {"name": "ProductNG", "type": "int"},
        {"name": "ProductRate", "type": "double"},
    ],
}


def base_board() -> dict[str, Any]:
    return board_document(
        [
            {
                "id": "root",
                "component": "BoardGrid",
                "columns": 12,
                "rowHeight": 96,
                "children": ["kpi_total", "lamp_weld", "lamp_crown", "img_crown"],
            },
            {
                "id": "kpi_total",
                "component": "KpiValue",
                "label": "产品总数",
                "value": binding("/live/globals/ProductTotal"),
                "unit": "件",
                "tone": "neutral",
                "subtext": "累计检测总数",
                "layout": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "id": "lamp_weld",
                "component": "OkNgLamp",
                "label": "焊接面 判定",
                "value": binding("/live/nodes/n_judge/outputs/ok_ng"),
                "subtext": binding("/live/nodes/n_judge/meta/status"),
                "layout": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "id": "lamp_crown",
                "component": "OkNgLamp",
                "label": "皇冠面 判定",
                "value": binding("/live/nodes/n_judge2/outputs/ok_ng"),
                "subtext": binding("/live/nodes/n_judge2/meta/status"),
                "layout": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "id": "img_crown",
                "component": "VisionImage",
                "title": "皇冠面 检测图像",
                "caption": "二值化 2",
                "imageId": binding("/live/nodes/n_bin2/outputs/image/imageId"),
                "imageUrl": binding("/live/nodes/n_bin2/outputs/image/imageUrl"),
                "overlays": binding("/live/nodes/n_bin2/outputs/image/overlays"),
                "status": binding("/live/nodes/n_bin2/meta/status"),
                "showOverlays": True,
                "layout": {"x": 0, "y": 2, "w": 4, "h": 4},
            },
        ],
        title="UIAgent 默认看板",
        note="测试基线",
    )


def cards_of(document: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(item["id"]): item for item in document["components"] if item.get("id") != "root"}


def children_of(document: dict[str, Any]) -> list[str]:
    root = next(item for item in document["components"] if item.get("id") == "root")
    return [str(child) for child in root["children"]]


def assert_valid(result: dict[str, Any]) -> None:
    report = validate_board_document(result["board"], MANIFEST)
    assert report["ok"] is True, report["errors"]
    assert result["validation"]["ok"] is True, result["validation"]["errors"]


def compile_ops(ops: list[dict[str, Any]], board: dict[str, Any] | None = None) -> dict[str, Any]:
    return compile_intent({"reply": "已处理。", "ops": ops}, MANIFEST, board if board is not None else base_board())


def node_of(manifest: dict[str, Any], node_id: str) -> dict[str, Any]:
    for flow in manifest["flows"]:
        for node in flow["nodes"]:
            if node["id"] == node_id:
                return node
    raise AssertionError(node_id)


# --------------------------------------------------------------------------- 意图解析容错


def test_parse_intent_text_accepts_bare_fenced_and_prose() -> None:
    payload = {"reply": "已删除判定灯。", "ops": [{"op": "remove", "match": {"kind": "okNg"}}]}
    body = json.dumps(payload, ensure_ascii=False)
    for text in (
        body,
        f"```json\n{body}\n```",
        f"好的，我来处理。\n```json\n{body}\n```",
        f"<think>先看看当前看板</think>{body}",
    ):
        assert parse_intent_text(text) == payload


def test_parse_intent_text_skips_non_intent_fragments() -> None:
    payload = {"reply": "看板未变化。", "ops": []}
    body = json.dumps(payload, ensure_ascii=False)
    text = f'{{"无关":1}} 前面这段不是 JSON：{{不是 JSON}}\n{body}'
    assert parse_intent_text(text) == payload


def test_parse_intent_text_rejects_output_without_intent_object() -> None:
    for text in ("我不太清楚", '[{"op":"remove"}]', "<a2ui-json>[]</a2ui-json>"):
        with pytest.raises(IntentError) as excinfo:
            parse_intent_text(text)
        assert excinfo.value.code == "INTENT_PARSE_FAILED"


# --------------------------------------------------------------------------- widget 编译


def test_compile_widget_node_output_image() -> None:
    card, error = compile_widget({"kind": "image", "flow": "焊接面", "node": "二值化 1"}, MANIFEST)
    assert error is None
    assert card["component"] == "VisionImage"
    assert card["imageUrl"] == {"@path": "/live/nodes/n_bin/outputs/image/imageUrl"}
    assert card["status"] == {"@path": "/live/nodes/n_bin/meta/status"}
    assert card["verdict"] == {"@path": "/live/nodes/n_bin/meta/okNg"}
    assert card["title"].startswith("焊接面 二值化 1")


def test_compile_widget_intermediate_gray_image() -> None:
    card, error = compile_widget(
        {"kind": "image", "node": "二值化 1", "direction": "intermediates", "port": "前景掩膜"}, MANIFEST
    )
    assert error is None
    assert card["imageId"] == {"@path": "/live/nodes/n_bin/intermediates/mask/imageId"}
    assert card["imageUrl"] == {"@path": "/live/nodes/n_bin/intermediates/mask/imageUrl"}


def test_compile_widget_region_table() -> None:
    card, error = compile_widget({"kind": "regions", "node": "连通域分析 1"}, MANIFEST)
    assert error is None
    assert card["component"] == "RegionTable"
    assert card["rows"] == {"@path": "/live/nodes/n_cc/outputs/regions/items"}


def test_compile_widget_ok_ng_lamp() -> None:
    card, error = compile_widget({"kind": "okNg", "node": "条件判定 2"}, MANIFEST)
    assert error is None
    assert card["component"] == "OkNgLamp"
    assert card["value"] == {"@path": "/live/nodes/n_judge/outputs/ok_ng"}


def test_compile_widget_global_kpi() -> None:
    card, error = compile_widget({"kind": "metric", "global": "ProductTotal", "title": "产品总数"}, MANIFEST)
    assert error is None
    assert card == {
        "component": "KpiValue",
        "label": "产品总数",
        "value": {"@path": "/live/globals/ProductTotal"},
        "unit": "件",
        "tone": "neutral",
        "subtext": "累计检测总数",
    }
    rate, error = compile_widget({"kind": "metric", "global": "ProductRate"}, MANIFEST)
    assert error is None
    assert rate["unit"] == "%"
    assert rate["tone"] == "good"


def test_compile_widget_trend() -> None:
    card, error = compile_widget({"kind": "trend", "flow": "焊接面"}, MANIFEST)
    assert error is None
    assert card["component"] == "TrendChart"
    assert card["values"] == {"@path": "/live/trends/verdict:f1"}
    duration, error = compile_widget({"kind": "trend", "flow": "皇冠面", "metric": "duration"}, MANIFEST)
    assert error is None
    assert duration["values"] == {"@path": "/live/trends/duration:f2"}
    assert duration["unit"] == "ms"


def test_compile_widget_buttons() -> None:
    card, error = compile_widget({"kind": "button", "action": "flow.run", "flow": "皇冠面"}, MANIFEST)
    assert error is None
    assert card["component"] == "ActionButton"
    assert card["action"] == {"event": {"name": "flow.run", "context": {"flowId": "f2"}}}

    reset, error = compile_widget({"kind": "button", "action": "param.reset", "node": "二值化 1"}, MANIFEST)
    assert error is None
    assert reset["action"]["event"]["context"] == {"nodeId": "n_bin"}

    missing, error = compile_widget({"kind": "button", "action": "param.reset"}, MANIFEST)
    assert missing is None
    assert error == "param.reset 按钮必须绑定一个真实节点"

    denied, error = compile_widget({"kind": "button", "action": "shell.exec"}, MANIFEST)
    assert denied is None
    assert "不支持的动作按钮事件" in str(error)


def test_compile_widget_queue_tcp_and_stats() -> None:
    queue, error = compile_widget({"kind": "queue", "queue": "焊接面结果队列"}, MANIFEST)
    assert error is None
    assert queue["value"] == {"@path": "/live/queues/dq-weld"}

    tcp, error = compile_widget({"kind": "tcp"}, MANIFEST)
    assert error is None
    assert tcp["value"] == {"@path": "/live/communication"}

    stats, error = compile_widget({"kind": "stats"}, MANIFEST)
    assert error is None
    assert stats["value"] == {"@path": "/live/stats/runsTotal"}

    unknown, error = compile_widget({"kind": "queue", "queue": "不存在的队列"}, MANIFEST)
    assert unknown is None
    assert error == "找不到数据队列：不存在的队列"


def test_compile_widget_never_fabricates_bindings() -> None:
    for spec, expected in (
        ({"kind": "image", "node": "幽灵节点"}, "找不到节点：幽灵节点"),
        ({"kind": "image", "node": "二值化 1", "flow": "不存在的流程"}, "找不到节点：不存在的流程 / 二值化 1"),
        ({"kind": "okNg", "node": "二值化 1"}, "没有匹配端口"),
        ({"kind": "regions", "node": "二值化 1", "port": "不存在的端口"}, "没有匹配端口"),
        ({"kind": "metric", "global": "NotExist"}, "全局变量不存在：NotExist"),
        ({"kind": "趋势爆炸图", "node": "二值化 1"}, "未知的 widget 类型"),
        ({"kind": "image"}, "widget 缺少 node"),
    ):
        card, error = compile_widget(spec, MANIFEST)
        assert card is None, spec
        assert expected in str(error), (spec, error)


# --------------------------------------------------------------------------- 流程/节点/端口解析容错


def test_resolve_nodes_accepts_id_label_spacing_and_chinese_numerals() -> None:
    for ref in ("n_judge", "条件判定 2", "条件判定2", " 条件判定 二 ", "条件判定二号"):
        matched = resolve_nodes(MANIFEST, None, ref)
        assert [node["id"] for _, node in matched] == ["n_judge"], ref


def test_resolve_nodes_is_flow_scoped_and_reports_missing_flow() -> None:
    assert [node["id"] for _, node in resolve_nodes(MANIFEST, "皇冠面", "二值化")] == ["n_bin2"]
    assert [node["id"] for _, node in resolve_nodes(MANIFEST, "焊接面", "二值化")] == ["n_bin"]
    assert resolve_nodes(MANIFEST, "不存在的流程", "二值化 1") == []
    assert resolve_flows(MANIFEST, "不存在的流程") == []
    assert [flow["id"] for flow in resolve_flows(MANIFEST, "焊接")] == ["f1"]


def test_resolve_port_by_label_direction_and_kind() -> None:
    node = node_of(MANIFEST, "n_bin")
    assert resolve_port(node, "image", None, None) == ("outputs", node["outputPorts"][0])
    assert resolve_port(node, None, "intermediates", "前景掩膜") == ("intermediates", node["intermediatePorts"][0])
    assert resolve_port(node, None, None, "二值图") == ("outputs", node["outputPorts"][0])
    assert resolve_port(node, "regions", None, None) is None
    assert resolve_port(node, None, None, "不存在的端口") is None


def test_manifest_digest_lists_every_flow_node_and_port() -> None:
    digest = build_manifest_digest(MANIFEST)
    for token in (
        "[焊接面] id=f1",
        "[皇冠面] id=f2",
        "二值化 1 (id=n_bin)",
        "条件判定 2 (id=n_judge)",
        "mask=前景掩膜(gray_image)",
        "regions=区域列表(regions)",
        "ok_ng=判定结果(boolean)",
        "dq-weld=焊接面结果队列",
        "ProductRate(double)",
    ):
        assert token in digest, token


# --------------------------------------------------------------------------- add


def test_add_places_new_card_without_touching_existing_cards() -> None:
    before = base_board()
    result = compile_ops([{"op": "add", "widget": {"kind": "regions", "flow": "焊接面", "node": "连通域分析 1"}}])
    assert_valid(result)

    assert result["appliedCount"] == 1
    assert result["unchanged"] is False
    assert result["diff"] == {"added": 1, "removed": 0, "changed": 0, "total": 5, "applied": 1}

    after = cards_of(result["board"])
    for card_id, original in cards_of(before).items():
        assert after[card_id] == original, f"{card_id} 被改动了"

    added = [card for card_id, card in after.items() if card_id not in cards_of(before)]
    assert len(added) == 1
    assert added[0]["component"] == "RegionTable"
    assert added[0]["layout"]["w"] == 6
    assert children_of(result["board"])[-1] == added[0]["id"]


def test_add_all_widget_kinds_into_one_board() -> None:
    result = compile_ops(
        [
            {"op": "add", "widget": {"kind": "image", "node": "二值化 1"}},
            {"op": "add", "widget": {"kind": "image", "node": "二值化 1", "direction": "intermediates"}},
            {"op": "add", "widget": {"kind": "regions", "node": "连通域分析 1"}},
            {"op": "add", "widget": {"kind": "okNg", "node": "条件判定 2"}},
            {"op": "add", "widget": {"kind": "metric", "global": "ProductTotal"}},
            {"op": "add", "widget": {"kind": "trend", "flow": "焊接面"}},
            {"op": "add", "widget": {"kind": "button", "action": "flow.run", "flow": "焊接面"}},
            {"op": "add", "widget": {"kind": "queue"}},
            {"op": "add", "widget": {"kind": "tcp"}},
            {"op": "add", "widget": {"kind": "stats"}},
        ]
    )
    assert_valid(result)
    assert result["appliedCount"] == 10
    components = [card["component"] for card in cards_of(result["board"]).values()]
    assert components.count("VisionImage") == 3
    assert components.count("RegionTable") == 1
    assert components.count("OkNgLamp") == 3
    assert components.count("KpiValue") == 3
    assert components.count("TrendChart") == 1
    assert components.count("ActionButton") == 1
    assert components.count("JsonValue") == 2


def test_add_skips_unresolvable_widget_and_keeps_board_unchanged() -> None:
    before = base_board()
    result = compile_ops([{"op": "add", "widget": {"kind": "image", "node": "幽灵节点"}}], before)

    assert result["unchanged"] is True
    assert result["appliedCount"] == 0
    assert result["board"] is before
    assert "找不到节点：幽灵节点" in result["reply"]
    assert cards_of(result["board"]) == cards_of(before)


# --------------------------------------------------------------------------- remove


@pytest.mark.parametrize(
    ("match", "expected"),
    [
        ({"index": 1}, ["kpi_total"]),
        ({"index": -1}, ["img_crown"]),
        ({"title": "产品总数"}, ["kpi_total"]),
        ({"node": "条件判定 1"}, ["lamp_crown"]),
        ({"kind": "okNg"}, ["lamp_weld", "lamp_crown"]),
        ({"flow": "皇冠面"}, ["lamp_crown", "img_crown"]),
        ({"flow": "皇冠面", "kind": "image"}, ["img_crown"]),
        ({"ids": ["kpi_total", "lamp_weld"]}, ["kpi_total", "lamp_weld"]),
        ({"component": "VisionImage"}, ["img_crown"]),
    ],
)
def test_remove_matches_by_every_supported_criterion(match: dict[str, Any], expected: list[str]) -> None:
    before = base_board()
    result = compile_ops([{"op": "remove", "match": match}])
    assert_valid(result)

    after = cards_of(result["board"])
    assert sorted(set(cards_of(before)) - set(after)) == sorted(expected), match
    assert result["diff"]["removed"] == len(expected)
    assert children_of(result["board"]) == [card_id for card_id in children_of(before) if card_id in after]
    for card_id, card in after.items():
        assert card == cards_of(before)[card_id], f"{card_id} 被改动了"


def test_remove_unmatched_card_keeps_board_unchanged() -> None:
    before = base_board()
    result = compile_ops([{"op": "remove", "match": {"title": "根本不存在的卡片"}}], before)

    assert result["unchanged"] is True
    assert result["board"] is before
    assert "没有找到匹配" in result["reply"]
    assert "产品总数" in result["reply"]


def test_remove_leaves_no_orphan_components() -> None:
    result = compile_ops([{"op": "remove", "match": {"flow": "皇冠面"}}])
    assert_valid(result)
    document = result["board"]
    assert children_of(document) == ["kpi_total", "lamp_weld"]
    assert sorted(cards_of(document)) == ["kpi_total", "lamp_weld"]


# --------------------------------------------------------------------------- update


def test_update_title_only_touches_the_matched_card() -> None:
    before = base_board()
    result = compile_ops([{"op": "update", "match": {"ids": ["kpi_total"]}, "set": {"title": "累计产量"}}])
    assert_valid(result)

    after = cards_of(result["board"])
    assert after["kpi_total"]["label"] == "累计产量"
    assert after["kpi_total"]["value"] == cards_of(before)["kpi_total"]["value"]
    assert after["kpi_total"]["layout"] == cards_of(before)["kpi_total"]["layout"]
    assert result["diff"] == {"added": 0, "removed": 0, "changed": 1, "total": 4, "applied": 1}
    for card_id in ("lamp_weld", "lamp_crown", "img_crown"):
        assert after[card_id] == cards_of(before)[card_id]


def test_update_rebinds_card_to_another_node_keeping_id_and_layout() -> None:
    before = base_board()
    result = compile_ops(
        [
            {
                "op": "update",
                "match": {"title": "皇冠面 判定"},
                "set": {"widget": {"kind": "okNg", "flow": "焊接面", "node": "条件判定 2"}},
            }
        ]
    )
    assert_valid(result)

    after = cards_of(result["board"])
    assert set(after) == set(cards_of(before))
    assert after["lamp_crown"]["value"] == {"@path": "/live/nodes/n_judge/outputs/ok_ng"}
    assert after["lamp_crown"]["layout"] == cards_of(before)["lamp_crown"]["layout"]
    assert after["kpi_total"] == cards_of(before)["kpi_total"]


def test_update_resize_without_overlap_leaves_others_untouched() -> None:
    before = base_board()
    result = compile_ops([{"op": "update", "match": {"ids": ["img_crown"]}, "set": {"layout": {"w": 6, "h": 4}}}])
    assert_valid(result)

    after = cards_of(result["board"])
    assert after["img_crown"]["layout"] == {"x": 0, "y": 2, "w": 6, "h": 4}
    for card_id in ("kpi_total", "lamp_weld", "lamp_crown"):
        assert after[card_id] == cards_of(before)[card_id], card_id


def test_update_move_to_top_position_keyword() -> None:
    result = compile_ops([{"op": "update", "match": {"ids": ["img_crown"]}, "set": {"position": "top"}}])
    assert_valid(result)
    after = cards_of(result["board"])
    assert after["img_crown"]["layout"]["y"] == 0
    assert after["img_crown"]["layout"]["w"] == 4
    assert after["img_crown"]["layout"]["h"] == 4


def test_update_resize_that_would_overlap_keeps_target_and_reslots_rest() -> None:
    result = compile_ops([{"op": "update", "match": {"ids": ["kpi_total"]}, "set": {"layout": {"w": 12, "h": 2}}}])
    assert_valid(result)

    after = cards_of(result["board"])
    assert after["kpi_total"]["layout"] == {"x": 0, "y": 0, "w": 12, "h": 2}
    assert sorted(after) == ["img_crown", "kpi_total", "lamp_crown", "lamp_weld"]
    codes = {error["code"] for error in result["validation"]["errors"]}
    assert "LAYOUT_OVERLAP" not in codes


# --------------------------------------------------------------------------- replace / clear


def test_replace_swaps_card_in_place_without_changing_count() -> None:
    before = base_board()
    result = compile_ops(
        [
            {
                "op": "replace",
                "match": {"ids": ["lamp_crown"]},
                "widget": {"kind": "okNg", "flow": "焊接面", "node": "条件判定 2"},
            }
        ]
    )
    assert_valid(result)

    after = cards_of(result["board"])
    assert sorted(after) == sorted(cards_of(before))
    assert after["lamp_crown"]["value"] == {"@path": "/live/nodes/n_judge/outputs/ok_ng"}
    assert after["lamp_crown"]["layout"] == cards_of(before)["lamp_crown"]["layout"]
    assert children_of(result["board"]) == children_of(before)
    assert result["diff"] == {"added": 0, "removed": 0, "changed": 1, "total": 4, "applied": 1}


def test_replace_can_change_component_type_keeping_slot() -> None:
    result = compile_ops(
        [
            {
                "op": "replace",
                "match": {"flow": "皇冠面", "kind": "image"},
                "widget": {"kind": "image", "flow": "焊接面", "node": "二值化 1", "port": "二值图"},
            }
        ]
    )
    assert_valid(result)
    after = cards_of(result["board"])
    assert after["img_crown"]["component"] == "VisionImage"
    assert after["img_crown"]["imageUrl"] == {"@path": "/live/nodes/n_bin/outputs/image/imageUrl"}
    assert after["img_crown"]["layout"] == {"x": 0, "y": 2, "w": 4, "h": 4}


def test_clear_empties_the_board_and_keeps_root() -> None:
    result = compile_ops([{"op": "clear"}])
    assert_valid(result)
    assert result["board"]["components"] == [
        {"id": "root", "component": "BoardGrid", "columns": 12, "rowHeight": 96, "children": []}
    ]
    assert result["diff"]["removed"] == 4
    assert result["appliedCount"] == 4


# --------------------------------------------------------------------------- 复合与全量替换


def test_composite_ops_apply_in_order() -> None:
    before = base_board()
    result = compile_ops(
        [
            {"op": "remove", "match": {"flow": "皇冠面"}},
            {"op": "add", "widget": {"kind": "regions", "flow": "焊接面", "node": "连通域分析 1"}},
            {"op": "update", "match": {"title": "产品总数"}, "set": {"title": "累计产量"}},
        ]
    )
    assert_valid(result)

    after = cards_of(result["board"])
    assert "lamp_crown" not in after and "img_crown" not in after
    assert after["kpi_total"]["label"] == "累计产量"
    assert after["lamp_weld"] == cards_of(before)["lamp_weld"]
    regions = [card for card in after.values() if card["component"] == "RegionTable"]
    assert len(regions) == 1
    assert result["diff"]["added"] == 1
    assert result["diff"]["removed"] == 2
    assert result["diff"]["changed"] == 1
    assert result["appliedCount"] == 4


def test_composite_order_matters() -> None:
    add_then_remove = compile_ops(
        [
            {"op": "add", "widget": {"kind": "okNg", "node": "条件判定 1"}},
            {"op": "remove", "match": {"kind": "okNg"}},
        ]
    )
    assert_valid(add_then_remove)
    assert [card["component"] for card in cards_of(add_then_remove["board"]).values()].count("OkNgLamp") == 0

    remove_then_add = compile_ops(
        [
            {"op": "remove", "match": {"kind": "okNg"}},
            {"op": "add", "widget": {"kind": "okNg", "node": "条件判定 1"}},
        ]
    )
    assert_valid(remove_then_add)
    assert [card["component"] for card in cards_of(remove_then_add["board"]).values()].count("OkNgLamp") == 1


def test_full_replacement_mode_rebuilds_board_from_widgets() -> None:
    before = base_board()
    result = compile_intent(
        {
            "reply": "已只保留焊接面的检测图像与判定灯。",
            "replace": True,
            "widgets": [
                {"kind": "image", "flow": "焊接面", "node": "二值化 1", "title": "焊接面 检测图像"},
                {"kind": "okNg", "flow": "焊接面", "node": "条件判定 2"},
            ],
        },
        MANIFEST,
        before,
    )
    assert_valid(result)

    after = cards_of(result["board"])
    assert len(after) == 2
    assert "kpi_total" not in after
    assert "img_crown" not in after
    assert children_of(result["board"]) == list(after)
    assert [card["component"] for card in after.values()] == ["VisionImage", "OkNgLamp"]
    assert result["board"]["title"] == "UIAgent 默认看板"
    assert result["diff"]["removed"] == 4
    assert result["diff"]["added"] == 2


def test_full_replacement_skips_unresolvable_widgets_without_filler() -> None:
    result = compile_intent(
        {
            "reply": "已重建看板。",
            "replace": True,
            "widgets": [
                {"kind": "image", "flow": "焊接面", "node": "二值化 1"},
                {"kind": "regions", "node": "幽灵节点"},
            ],
        },
        MANIFEST,
        base_board(),
    )
    assert_valid(result)
    after = cards_of(result["board"])
    assert len(after) == 1
    assert next(iter(after.values()))["component"] == "VisionImage"
    assert "找不到节点：幽灵节点" in result["reply"]


# --------------------------------------------------------------------------- 闲聊与非法意图


def test_chitchat_leaves_board_object_untouched() -> None:
    before = base_board()
    result = compile_intent({"reply": "我可以帮你增删改看板卡片。", "ops": []}, MANIFEST, before)

    assert result["unchanged"] is True
    assert result["appliedCount"] == 0
    assert result["board"] is before
    assert result["reply"].startswith("我可以帮你增删改看板卡片。")
    assert "当前共 4 张卡片（新增 0、删除 0、调整 0）" in result["reply"]


def test_unsupported_or_malformed_ops_are_noted_not_executed() -> None:
    before = base_board()
    result = compile_ops([{"op": "explode"}, "不是对象", {"op": "add"}], before)

    assert result["unchanged"] is True
    assert result["board"] is before
    assert "不支持的操作：explode" in result["reply"]
    assert "第 2 条操作不是对象" in result["reply"]


def test_compile_intent_rejects_malformed_intent() -> None:
    with pytest.raises(IntentError) as excinfo:
        compile_intent("不是对象", MANIFEST, base_board())  # type: ignore[arg-type]
    assert excinfo.value.code == "INTENT_INVALID"

    with pytest.raises(IntentError) as excinfo:
        compile_intent({"reply": "x", "ops": "全部"}, MANIFEST, base_board())
    assert excinfo.value.code == "INTENT_OPS_INVALID"

    with pytest.raises(IntentError) as excinfo:
        compile_intent({"reply": "x", "replace": True, "widgets": {}}, MANIFEST, base_board())
    assert excinfo.value.code == "INTENT_WIDGETS_INVALID"


def test_compile_intent_builds_from_scratch_when_board_missing() -> None:
    result = compile_intent(
        {"reply": "新建看板。", "ops": [{"op": "add", "widget": {"kind": "metric", "global": "ProductOK"}}]},
        MANIFEST,
        None,
    )
    assert_valid(result)
    assert len(cards_of(result["board"])) == 1
    assert result["board"]["components"][0]["children"] == list(cards_of(result["board"]))


# --------------------------------------------------------------------------- 编排器：重试与 422


def settings_for(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "llm_base_url": BASE_URL,
        "llm_api_key": SECRET,
        "llm_model": "test-model",
        "llm_allowed_hosts": (HOST,),
        "llm_timeout_s": 5,
        "llm_max_tokens": 256,
    }
    values.update(overrides)
    return build_settings(tmp_path, **values)


def chat_body(content: str) -> dict[str, Any]:
    return {
        "model": "test-model",
        "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
    }


def orchestrator_with(tmp_path: Path, handler: Any) -> BoardOrchestrator:
    settings = settings_for(tmp_path)
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return BoardOrchestrator(settings, gateway=LlmGateway(settings, client=client))


def test_generate_retries_after_parse_failure_with_skeleton(tmp_path: Path) -> None:
    requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content.decode("utf-8")))
        if len(requests) == 1:
            return httpx.Response(200, json=chat_body("我不太清楚"))
        return httpx.Response(
            200,
            json=chat_body(
                json.dumps(
                    {"reply": "已删除判定灯。", "ops": [{"op": "remove", "match": {"kind": "okNg"}}]},
                    ensure_ascii=False,
                )
            ),
        )

    result = orchestrator_with(tmp_path, handler).generate("删掉所有判定灯", MANIFEST, current_board=base_board())

    assert result["attempts"] == 2
    assert [item["role"] for item in requests[1]["messages"]] == ["system", "user", "user"]
    assert INTENT_RETRY_SKELETON in requests[1]["messages"][2]["content"]
    assert result["validation"]["ok"] is True
    assert result["appliedCount"] == 2
    assert sorted(cards_of(result["board"])) == ["img_crown", "kpi_total"]


def test_generate_retries_after_compile_failure(tmp_path: Path) -> None:
    requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content.decode("utf-8")))
        if len(requests) == 1:
            broken = json.dumps({"reply": "好的。", "ops": "全部删除"}, ensure_ascii=False)
            return httpx.Response(200, json=chat_body(broken))
        cleared = json.dumps({"reply": "已清空。", "ops": [{"op": "clear"}]}, ensure_ascii=False)
        return httpx.Response(200, json=chat_body(cleared))

    result = orchestrator_with(tmp_path, handler).generate("清空看板", MANIFEST, current_board=base_board())

    assert result["attempts"] == 2
    assert "INTENT_OPS_INVALID" in requests[1]["messages"][-1]["content"]
    assert result["validation"]["ok"] is True
    assert cards_of(result["board"]) == {}


def test_generate_raises_422_and_never_returns_unvalidated_board(tmp_path: Path) -> None:
    broken = base_board()
    broken["components"][0]["children"] = ["kpi_total", "kpi_ghost"]
    broken["components"].append(
        {
            "id": "kpi_ghost",
            "component": "KpiValue",
            "label": "幽灵",
            "value": binding("/live/globals/NotExist"),
            "unit": "件",
            "tone": "neutral",
            "layout": {"x": 9, "y": 0, "w": 3, "h": 2},
        }
    )
    content = json.dumps(
        {"reply": "加一张图。", "ops": [{"op": "add", "widget": {"kind": "image", "node": "二值化 1"}}]},
        ensure_ascii=False,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=chat_body(content))

    with pytest.raises(A2uiError) as excinfo:
        orchestrator_with(tmp_path, handler).generate("加一张二值化图", MANIFEST, current_board=broken)

    assert excinfo.value.code == "BOARD_GENERATION_FAILED"
    assert excinfo.value.details["attempts"] == 2
    assert excinfo.value.details["lastFailure"]["stage"] == "validate"
    assert SECRET not in json.dumps(excinfo.value.details, ensure_ascii=False)
