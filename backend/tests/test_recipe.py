"""`.improject` 解析、引用诊断与方案清单（Manifest）测试。"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from conftest import EXAMPLE_NAME, EXAMPLES_DIR, STATION_DIRS
from uiagent.operators.base import port_lookup
from uiagent.recipe.manifest import build_manifest
from uiagent.recipe.parser import RecipeParseError, parse_improject


def minimal_recipe() -> dict[str, Any]:
    return {
        "schemaVersion": 6,
        "project": {
            "id": "p1",
            "flows": [
                {
                    "id": "f1",
                    "name": "流程1",
                    "nodes": [
                        {"id": "n1", "operator": {"id": "indusmind.to-gray"}, "parameters": {}},
                        {"id": "n2", "operator": {"id": "indusmind.binarization"}, "parameters": {}},
                    ],
                    "executionConnections": [{"sourceNodeId": "n1", "targetNodeId": "n2"}],
                    "inputSubscriptions": [
                        {"sourceNodeId": "n1", "sourcePortId": "image", "targetNodeId": "n2", "targetPortId": "image"}
                    ],
                }
            ],
            "dataQueues": [],
            "globalVariables": [],
            "communicationDevices": [],
            "communicationReceiveEvents": [],
            "communicationSendEvents": [],
            "communicationTriggers": [],
        },
    }


def codes(parsed: Any) -> set[str]:
    return {item.code for item in parsed.diagnostics}


def test_parse_real_example(example_path: Path) -> None:
    parsed = parse_improject(example_path.read_bytes(), source_name=EXAMPLE_NAME, port_lookup=port_lookup)
    assert parsed.file.schemaVersion == 6
    assert parsed.source_name == EXAMPLE_NAME
    assert parsed.size_bytes == example_path.stat().st_size
    assert [flow.name for flow in parsed.project.flows] == ["焊接面", "皇冠面", "外圆面", "三工位_结果汇总输出"]
    assert [len(flow.nodes) for flow in parsed.project.flows] == [10, 10, 10, 21]
    assert parsed.diagnostics == []
    assert parsed.errors == []
    assert parsed.warnings == []
    assert len(parsed.project.dataQueues) == 3
    assert {item.name for item in parsed.project.globalVariables} == {"ProductTotal", "ProductOK"}
    assert len(parsed.project.communicationDevices) == 1
    assert len(parsed.project.communicationReceiveEvents) == 4
    assert len(parsed.project.communicationTriggers) == 4
    assert len(parsed.project.communicationSendEvents) == 4


def test_parse_minimal_recipe() -> None:
    parsed = parse_improject(minimal_recipe(), source_name="min", port_lookup=port_lookup)
    assert parsed.diagnostics == []
    assert parsed.project.flows[0].nodes[0].operator.id == "indusmind.to-gray"
    assert parsed.size_bytes > 0


def test_parse_accepts_bytes_with_bom(example_path: Path) -> None:
    payload = b"\xef\xbb\xbf" + json.dumps(minimal_recipe()).encode("utf-8")
    parsed = parse_improject(payload, source_name="bom")
    assert parsed.file.schemaVersion == 6
    assert example_path.exists()


def test_parse_rejects_non_json() -> None:
    with pytest.raises(RecipeParseError) as excinfo:
        parse_improject("这不是 JSON", source_name="bad")
    assert "JSON 解析失败" in excinfo.value.message


def test_parse_rejects_missing_project() -> None:
    with pytest.raises(RecipeParseError) as excinfo:
        parse_improject({"schemaVersion": 6}, source_name="bad")
    assert "project" in excinfo.value.message


def test_parse_rejects_non_object_root() -> None:
    with pytest.raises(RecipeParseError) as excinfo:
        parse_improject("[1, 2, 3]", source_name="bad")
    assert "JSON 对象" in excinfo.value.message


def test_parse_rejects_schema_violation() -> None:
    recipe = minimal_recipe()
    recipe["project"]["flows"][0]["nodes"][0]["operator"] = {"id": 123}
    with pytest.raises(RecipeParseError) as excinfo:
        parse_improject(recipe, source_name="bad")
    assert excinfo.value.diagnostics
    assert excinfo.value.diagnostics[0].code == "SCHEMA_INVALID"


def test_parse_flags_schema_version() -> None:
    recipe = minimal_recipe()
    recipe["schemaVersion"] = 5
    parsed = parse_improject(recipe)
    assert "SCHEMA_VERSION_UNEXPECTED" in codes(parsed)
    assert parsed.errors == []

    del recipe["schemaVersion"]
    parsed_missing = parse_improject(recipe)
    assert "SCHEMA_VERSION_MISSING" in codes(parsed_missing)
    assert len(parsed_missing.errors) == 1


def test_parse_flags_empty_flows() -> None:
    recipe = minimal_recipe()
    recipe["project"]["flows"] = []
    parsed = parse_improject(recipe)
    assert "NO_FLOWS" in codes(parsed)


def test_parse_flags_duplicate_node_id() -> None:
    recipe = minimal_recipe()
    recipe["project"]["flows"][0]["nodes"][1]["id"] = "n1"
    parsed = parse_improject(recipe)
    assert "DUPLICATE_NODE_ID" in codes(parsed)


def test_parse_flags_missing_connection_node() -> None:
    recipe = minimal_recipe()
    recipe["project"]["flows"][0]["executionConnections"].append({"sourceNodeId": "n1", "targetNodeId": "ghost"})
    parsed = parse_improject(recipe)
    assert "CONNECTION_NODE_MISSING" in codes(parsed)
    assert parsed.errors == []


def test_parse_flags_unknown_ports_with_registry() -> None:
    recipe = minimal_recipe()
    recipe["project"]["flows"][0]["inputSubscriptions"][0]["sourcePortId"] = "nope"
    parsed = parse_improject(recipe, port_lookup=port_lookup)
    assert "SUBSCRIPTION_PORT_UNKNOWN" in codes(parsed)


def test_parse_flags_missing_queue_reference() -> None:
    recipe = minimal_recipe()
    recipe["project"]["flows"][0]["nodes"].append(
        {
            "id": "n3",
            "operator": {"id": "indusmind.send-data"},
            "parameters": {"data_queue": {"type": "string", "value": "不存在的队列"}},
        }
    )
    parsed = parse_improject(recipe, port_lookup=port_lookup)
    assert "QUEUE_REF_MISSING" in codes(parsed)


def test_parse_flags_trigger_references() -> None:
    recipe = minimal_recipe()
    recipe["project"]["communicationTriggers"] = [
        {"id": "t1", "eventId": "ghost-event", "targetId": "ghost-flow", "command": "run-flow"}
    ]
    parsed = parse_improject(recipe)
    assert "TRIGGER_EVENT_MISSING" in codes(parsed)
    assert "TRIGGER_TARGET_MISSING" in codes(parsed)


def test_parse_flags_event_device() -> None:
    recipe = minimal_recipe()
    recipe["project"]["communicationReceiveEvents"] = [
        {"id": "e1", "deviceId": "ghost-device", "rules": [{"field": "in1", "op": "equal", "value": "x"}]}
    ]
    parsed = parse_improject(recipe)
    assert "EVENT_DEVICE_MISSING" in codes(parsed)


def test_manifest_structure(example_path: Path) -> None:
    parsed = parse_improject(example_path.read_bytes(), source_name=EXAMPLE_NAME, port_lookup=port_lookup)
    manifest = build_manifest(parsed)
    assert manifest["schemaVersion"] == 6
    assert manifest["sourceName"] == EXAMPLE_NAME
    assert len(manifest["flows"]) == 4
    assert manifest["flows"][0]["nodeCount"] == 10
    assert len(manifest["flows"][0]["order"]) == 10
    assert manifest["flows"][0]["cyclic"] == []
    assert all(node["supported"] for flow in manifest["flows"] for node in flow["nodes"])
    assert [queue["id"] for queue in manifest["queues"]] == ["dq-weld", "dq-crown", "dq-outer"]
    assert {item["name"] for item in manifest["globals"]} == {"ProductTotal", "ProductOK"}
    assert len(manifest["devices"]) == 1
    assert len(manifest["receiveEvents"]) == 4
    assert len(manifest["triggers"]) == 4
    assert manifest["diagnostics"] == []


def test_manifest_exposes_ports_and_params(example_path: Path) -> None:
    parsed = parse_improject(example_path.read_bytes(), source_name=EXAMPLE_NAME, port_lookup=port_lookup)
    manifest = build_manifest(parsed)
    flow = manifest["flows"][0]
    load = next(node for node in flow["nodes"] if node["opId"] == "indusmind.image-load")
    assert [port["id"] for port in load["outputPorts"]] == ["image"]
    assert [port["id"] for port in load["intermediatePorts"]] == ["source_info"]
    keys = {entry["key"] for entry in load["params"]}
    assert {"source_mode", "source_path", "source_loop"} <= keys
    source_path = next(entry for entry in load["params"] if entry["key"] == "source_path")
    assert source_path["recipeValue"].endswith(STATION_DIRS[0])
    assert source_path["overridden"] is False


def test_manifest_marks_overrides(example_path: Path) -> None:
    parsed = parse_improject(example_path.read_bytes(), source_name=EXAMPLE_NAME, port_lookup=port_lookup)
    flow_id = parsed.project.flows[0].id
    node_id = parsed.project.flows[0].nodes[0].id
    manifest = build_manifest(
        parsed,
        param_overrides={node_id: {"source_loop": False}},
        source_overrides={node_id: "/data/images/custom"},
    )
    node = next(item for item in manifest["flows"][0]["nodes"] if item["id"] == node_id)
    entry = next(item for item in node["params"] if item["key"] == "source_loop")
    assert entry["overridden"] is True
    assert entry["value"] is False
    assert node["sourceOverride"] == "/data/images/custom"
    assert flow_id


def test_manifest_edges_include_port_fallback(example_path: Path) -> None:
    parsed = parse_improject(example_path.read_bytes(), source_name=EXAMPLE_NAME, port_lookup=port_lookup)
    manifest = build_manifest(parsed)
    flow = manifest["flows"][0]
    edges = [edge for node in flow["nodes"] for edge in node["edges"]]
    assert edges, "清单必须包含数据边"
    assert any(edge["fallback"] for edge in edges), "连通域 image -> 形状筛选 regions 应记录端口回退"
    assert any(edge["declaredSourcePortId"] != edge["sourcePortId"] for edge in edges)


def test_manifest_diagnostics_include_coercion(example_path: Path) -> None:
    parsed = parse_improject(example_path.read_bytes(), source_name=EXAMPLE_NAME, port_lookup=port_lookup)
    manifest = build_manifest(parsed)
    diagnostics = [item for flow in manifest["flows"] for item in flow["diagnostics"]]
    codes_seen = {item["code"] for item in diagnostics}
    assert "PORT_TYPE_COERCION" in codes_seen or "PORT_TYPE_FALLBACK" in codes_seen


def test_parse_all_examples_have_no_errors() -> None:
    files = sorted(EXAMPLES_DIR.glob("*.improject"))
    assert files, "examples 目录必须包含示例配方"
    for path in files:
        parsed = parse_improject(path.read_bytes(), source_name=path.name, port_lookup=port_lookup)
        assert parsed.errors == [], f"{path.name} 不应有 error 级诊断"
        assert copy.deepcopy(parsed.raw)["project"]["flows"]
