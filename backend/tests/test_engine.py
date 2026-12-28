"""执行引擎单元测试：DAG 解析、帧缓存、值序列化、参数合并与流程执行器。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest

from conftest import FakeQueues, build_settings, make_services
from uiagent.engine import values as V
from uiagent.engine.dag import build_graph, resolve_edges
from uiagent.engine.frames import FrameStore
from uiagent.engine.runner import FlowRunner, RunContext
from uiagent.operators.base import get_operator, port_lookup
from uiagent.operators.params import (
    ParamValidationError,
    build_effective_params,
    coerce_by_recipe_type,
    coerce_param_value,
    validate_overrides,
)
from uiagent.recipe.models import ExecutionConnection, Flow, InputSubscription, Node, OperatorRef
from uiagent.recipe.parser import parse_improject

# --------------------------------------------------------------------------- 夹具与配方


@pytest.fixture
def settings(tmp_path: Path) -> Any:
    return build_settings(tmp_path)


def node(node_id: str, op_id: str, params: dict[str, Any] | None = None, *, enabled: bool = True) -> dict[str, Any]:
    return {
        "id": node_id,
        "enabled": enabled,
        "operator": {"id": op_id},
        "parameters": {key: {"type": kind, "value": value} for key, (kind, value) in (params or {}).items()},
    }


def recipe_of(
    nodes: list[dict[str, Any]], connections: list[dict[str, str]], subscriptions: list[dict[str, str]]
) -> Any:
    payload = {
        "schemaVersion": 6,
        "project": {
            "id": "p-engine",
            "flows": [
                {
                    "id": "f-engine",
                    "name": "引擎测试流程",
                    "nodes": nodes,
                    "executionConnections": connections,
                    "inputSubscriptions": subscriptions,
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
    parsed = parse_improject(payload, source_name="engine", port_lookup=port_lookup)
    return parsed.project.flows[0]


def vision_flow(*, condition: str = "integer1,0,1000000") -> Any:
    nodes = [
        node(
            "load",
            "indusmind.image-load",
            {
                "source_mode": ("string", "synthetic"),
                "synthetic_sample": ("string", "ng"),
                "synthetic_kind": ("string", "weld"),
            },
        ),
        node("gray", "indusmind.to-gray"),
        node(
            "bin", "indusmind.binarization", {"method": ("string", "manual"), "threshold": ("unsignedInteger", "100")}
        ),
        node("cc", "indusmind.connected-components"),
        node("sel", "indusmind.select-shape", {"min": ("floatingPoint", 0), "max": ("floatingPoint", 1e9)}),
        node("disp", "indusmind.region-display"),
        node("cond", "indusmind.condition-check", {"conditions": ("string", condition)}),
    ]
    connections = [
        {"sourceNodeId": "load", "targetNodeId": "gray"},
        {"sourceNodeId": "gray", "targetNodeId": "bin"},
        {"sourceNodeId": "bin", "targetNodeId": "cc"},
        {"sourceNodeId": "cc", "targetNodeId": "sel"},
        {"sourceNodeId": "cc", "targetNodeId": "disp"},
        {"sourceNodeId": "sel", "targetNodeId": "disp"},
        {"sourceNodeId": "cc", "targetNodeId": "cond"},
    ]
    subscriptions = [
        {"sourceNodeId": "load", "sourcePortId": "image", "targetNodeId": "gray", "targetPortId": "image"},
        {"sourceNodeId": "gray", "sourcePortId": "image", "targetNodeId": "bin", "targetPortId": "image"},
        {"sourceNodeId": "bin", "sourcePortId": "image", "targetNodeId": "cc", "targetPortId": "image"},
        {"sourceNodeId": "cc", "sourcePortId": "regions", "targetNodeId": "sel", "targetPortId": "regions"},
        {"sourceNodeId": "cc", "sourcePortId": "image", "targetNodeId": "disp", "targetPortId": "image"},
        {"sourceNodeId": "sel", "sourcePortId": "selected_regions", "targetNodeId": "disp", "targetPortId": "regions"},
        {"sourceNodeId": "cc", "sourcePortId": "region_count", "targetNodeId": "cond", "targetPortId": "integer1"},
    ]
    return recipe_of(nodes, connections, subscriptions)


def make_runner(
    settings: Any, *, overrides: dict[str, dict[str, Any]] | None = None, queues: Any | None = None
) -> tuple[FlowRunner, RunContext, list[dict[str, Any]]]:
    events: list[dict[str, Any]] = []
    ctx = RunContext(
        scheme_id="scheme-1",
        run_id="run-1",
        services=make_services(settings, queues=queues or FakeQueues()),
        frames=FrameStore(settings.frame_max_count, settings.frame_max_bytes),
        settings=settings,
        param_overrides=overrides or {},
        emit=events.append,
    )
    return FlowRunner(ctx), ctx, events


# --------------------------------------------------------------------------- DAG


def test_build_graph_orders_nodes() -> None:
    flow = vision_flow()
    graph = build_graph(flow)
    assert graph.order == ["load", "gray", "bin", "cc", "cond", "sel", "disp"]
    assert len(graph.order) == 7
    assert graph.cyclic == []
    assert graph.dependencies["disp"] == {"cc", "sel"}
    assert graph.dependencies["load"] == set()
    assert set(graph.nodes) == {item.id for item in flow.nodes}
    assert graph.order.index("load") < graph.order.index("gray") < graph.order.index("bin")
    assert graph.order.index("cc") < graph.order.index("sel") < graph.order.index("disp")
    assert [d.code for d in graph.diagnostics if d.severity == "error"] == []


def test_graph_edge_helpers() -> None:
    graph = build_graph(vision_flow())
    edge = graph.edge_for("gray", "image")
    assert edge is not None
    assert edge.source_node == "load"
    assert edge.source_port == "image"
    assert edge.fallback is False
    assert graph.edge_for("gray", "nope") is None
    assert len(graph.inputs_for("disp")) == 2
    assert {item.target_port for item in graph.inputs_for("disp")} == {"image", "regions"}
    assert edge.to_dict()["declaredSourcePortId"] == "image"


def test_resolve_edges_port_type_fallback() -> None:
    flow = recipe_of(
        [node("cc", "indusmind.connected-components"), node("sel", "indusmind.select-shape")],
        [],
        [{"sourceNodeId": "cc", "sourcePortId": "image", "targetNodeId": "sel", "targetPortId": "regions"}],
    )
    edges, diagnostics = resolve_edges(flow)
    assert len(edges) == 1
    assert edges[0].declared_source_port == "image"
    assert edges[0].source_port == "regions"
    assert edges[0].fallback is True
    assert [d.code for d in diagnostics] == ["PORT_TYPE_FALLBACK"]
    assert diagnostics[0].severity == "info"


def test_resolve_edges_type_coercion_without_sibling() -> None:
    flow = recipe_of(
        [node("gray", "indusmind.to-gray"), node("cond", "indusmind.condition-check")],
        [],
        [{"sourceNodeId": "gray", "sourcePortId": "image", "targetNodeId": "cond", "targetPortId": "integer1"}],
    )
    edges, diagnostics = resolve_edges(flow)
    assert edges[0].source_port == "image"
    assert edges[0].fallback is False
    assert [d.code for d in diagnostics] == ["PORT_TYPE_COERCION"]
    assert diagnostics[0].severity == "warning"


def test_resolve_edges_missing_and_unknown_ports() -> None:
    flow = recipe_of(
        [node("gray", "indusmind.to-gray"), node("bin", "indusmind.binarization")],
        [],
        [
            {"sourceNodeId": "ghost", "sourcePortId": "image", "targetNodeId": "bin", "targetPortId": "image"},
            {"sourceNodeId": "gray", "sourcePortId": "nope", "targetNodeId": "bin", "targetPortId": "image"},
            {"sourceNodeId": "gray", "sourcePortId": "image", "targetNodeId": "bin", "targetPortId": "nope"},
        ],
    )
    edges, diagnostics = resolve_edges(flow)
    assert len(edges) == 2
    codes = [d.code for d in diagnostics]
    assert codes == ["EDGE_NODE_MISSING", "EDGE_SOURCE_PORT_UNKNOWN", "EDGE_TARGET_PORT_UNKNOWN"]


def test_resolve_edges_keeps_recipe_ports_for_unregistered_operator() -> None:
    flow = recipe_of(
        [node("a", "indusmind.not-registered"), node("b", "indusmind.to-gray")],
        [],
        [{"sourceNodeId": "a", "sourcePortId": "whatever", "targetNodeId": "b", "targetPortId": "image"}],
    )
    edges, diagnostics = resolve_edges(flow)
    assert edges[0].source_port == "whatever"
    assert edges[0].note == "算子未注册，按配方原样连线"
    assert diagnostics == []


def test_build_graph_detects_cycle() -> None:
    flow = Flow(
        id="f-cycle",
        name="环",
        nodes=[
            Node(id="a", operator=OperatorRef(id="indusmind.to-gray")),
            Node(id="b", operator=OperatorRef(id="indusmind.binarization")),
        ],
        executionConnections=[
            ExecutionConnection(sourceNodeId="a", targetNodeId="b"),
            ExecutionConnection(sourceNodeId="b", targetNodeId="a"),
        ],
        inputSubscriptions=[
            InputSubscription(sourceNodeId="a", sourcePortId="image", targetNodeId="b", targetPortId="image")
        ],
    )
    graph = build_graph(flow)
    assert graph.order == []
    assert graph.cyclic == ["a", "b"]
    assert any(d.code == "DAG_CYCLE" and d.severity == "error" for d in graph.diagnostics)


# --------------------------------------------------------------------------- 帧缓存


def test_frame_store_put_get_and_png() -> None:
    store = FrameStore(max_count=4, max_bytes=1024 * 1024)
    image = np.zeros((12, 20, 3), np.uint8)
    image[2:6, 3:9] = 255
    image_id = store.put(image, now=1.5)
    assert image_id.startswith("frm_")
    frame = store.get(image_id)
    assert frame is not None
    assert (frame.width, frame.height, frame.channels) == (20, 12, 3)
    assert frame.nbytes == image.nbytes
    assert frame.created_at == 1.5
    meta = store.meta(image_id)
    assert meta is not None
    assert meta["imageId"] == image_id
    assert meta["bytes"] == image.nbytes
    png = store.encode_png(image_id)
    assert png is not None and png.startswith(b"\x89PNG")
    assert store.meta("frm_missing") is None
    assert store.encode_png("frm_missing") is None
    assert store.stats()["count"] == 1


def test_frame_store_gray_channels_and_eviction() -> None:
    store = FrameStore(max_count=2, max_bytes=1024 * 1024)
    first = store.put(np.zeros((4, 4), np.uint8), now=0.0)
    store.put(np.zeros((4, 4), np.uint8), now=0.0)
    third = store.put(np.zeros((4, 4), np.uint8), now=0.0)
    assert store.get(first) is None
    assert store.get(third) is not None
    stats = store.stats()
    assert stats["count"] == 2
    assert stats["evicted"] == 1
    assert store.get(third).channels == 1  # type: ignore[union-attr]
    store.clear()
    assert store.stats() == {"count": 0, "bytes": 0, "maxCount": 2, "maxBytes": 1024 * 1024, "evicted": 1}


def test_frame_store_evicts_by_bytes() -> None:
    store = FrameStore(max_count=100, max_bytes=1000)
    store.put(np.zeros((20, 20, 3), np.uint8), now=0.0)  # 1200 字节 > 上限
    assert store.stats()["count"] == 0
    assert store.stats()["evicted"] == 1


def test_frame_store_rejects_invalid_input() -> None:
    store = FrameStore(max_count=2, max_bytes=1024)
    with pytest.raises(ValueError):
        store.put(np.zeros((0, 0), np.uint8), now=0.0)
    with pytest.raises(ValueError):
        store.put("not-an-image", now=0.0)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- 值序列化


def test_value_type_of() -> None:
    assert V.value_type_of(np.zeros((2, 2), np.uint8)) == "image"
    assert V.value_type_of(True) == "boolean"
    assert V.value_type_of(3) == "integer"
    assert V.value_type_of(np.int64(3)) == "integer"
    assert V.value_type_of(3.5) == "number"
    assert V.value_type_of(np.float32(3.5)) == "number"
    assert V.value_type_of("x") == "string"
    assert V.value_type_of([{"bbox": [0, 0, 1, 1], "area": 1}]) == "regions"
    assert V.value_type_of({"a": 1}) == "json"
    assert V.value_type_of([1, 2, 3]) == "json"
    assert V.is_regions([]) is False
    assert V.is_regions([{"bbox": [0, 0, 1, 1]}]) is False


def test_to_json_image_reference_with_overlays() -> None:
    store = FrameStore(4, 1024 * 1024)
    image = np.zeros((10, 20, 3), np.uint8)
    overlays = [{"kind": "rect", "x": 1}, {"kind": "point", "x": 2}, {"kind": "label", "x": 3}]
    ref = V.to_json(image, frames=store, now=1.0, max_regions=2, overlays=overlays)
    assert ref["kind"] == "image"
    assert ref["width"] == 20
    assert ref["height"] == 10
    assert ref["channels"] == 3
    assert ref["imageUrl"] == f"/api/v1/frames/{ref['imageId']}"
    assert len(ref["overlays"]) == 2
    assert store.get(ref["imageId"]) is not None

    gray = V.to_json(np.zeros((5, 6), np.uint8), frames=store, now=1.0, max_regions=5)
    assert gray["channels"] == 1
    assert "overlays" not in gray


def test_to_json_regions_truncation_and_scalars() -> None:
    store = FrameStore(4, 1024)
    regions = [{"id": i, "area": i + 1, "bbox": [0, 0, 1, 1], "centroid": [0.5, 0.5]} for i in range(5)]
    payload = V.to_json(regions, frames=store, now=0.0, max_regions=2)
    assert payload["kind"] == "regions"
    assert payload["count"] == 5
    assert payload["truncated"] is True
    assert len(payload["items"]) == 2

    assert V.to_json(True, frames=store, now=0.0, max_regions=2) is True
    assert V.to_json(np.int32(7), frames=store, now=0.0, max_regions=2) == 7
    assert V.to_json(np.float32(1.5), frames=store, now=0.0, max_regions=2) == pytest.approx(1.5)
    assert V.to_json(None, frames=store, now=0.0, max_regions=2) is None
    assert V.to_json("x", frames=store, now=0.0, max_regions=2) == "x"
    nested = V.to_json({"a": [np.int64(1), {"b": np.float64(2.0)}]}, frames=store, now=0.0, max_regions=2)
    assert nested == {"a": [1, {"b": 2.0}]}


def test_summarize() -> None:
    assert V.summarize(np.zeros((4, 8, 3), np.uint8)) == "image 8x4x3"
    assert V.summarize(np.zeros((4, 8), np.uint8)) == "image 8x4x1"
    assert V.summarize([{"bbox": [0, 0, 1, 1], "area": 1}]) == "regions[1]"
    assert V.summarize(12) == "12"
    long_text = "x" * 200
    assert V.summarize(long_text).endswith("...")
    assert len(V.summarize(long_text)) == 120


# --------------------------------------------------------------------------- 参数合并


def test_coerce_by_recipe_type() -> None:
    assert coerce_by_recipe_type("unsignedInteger", "11") == 11
    assert coerce_by_recipe_type("integer", 3.9) == 3
    assert coerce_by_recipe_type("floatingPoint", "2.5") == 2.5
    assert coerce_by_recipe_type("boolean", "true") is True
    assert coerce_by_recipe_type("boolean", "否") is False
    assert coerce_by_recipe_type("string", 12) == "12"
    assert coerce_by_recipe_type("unknownType", {"a": 1}) == {"a": 1}
    assert coerce_by_recipe_type("integer", "abc") == "abc"
    assert coerce_by_recipe_type(None, None) is None


def test_coerce_param_value_validation() -> None:
    definition = get_operator("indusmind.binarization")
    assert definition is not None
    assert coerce_param_value(definition.param("method"), "otsu") == "otsu"  # type: ignore[arg-type]
    assert coerce_param_value(definition.param("threshold"), "128") == 128  # type: ignore[arg-type]
    assert coerce_param_value(definition.param("invert"), "是") is True  # type: ignore[arg-type]

    with pytest.raises(ParamValidationError) as enum_error:
        coerce_param_value(definition.param("method"), "bogus")  # type: ignore[arg-type]
    assert enum_error.value.errors[0]["code"] == "ENUM_INVALID"

    with pytest.raises(ParamValidationError) as min_error:
        coerce_param_value(definition.param("block_size"), 1)  # type: ignore[arg-type]
    assert min_error.value.errors[0]["code"] == "MIN_VIOLATION"

    with pytest.raises(ParamValidationError) as bool_error:
        coerce_param_value(definition.param("threshold"), True)  # type: ignore[arg-type]
    assert bool_error.value.errors[0]["code"] == "TYPE_INVALID"

    with pytest.raises(ParamValidationError) as parse_error:
        coerce_param_value(definition.param("invert"), "maybe")  # type: ignore[arg-type]
    assert parse_error.value.errors[0]["code"] == "TYPE_INVALID"


def test_build_effective_params_layers() -> None:
    definition = get_operator("indusmind.binarization")
    assert definition is not None
    effective = build_effective_params(
        definition,
        {"method": {"type": "string", "value": "manual"}, "threshold": {"type": "unsignedInteger", "value": "200"}},
        {"invert": True},
    )
    assert effective["method"] == "manual"
    assert effective["threshold"] == 200
    assert effective["invert"] is True
    assert effective["block_size"] == 11  # 未声明则取默认值

    overridden = build_effective_params(
        definition, {"method": {"type": "string", "value": "manual"}}, {"method": "otsu"}
    )
    assert overridden["method"] == "otsu"

    fallback = build_effective_params(definition, {"method": {"type": "string", "value": "bogus"}})
    assert fallback["method"] == "otsu"  # 非法配方值回退默认值

    passthrough = build_effective_params(definition, {"extra_key": {"type": "string", "value": "v"}})
    assert passthrough["extra_key"] == "v"


def test_validate_overrides() -> None:
    definition = get_operator("indusmind.image-load")
    assert definition is not None
    values = validate_overrides(definition, {"source_loop": False, "source_mode": "synthetic"})
    assert values == {"source_loop": False, "source_mode": "synthetic"}

    with pytest.raises(ParamValidationError) as unknown:
        validate_overrides(definition, {"nope": 1})
    assert unknown.value.errors[0]["code"] == "PARAM_UNKNOWN"

    with pytest.raises(ParamValidationError) as invalid:
        validate_overrides(definition, {"source_mode": "bogus"})
    assert invalid.value.errors[0]["code"] == "ENUM_INVALID"


# --------------------------------------------------------------------------- 执行器


async def test_runner_executes_vision_flow(settings: Any) -> None:
    runner, ctx, events = make_runner(settings)
    record = await runner.run(vision_flow(), trigger={"kind": "manual"})

    assert record["flowId"] == "f-engine"
    assert record["schemeId"] == "scheme-1"
    assert record["runId"] == "run-1"
    assert record["trigger"] == {"kind": "manual"}
    assert record["status"] == "ok"
    assert record["summary"] == {
        "total": 7,
        "ok": 7,
        "ng": 0,
        "error": 0,
        "skipped": 0,
        "empty": 0,
        "unsupported": 0,
    }
    assert record["durationMs"] >= 0
    assert record["finishedAt"] >= record["startedAt"]
    assert set(ctx.node_results) == {item["nodeId"] for item in record["nodes"]}

    by_id = {item["nodeId"]: item for item in record["nodes"]}
    assert by_id["load"]["status"] == "ok"
    assert by_id["load"]["intermediates"]["source_info"]["origin"] == "synthetic"
    assert by_id["gray"]["outputs"]["image"]["kind"] == "image"
    assert by_id["gray"]["valueTypes"]["outputs"]["image"] == "image"
    assert by_id["bin"]["params"]["threshold"] == 100
    assert by_id["bin"]["intermediates"]["threshold_8bit"] == 100.0
    assert by_id["cc"]["outputs"]["regions"]["kind"] == "regions"
    assert by_id["cc"]["valueTypes"]["outputs"]["regions"] == "regions"
    assert by_id["sel"]["intermediates"]["selected_count"] == by_id["sel"]["outputs"]["selected_regions"]["count"]
    assert by_id["sel"]["intermediates"]["rejected_count"] == (
        by_id["cc"]["outputs"]["regions"]["count"] - by_id["sel"]["intermediates"]["selected_count"]
    )
    assert by_id["disp"]["outputs"]["image"]["overlays"]
    assert by_id["disp"]["inputs"]["image"]["kind"] == "image"
    assert by_id["cond"]["outputs"]["ok_ng"] is True
    assert by_id["cond"]["okNg"] is True
    assert by_id["cond"]["edges"][0]["sourceNodeId"] == "cc"

    image_ids = [item["outputs"]["image"]["imageId"] for item in record["nodes"] if "image" in item["outputs"]]
    assert image_ids
    for image_id in image_ids:
        assert ctx.frames.get(image_id) is not None

    types = [event["type"] for event in events]
    assert types[0] == "run.started"
    assert types[-1] == "run.finished"
    assert types.count("node.finished") == 7
    assert events[-1]["status"] == "ok"
    assert events[-1]["summary"]["ok"] == 7


async def test_runner_reports_ng_status(settings: Any) -> None:
    runner, _ctx, _events = make_runner(settings)
    record = await runner.run(vision_flow(condition="integer1,-1,-1"), trigger={"kind": "manual"})
    assert record["status"] == "ng"
    assert record["summary"]["ng"] == 1
    by_id = {item["nodeId"]: item for item in record["nodes"]}
    assert by_id["cond"]["status"] == "ng"
    assert by_id["cond"]["outputs"]["ok_ng"] is False
    assert by_id["cond"]["intermediates"]["result_text"] == "NG"


async def test_runner_applies_online_param_overrides(settings: Any) -> None:
    runner, _ctx, _events = make_runner(settings, overrides={"bin": {"threshold": 200, "method": "manual"}})
    record = await runner.run(vision_flow(), trigger={"kind": "manual"})
    by_id = {item["nodeId"]: item for item in record["nodes"]}
    assert by_id["bin"]["params"]["threshold"] == 200
    assert by_id["bin"]["intermediates"]["threshold_8bit"] == 200.0


async def test_runner_marks_unsupported_operator_and_skips_downstream(settings: Any) -> None:
    flow = recipe_of(
        [node("ghost", "indusmind.not-registered"), node("gray", "indusmind.to-gray")],
        [{"sourceNodeId": "ghost", "targetNodeId": "gray"}],
        [{"sourceNodeId": "ghost", "sourcePortId": "image", "targetNodeId": "gray", "targetPortId": "image"}],
    )
    runner, _ctx, _events = make_runner(settings)
    record = await runner.run(flow, trigger={"kind": "manual"})
    by_id = {item["nodeId"]: item for item in record["nodes"]}
    assert by_id["ghost"]["status"] == "unsupported"
    assert by_id["ghost"]["error"]["code"] == "UNSUPPORTED_OPERATOR"
    assert by_id["ghost"]["error"]["details"]["opId"] == "indusmind.not-registered"
    assert by_id["gray"]["status"] == "skipped"
    assert by_id["gray"]["reason"] == "upstream"
    assert any("算子未支持" in item for item in by_id["gray"]["warnings"])
    assert record["status"] == "partial"
    assert record["summary"] == {
        "total": 2,
        "ok": 0,
        "ng": 0,
        "error": 0,
        "skipped": 1,
        "empty": 0,
        "unsupported": 1,
    }


async def test_runner_skips_disabled_node(settings: Any) -> None:
    flow = recipe_of(
        [node("gray", "indusmind.to-gray", enabled=False)],
        [],
        [],
    )
    runner, _ctx, _events = make_runner(settings)
    record = await runner.run(flow, trigger={"kind": "manual"})
    assert record["nodes"][0]["status"] == "skipped"
    assert record["nodes"][0]["reason"] == "disabled"
    assert record["nodes"][0]["warnings"] == ["节点在配方中被禁用"]
    assert record["status"] == "partial"


async def test_runner_marks_empty_output(settings: Any) -> None:
    flow = recipe_of(
        [
            node(
                "recv",
                "indusmind.receive-data",
                {"source": ("string", "data-queue"), "data_queue": ("string", "dq"), "outputs": ("string", "out0#0")},
            )
        ],
        [],
        [],
    )
    runner, _ctx, _events = make_runner(settings, queues=FakeQueues())
    record = await runner.run(flow, trigger={"kind": "manual"})
    assert record["nodes"][0]["status"] == "empty"
    assert record["nodes"][0]["outputs"] == {}
    assert record["nodes"][0]["warnings"]
    assert record["status"] == "partial"


async def test_runner_reports_cyclic_nodes(settings: Any) -> None:
    flow = Flow(
        id="f-cycle",
        name="环",
        nodes=[
            Node(id="a", operator=OperatorRef(id="indusmind.to-gray")),
            Node(id="b", operator=OperatorRef(id="indusmind.binarization")),
        ],
        executionConnections=[
            ExecutionConnection(sourceNodeId="a", targetNodeId="b"),
            ExecutionConnection(sourceNodeId="b", targetNodeId="a"),
        ],
    )
    runner, _ctx, events = make_runner(settings)
    record = await runner.run(flow, trigger={"kind": "manual"})
    assert record["status"] == "error"
    assert record["summary"]["error"] == 2
    assert {item["error"]["code"] for item in record["nodes"]} == {"DAG_CYCLE"}
    assert any(d["code"] == "DAG_CYCLE" for d in record["diagnostics"])
    assert [event["type"] for event in events].count("node.finished") == 2


async def test_runner_operator_error_is_reported_with_code(settings: Any) -> None:
    flow = recipe_of(
        [
            node(
                "load",
                "indusmind.image-load",
                {"source_mode": ("string", "image_folder"), "source_path": ("string", "/nope")},
            )
        ],
        [],
        [],
    )
    runner, _ctx, _events = make_runner(settings)
    record = await runner.run(flow, trigger={"kind": "manual"})
    assert record["status"] == "error"
    assert record["nodes"][0]["error"]["code"] == "SOURCE_PATH_INVALID"
    assert record["nodes"][0]["error"]["details"]["recipePath"] == "/nope"
    assert record["nodes"][0]["outputs"] == {}
