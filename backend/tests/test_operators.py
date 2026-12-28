"""14 个算子的单元测试：注册表契约、视觉链路、逻辑/数据算子、通信算子与安全表达式。

全部使用真实 OpenCV/NumPy 与 conftest 提供的假服务，不使用任何伪造的视觉结果。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest

from conftest import FakeCursors, FakeGlobals, FakeQueues, FakeSources, FakeTcp, build_settings, make_ctx, make_services
from uiagent.operators import get_operator, list_operators, port_lookup, register_operator
from uiagent.operators.base import OperatorError, ParamSpec, PortSpec, ValueType
from uiagent.operators.comm import parse_pairs
from uiagent.operators.logic import render_scalar, unescape_template
from uiagent.operators.safe_expr import ExpressionError, evaluate, rewrite_if_calls, substitute_ports

EXPECTED_OPERATOR_IDS = {
    "indusmind.binarization",
    "indusmind.condition-check",
    "indusmind.connected-components",
    "indusmind.format-text",
    "indusmind.image-load",
    "indusmind.logic-operation",
    "indusmind.receive-data",
    "indusmind.region-display",
    "indusmind.select-shape",
    "indusmind.send-data",
    "indusmind.string-compare",
    "indusmind.to-gray",
    "indusmind.value-convert",
    "indusmind.variable-calculation",
}


# --------------------------------------------------------------------------- 夹具


@pytest.fixture
def settings(tmp_path: Path) -> Any:
    return build_settings(tmp_path)


@pytest.fixture
def services(settings: Any) -> Any:
    return make_services(settings)


@pytest.fixture
def ctx(services: Any) -> Any:
    return make_ctx(services)


def run_op(op_id: str, ctx: Any, inputs: dict[str, Any] | None = None, params: dict[str, Any] | None = None) -> Any:
    definition = get_operator(op_id)
    assert definition is not None, f"算子未注册：{op_id}"
    return definition.execute(ctx, inputs or {}, params or {})


def write_png(path: Path, value: int = 120) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    assert cv2.imwrite(str(path), np.full((24, 32, 3), value, np.uint8))
    return path


def gray_with_square(size: int = 100, square: int = 30) -> np.ndarray:
    image = np.zeros((size, size), np.uint8)
    image[10 : 10 + square, 10 : 10 + square] = 255
    return image


def mask_two_rects() -> np.ndarray:
    mask = np.zeros((120, 120), np.uint8)
    mask[10:20, 10:20] = 255  # 面积 100
    mask[50:70, 50:70] = 255  # 面积 400
    return mask


def regions_three() -> list[dict[str, Any]]:
    return [
        {"id": 1, "area": 10, "bbox": [0, 0, 2, 5], "centroid": [1.0, 2.5]},
        {"id": 2, "area": 100, "bbox": [0, 0, 10, 10], "centroid": [5.0, 5.0]},
        {"id": 3, "area": 1000, "bbox": [0, 0, 40, 25], "centroid": [20.0, 12.5]},
    ]


# --------------------------------------------------------------------------- 注册表


def test_registry_contains_all_operators() -> None:
    definitions = list_operators()
    assert {item.op_id for item in definitions} == EXPECTED_OPERATOR_IDS
    assert len(definitions) == 14


def test_registry_definitions_are_complete() -> None:
    for definition in list_operators():
        assert definition.contract_version >= 1
        assert definition.display_name
        assert definition.description
        assert definition.module.startswith("uiagent.operators")
        assert callable(definition.execute)
        payload = definition.to_dict()
        assert set(payload) == {
            "opId",
            "contractVersion",
            "displayName",
            "description",
            "paramsSchema",
            "inputPorts",
            "outputPorts",
            "intermediatePorts",
        }
        assert payload["opId"] == definition.op_id


def test_registry_ports_and_params_are_unique() -> None:
    for definition in list_operators():
        for group in (definition.input_ports, definition.output_ports, definition.intermediate_ports):
            ids = [port.id for port in group]
            assert len(ids) == len(set(ids)), f"{definition.op_id} 端口重复：{ids}"
        keys = [spec.key for spec in definition.params_schema]
        assert len(keys) == len(set(keys)), f"{definition.op_id} 参数重复：{keys}"
        for spec in definition.params_schema:
            assert spec.type in {"string", "integer", "float", "boolean", "enum"}
            if spec.type == "enum":
                assert spec.enum_values, f"{definition.op_id}.{spec.key} 枚举为空"
            if spec.type in {"integer", "float"} and spec.min is not None and spec.max is not None:
                assert spec.min <= spec.max


def test_port_lookup_known_and_unknown() -> None:
    inputs, outputs = port_lookup("indusmind.to-gray") or (set(), set())
    assert inputs == {"image"}
    assert outputs == {"image"}
    assert port_lookup("indusmind.does-not-exist") is None


def test_get_operator_and_lookup_helpers() -> None:
    definition = get_operator("indusmind.binarization")
    assert definition is not None
    assert definition.param("method") is not None
    assert definition.param("nope") is None
    assert definition.input_port("image") is not None
    assert definition.input_port("nope") is None
    assert definition.output_port("image") is not None
    assert definition.output_port("nope") is None
    assert get_operator("indusmind.nope") is None


def test_duplicate_registration_from_other_module_is_rejected() -> None:
    with pytest.raises(RuntimeError):

        @register_operator(
            op_id="indusmind.to-gray",
            contract_version=1,
            display_name="冲突算子",
            description="不应注册成功",
            input_ports=(PortSpec("image", "图像", ValueType.IMAGE),),
            output_ports=(PortSpec("image", "灰度图", ValueType.GRAY_IMAGE),),
        )
        def conflicting(ctx: Any, inputs: dict[str, Any], params: dict[str, Any]) -> Any:  # pragma: no cover - 不会执行
            raise AssertionError("不应被调用")

    assert get_operator("indusmind.to-gray").display_name == "转灰度"  # type: ignore[union-attr]


def test_param_spec_to_dict_shape() -> None:
    spec = ParamSpec("k", "标签", "enum", "a", enum_values=("a", "b"), description="说明", unit="px")
    assert spec.to_dict() == {
        "key": "k",
        "label": "标签",
        "type": "enum",
        "default": "a",
        "min": None,
        "max": None,
        "enumValues": ["a", "b"],
        "description": "说明",
        "unit": "px",
    }
    assert PortSpec("p", "端口", ValueType.REGIONS, "区域").to_dict()["valueType"] == "regions"


# --------------------------------------------------------------------------- image-load


def test_image_load_reads_folder_in_order(settings: Any, tmp_path: Path) -> None:
    directory = tmp_path / "imgs"
    write_png(directory / "a.png", 40)
    write_png(directory / "b.png", 200)
    services = make_services(
        settings, sources=FakeSources({"/recipe/dir": {"path": str(directory), "origin": "recipe-path", "note": ""}})
    )
    ctx = make_ctx(services, node_id="load-1")
    params = {"source_mode": "image_folder", "source_path": "/recipe/dir", "source_loop": True}

    first = run_op("indusmind.image-load", ctx, {}, params)
    info = first.intermediates["source_info"]
    assert info["fileName"] == "a.png"
    assert info["index"] == 0
    assert info["total"] == 2
    assert info["origin"] == "recipe-path"
    assert info["resolvedPath"] == str(directory)
    assert isinstance(first.outputs["image"], np.ndarray)
    assert first.outputs["image"].shape == (24, 32, 3)
    assert first.warnings == []

    second = run_op("indusmind.image-load", ctx, {}, params)
    assert second.intermediates["source_info"]["fileName"] == "b.png"

    third = run_op("indusmind.image-load", ctx, {}, params)
    assert third.intermediates["source_info"]["index"] == 0


def test_image_load_without_loop_raises_when_exhausted(settings: Any, tmp_path: Path) -> None:
    directory = tmp_path / "imgs2"
    write_png(directory / "only.png")
    services = make_services(
        settings, sources=FakeSources({"/r": {"path": str(directory), "origin": "recipe-path", "note": ""}})
    )
    ctx = make_ctx(services, node_id="load-2")
    params = {"source_mode": "image_folder", "source_path": "/r", "source_loop": False}
    assert run_op("indusmind.image-load", ctx, {}, params).intermediates["source_info"]["total"] == 1
    with pytest.raises(OperatorError) as excinfo:
        run_op("indusmind.image-load", ctx, {}, params)
    assert excinfo.value.code == "SOURCE_EXHAUSTED"
    assert excinfo.value.details["total"] == 1


def test_image_load_warns_on_fallback_origin(settings: Any, tmp_path: Path) -> None:
    directory = tmp_path / "imgs3"
    write_png(directory / "x.png")
    services = make_services(
        settings,
        sources=FakeSources({"/r": {"path": str(directory), "origin": "basename-fallback", "note": "已按目录名回退"}}),
    )
    result = run_op("indusmind.image-load", make_ctx(services, node_id="load-3"), {}, {"source_path": "/r"})
    assert result.warnings and "回退" in result.warnings[0]


def test_image_load_rejects_missing_directory(ctx: Any) -> None:
    with pytest.raises(OperatorError) as excinfo:
        run_op("indusmind.image-load", ctx, {}, {"source_path": "/definitely/not/here"})
    assert excinfo.value.code == "SOURCE_PATH_INVALID"
    assert excinfo.value.details["recipePath"] == "/definitely/not/here"


def test_image_load_rejects_unresolved_path(settings: Any) -> None:
    services = make_services(
        settings, sources=FakeSources({"/r": {"path": None, "origin": "unresolved", "note": "未映射"}})
    )
    with pytest.raises(OperatorError) as excinfo:
        run_op("indusmind.image-load", make_ctx(services), {}, {"source_path": "/r"})
    assert excinfo.value.code == "SOURCE_PATH_INVALID"
    assert "未映射" in excinfo.value.message


def test_image_load_rejects_empty_directory(settings: Any, tmp_path: Path) -> None:
    directory = tmp_path / "empty"
    directory.mkdir()
    services = make_services(
        settings, sources=FakeSources({"/r": {"path": str(directory), "origin": "recipe-path", "note": ""}})
    )
    with pytest.raises(OperatorError) as excinfo:
        run_op("indusmind.image-load", make_ctx(services), {}, {"source_path": "/r"})
    assert excinfo.value.code == "SOURCE_EMPTY"


def test_image_load_synthetic_is_labelled(ctx: Any) -> None:
    result = run_op(
        "indusmind.image-load",
        ctx,
        {},
        {"source_mode": "synthetic", "synthetic_sample": "ng", "synthetic_kind": "outer"},
    )
    info = result.intermediates["source_info"]
    assert info["origin"] == "synthetic"
    assert info["sample"] == "ng"
    assert info["kind"] == "outer"
    assert "合成" in info["note"]
    assert isinstance(result.outputs["image"], np.ndarray)
    assert result.outputs["image"].dtype == np.uint8


# --------------------------------------------------------------------------- to-gray / binarization


def test_to_gray_converts_color_and_copies_gray(ctx: Any) -> None:
    color = np.zeros((10, 12, 3), np.uint8)
    color[:, :, 0] = 255
    result = run_op("indusmind.to-gray", ctx, {"image": color}, {})
    assert result.outputs["image"].ndim == 2
    assert result.outputs["image"].shape == (10, 12)
    assert result.intermediates["channels"] == 1

    gray = gray_with_square()
    copied = run_op("indusmind.to-gray", ctx, {"image": gray}, {})
    assert copied.outputs["image"] is not gray
    assert np.array_equal(copied.outputs["image"], gray)


def test_to_gray_input_errors(ctx: Any) -> None:
    with pytest.raises(OperatorError) as missing:
        run_op("indusmind.to-gray", ctx, {}, {})
    assert missing.value.code == "INPUT_MISSING"
    with pytest.raises(OperatorError) as invalid:
        run_op("indusmind.to-gray", ctx, {"image": "not-an-image"}, {})
    assert invalid.value.code == "INPUT_TYPE_INVALID"


def test_binarization_otsu(ctx: Any) -> None:
    result = run_op("indusmind.binarization", ctx, {"image": gray_with_square()}, {"method": "otsu"})
    binary = result.outputs["image"]
    assert set(np.unique(binary).tolist()) <= {0, 255}
    assert binary[15, 15] == 255
    assert binary[80, 80] == 0
    assert 0.0 <= result.intermediates["threshold_8bit"] <= 255.0
    assert isinstance(result.intermediates["mask"], np.ndarray)
    assert np.array_equal(result.intermediates["mask"], binary)


def test_binarization_manual_threshold_and_fixed_point(ctx: Any) -> None:
    manual = run_op(
        "indusmind.binarization", ctx, {"image": gray_with_square()}, {"method": "manual", "threshold": 100}
    )
    assert manual.intermediates["threshold_8bit"] == 100.0
    fixed = run_op(
        "indusmind.binarization", ctx, {"image": gray_with_square()}, {"method": "manual", "threshold": 32767}
    )
    assert fixed.intermediates["threshold_8bit"] == 255.0


def test_binarization_invert_flips_foreground(ctx: Any) -> None:
    normal = run_op("indusmind.binarization", ctx, {"image": gray_with_square()}, {"method": "otsu"})
    inverted = run_op("indusmind.binarization", ctx, {"image": gray_with_square()}, {"method": "otsu", "invert": True})
    assert normal.outputs["image"][15, 15] == 255
    assert inverted.outputs["image"][15, 15] == 0
    assert inverted.outputs["image"][80, 80] == 255


def test_binarization_adaptive_and_invalid_params(ctx: Any) -> None:
    adaptive = run_op(
        "indusmind.binarization",
        ctx,
        {"image": gray_with_square()},
        {"method": "adaptive", "block_size": 11, "offset": 2.0},
    )
    assert adaptive.intermediates["threshold_8bit"] == -1.0
    assert set(np.unique(adaptive.outputs["image"]).tolist()) <= {0, 255}

    with pytest.raises(OperatorError) as even:
        run_op("indusmind.binarization", ctx, {"image": gray_with_square()}, {"method": "adaptive", "block_size": 10})
    assert even.value.code == "PARAM_INVALID"
    assert even.value.details["param"] == "block_size"

    with pytest.raises(OperatorError) as unknown:
        run_op("indusmind.binarization", ctx, {"image": gray_with_square()}, {"method": "bogus"})
    assert unknown.value.code == "PARAM_INVALID"


# ------------------------------------------------------------ connected-components / select-shape / region-display


def test_connected_components_lists_regions(ctx: Any) -> None:
    result = run_op("indusmind.connected-components", ctx, {"image": mask_two_rects()}, {"connectivity": "8"})
    assert result.outputs["region_count"] == 2
    regions = result.outputs["regions"]
    assert sorted(item["area"] for item in regions) == [100, 400]
    for region in regions:
        assert set(region) >= {"id", "area", "bbox", "centroid"}
        assert len(region["bbox"]) == 4
        assert "rect" in region
        assert region["polygon"]
    assert result.outputs["image"].shape == (120, 120, 3)
    stats = result.intermediates["stats"]
    assert stats["totalComponents"] == 2
    assert stats["kept"] == 2
    assert stats["dropped"] == 0
    assert stats["connectivity"] == 8


def test_connected_components_filters(ctx: Any) -> None:
    largest = run_op("indusmind.connected-components", ctx, {"image": mask_two_rects()}, {"keep": "largest"})
    assert largest.outputs["region_count"] == 1
    assert largest.outputs["regions"][0]["area"] == 400

    by_area = run_op("indusmind.connected-components", ctx, {"image": mask_two_rects()}, {"min_area": 200})
    assert by_area.outputs["region_count"] == 1
    assert by_area.intermediates["stats"]["dropped"] == 1

    four = run_op("indusmind.connected-components", ctx, {"image": mask_two_rects()}, {"connectivity": "4"})
    assert four.intermediates["stats"]["connectivity"] == 4
    assert four.outputs["region_count"] == 2


def test_connected_components_requires_image(ctx: Any) -> None:
    with pytest.raises(OperatorError) as excinfo:
        run_op("indusmind.connected-components", ctx, {}, {})
    assert excinfo.value.code == "INPUT_MISSING"


def test_select_shape_filters_by_feature(ctx: Any) -> None:
    result = run_op(
        "indusmind.select-shape",
        ctx,
        {"regions": regions_three()},
        {"feature": "area", "min": 50, "max": 500},
    )
    assert [item["id"] for item in result.outputs["selected_regions"]] == [2]
    assert result.intermediates["selected_count"] == 1
    assert result.intermediates["rejected_count"] == 2

    by_width = run_op(
        "indusmind.select-shape", ctx, {"regions": regions_three()}, {"feature": "width", "min": 10, "max": 10}
    )
    assert [item["id"] for item in by_width.outputs["selected_regions"]] == [2]

    by_bbox = run_op(
        "indusmind.select-shape", ctx, {"regions": regions_three()}, {"feature": "bbox_area", "min": 999, "max": 1001}
    )
    assert [item["id"] for item in by_bbox.outputs["selected_regions"]] == [3]

    by_height = run_op(
        "indusmind.select-shape", ctx, {"regions": regions_three()}, {"feature": "height", "min": 0, "max": 5}
    )
    assert [item["id"] for item in by_height.outputs["selected_regions"]] == [1]


def test_select_shape_errors(ctx: Any) -> None:
    with pytest.raises(OperatorError) as unknown:
        run_op("indusmind.select-shape", ctx, {"regions": regions_three()}, {"feature": "nope"})
    assert unknown.value.code == "PARAM_INVALID"

    with pytest.raises(OperatorError) as invalid:
        run_op("indusmind.select-shape", ctx, {"regions": "not-a-list"}, {})
    assert invalid.value.code == "INPUT_TYPE_INVALID"

    with pytest.raises(OperatorError) as missing:
        run_op("indusmind.select-shape", ctx, {}, {})
    assert missing.value.code == "INPUT_MISSING"


def test_region_display_draws_and_passes_regions(ctx: Any) -> None:
    regions = run_op("indusmind.connected-components", ctx, {"image": mask_two_rects()}, {}).outputs["regions"]
    base = np.full((120, 120, 3), 30, np.uint8)
    result = run_op(
        "indusmind.region-display",
        ctx,
        {"image": base, "regions": regions},
        {
            "draw_contour": True,
            "draw_bounding_rect": True,
            "draw_rotated_rect": True,
            "draw_centroid": True,
            "draw_convex_hull": True,
            "draw_min_circle": True,
            "feature": "id",
            "text_anchor": "bbox",
            "text_color": "0,0,255",
        },
    )
    assert result.outputs["image"].shape == (120, 120, 3)
    assert result.outputs["image"].dtype == np.uint8
    assert not np.array_equal(result.outputs["image"], base)
    assert result.outputs["region_count"] == 2
    assert result.outputs["regions"] == regions
    kinds = {item["kind"] for item in result.intermediates["overlays"]}
    assert {"rect", "point", "label", "polygon"} <= kinds


def test_region_display_without_labels(ctx: Any) -> None:
    result = run_op(
        "indusmind.region-display",
        ctx,
        {"image": np.zeros((40, 40, 3), np.uint8), "regions": regions_three()},
        {"text_anchor": "none", "feature": "none", "draw_centroid": False},
    )
    assert result.outputs["region_count"] == 3
    assert {item["kind"] for item in result.intermediates["overlays"]} == {"rect", "point", "label"}


def test_region_display_errors(ctx: Any) -> None:
    with pytest.raises(OperatorError) as missing:
        run_op("indusmind.region-display", ctx, {"regions": []}, {})
    assert missing.value.code == "INPUT_MISSING"
    with pytest.raises(OperatorError) as invalid:
        run_op("indusmind.region-display", ctx, {"image": np.zeros((8, 8), np.uint8), "regions": "nope"}, {})
    assert invalid.value.code == "INPUT_TYPE_INVALID"


# --------------------------------------------------------------------------- condition-check


def test_condition_check_all_mode(ctx: Any) -> None:
    result = run_op(
        "indusmind.condition-check",
        ctx,
        {"integer1": 46713},
        {"conditions": "integer1,45000,50000\ninteger1,0,100000", "mode": "all"},
    )
    assert result.outputs["ok_ng"] is True
    assert result.ok_ng is True
    assert len(result.intermediates["detail"]) == 2
    assert result.intermediates["detail"][0] == {
        "port": "integer1",
        "value": 46713.0,
        "min": 45000.0,
        "max": 50000.0,
        "pass": True,
    }
    assert result.intermediates["result_text"] == "OK"


def test_condition_check_ng_and_any_mode(ctx: Any) -> None:
    ng = run_op(
        "indusmind.condition-check",
        ctx,
        {"integer1": 100},
        {"conditions": "integer1,45000,50000", "mode": "all", "result_text": "判定:{条件项结果}"},
    )
    assert ng.outputs["ok_ng"] is False
    assert ng.intermediates["result_text"] == "判定:NG"

    any_mode = run_op(
        "indusmind.condition-check",
        ctx,
        {"integer1": 100},
        {"conditions": "integer1,45000,50000\ninteger1,0,200", "mode": "any"},
    )
    assert any_mode.outputs["ok_ng"] is True


def test_condition_check_errors(ctx: Any) -> None:
    with pytest.raises(OperatorError) as bad_line:
        run_op("indusmind.condition-check", ctx, {"integer1": 1}, {"conditions": "integer1,1"})
    assert bad_line.value.code == "PARAM_INVALID"

    with pytest.raises(OperatorError) as bad_bounds:
        run_op("indusmind.condition-check", ctx, {"integer1": 1}, {"conditions": "integer1,a,b"})
    assert bad_bounds.value.code == "PARAM_INVALID"

    with pytest.raises(OperatorError) as empty:
        run_op("indusmind.condition-check", ctx, {"integer1": 1}, {"conditions": "  \n "})
    assert empty.value.code == "PARAM_INVALID"

    with pytest.raises(OperatorError) as missing_port:
        run_op("indusmind.condition-check", ctx, {}, {"conditions": "integer1,0,1"})
    assert missing_port.value.code == "INPUT_MISSING"

    with pytest.raises(OperatorError) as not_numeric:
        run_op("indusmind.condition-check", ctx, {"integer1": "abc"}, {"conditions": "integer1,0,1"})
    assert not_numeric.value.code == "INPUT_TYPE_INVALID"


# --------------------------------------------------------------------------- format-text / render helpers


def test_format_text_renders_ports(ctx: Any) -> None:
    result = run_op(
        "indusmind.format-text",
        ctx,
        {"text1": "weld", "integer1": 12, "float1": 3.5},
        {"items": "<text1>:<integer1>:<float1>"},
    )
    assert result.outputs["text"] == "weld:12:3.5"
    assert result.intermediates["used_ports"] == [
        {"port": "text1", "present": True},
        {"port": "integer1", "present": True},
        {"port": "float1", "present": True},
    ]
    assert result.warnings == []


def test_format_text_format_spec_and_escapes(ctx: Any) -> None:
    result = run_op(
        "indusmind.format-text",
        ctx,
        {"integer1": 12, "float1": 3.14159},
        {"items": "<integer1(%05d)>|<float1(%.2f)>\\r\\n"},
    )
    assert result.outputs["text"] == "00012|3.14\r\n"


def test_format_text_missing_port_warns(ctx: Any) -> None:
    result = run_op("indusmind.format-text", ctx, {"text1": "a"}, {"items": "<text1>-<integer1>"})
    assert result.outputs["text"] == "a-"
    assert result.warnings and "integer1" in result.warnings[0]
    assert result.intermediates["used_ports"][1] == {"port": "integer1", "present": False}


def test_format_text_requires_template(ctx: Any) -> None:
    with pytest.raises(OperatorError) as excinfo:
        run_op("indusmind.format-text", ctx, {}, {"items": ""})
    assert excinfo.value.code == "PARAM_INVALID"


def test_render_scalar_and_unescape() -> None:
    assert render_scalar(None) == ""
    assert render_scalar(True) == "true"
    assert render_scalar(False) == "false"
    assert render_scalar(12) == "12"
    assert render_scalar(3.0) == "3"
    assert render_scalar(3.25) == "3.25"
    assert render_scalar("x") == "x"
    assert render_scalar({"a": 1}) == '{"a": 1}'
    assert unescape_template("a\\r\\nb\\tc\\\\d") == "a\r\nb\tc\\d"


# --------------------------------------------------------------------------- string-compare / logic-operation


def test_string_compare_modes(ctx: Any) -> None:
    cases = [
        ("all-equal", "ABC", "abc", True),
        ("equal", "abc", "abc", True),
        ("not-equal", "abc", "abd", True),
        ("contains", "weld_surface,trigger", "surface", True),
        ("starts-with", "weld_surface", "weld", True),
        ("ends-with", "weld_surface", "surface", True),
    ]
    for mode, actual, expected, want in cases:
        result = run_op("indusmind.string-compare", ctx, {"input1": actual}, {"mode": mode, "expected": expected})
        assert result.outputs["result"] is want, mode
        assert result.intermediates["actual"] == actual

    case_sensitive = run_op(
        "indusmind.string-compare",
        ctx,
        {"input1": "ABC"},
        {"mode": "equal", "expected": "abc", "ignore_case": False},
    )
    assert case_sensitive.outputs["result"] is False


def test_string_compare_requires_input(ctx: Any) -> None:
    with pytest.raises(OperatorError) as excinfo:
        run_op("indusmind.string-compare", ctx, {}, {"expected": "x"})
    assert excinfo.value.code == "INPUT_MISSING"


def test_logic_operation_variants(ctx: Any) -> None:
    both = {"operand1": True, "operand2": True, "operand3": True}
    assert run_op("indusmind.logic-operation", ctx, both, {"operation": "and"}).outputs["result"] is True
    assert run_op("indusmind.logic-operation", ctx, both, {"operation": "or"}).outputs["result"] is True
    assert run_op("indusmind.logic-operation", ctx, both, {"operation": "xor"}).outputs["result"] is True
    assert run_op("indusmind.logic-operation", ctx, both, {"operation": "nand"}).outputs["result"] is False
    assert run_op("indusmind.logic-operation", ctx, both, {"operation": "nor"}).outputs["result"] is False

    mixed = {"operand1": True, "operand2": False, "operand3": False}
    result = run_op("indusmind.logic-operation", ctx, mixed, {"operation": "and"})
    assert result.outputs["result"] is False
    assert result.intermediates["operands"] == [True, False, False]
    assert run_op("indusmind.logic-operation", ctx, mixed, {"operation": "xor"}).outputs["result"] is True

    not_result = run_op("indusmind.logic-operation", ctx, {"operand1": False}, {"operation": "not"})
    assert not_result.outputs["result"] is True
    assert not_result.warnings == []


def test_logic_operation_missing_operand_warns(ctx: Any) -> None:
    result = run_op("indusmind.logic-operation", ctx, {"operand1": True}, {"operation": "and"})
    assert result.outputs["result"] is False
    assert len(result.warnings) == 2
    assert result.intermediates["operands"] == [True, False, False]


# --------------------------------------------------------------------------- value-convert


def test_value_convert_targets(ctx: Any) -> None:
    as_int = run_op("indusmind.value-convert", ctx, {"in_text": "42"}, {"target_type": "int"})
    assert as_int.outputs == {"out_int": 42, "out_float": 42.0, "out_string": "42"}
    assert as_int.intermediates["source_value"] == {"port": "in_text", "value": "42"}

    as_float = run_op("indusmind.value-convert", ctx, {"in_text": "3.14159"}, {"target_type": "float", "decimals": 2})
    assert as_float.outputs["out_int"] == 3
    assert as_float.outputs["out_float"] == 3.14159
    assert as_float.outputs["out_string"] == "3.14"

    as_bool = run_op("indusmind.value-convert", ctx, {"in_int": 0}, {"target_type": "bool"})
    assert as_bool.outputs == {"out_int": 0, "out_float": 0.0, "out_string": "false"}

    as_hex = run_op("indusmind.value-convert", ctx, {"in_int": 255}, {"target_type": "string", "hex_prefix": True})
    assert as_hex.outputs["out_string"] == "0xff"
    assert as_hex.outputs["out_float"] == 255.0

    from_bool = run_op("indusmind.value-convert", ctx, {"in_bool": True}, {"target_type": "int"})
    assert from_bool.outputs["out_int"] == 1
    assert from_bool.outputs["out_float"] == 1.0


def test_value_convert_warns_on_non_numeric(ctx: Any) -> None:
    result = run_op("indusmind.value-convert", ctx, {"in_text": "abc"}, {"target_type": "int"})
    assert result.outputs["out_int"] == 0
    assert result.warnings and "安全默认值" in result.warnings[0]


def test_value_convert_requires_input(ctx: Any) -> None:
    with pytest.raises(OperatorError) as excinfo:
        run_op("indusmind.value-convert", ctx, {}, {})
    assert excinfo.value.code == "INPUT_MISSING"


# --------------------------------------------------------------------------- variable-calculation / safe_expr


def test_variable_calculation_uses_ports_and_globals(settings: Any) -> None:
    globals_ = FakeGlobals({"ProductTotal": 10})
    ctx = make_ctx(make_services(settings, globals_=globals_))
    result = run_op(
        "indusmind.variable-calculation",
        ctx,
        {"integer1": 4},
        {"expression": "<integer1> + ProductTotal", "name": "ProductTotal", "output_type": "int"},
    )
    assert result.outputs["out_int"] == 14
    assert result.outputs["out_float"] == 14.0
    assert result.intermediates["expression_value"] == 14.0
    assert globals_.values["ProductTotal"] == 14


def test_variable_calculation_float_output_and_initialize(settings: Any) -> None:
    globals_ = FakeGlobals({"Rate": 99.0})
    ctx = make_ctx(make_services(settings, globals_=globals_))
    result = run_op(
        "indusmind.variable-calculation",
        ctx,
        {"integer1": 1, "integer2": 4},
        {
            "expression": "if(<integer2> > 0, <integer1> / <integer2> * 100, 0)",
            "name": "Rate",
            "output_type": "float",
            "initialize": True,
            "initial_value": "0",
        },
    )
    assert result.outputs["out_float"] == 25.0
    assert globals_.values["Rate"] == 25.0


def test_variable_calculation_rejects_bad_expressions(ctx: Any) -> None:
    cases = {
        "": "PARAM_INVALID",
        "1/0": "EXPRESSION_DIV_BY_ZERO",
        "2**100": "EXPRESSION_POW_TOO_LARGE",
        "unknown_var + 1": "EXPRESSION_UNKNOWN_VAR",
        "open('x')": "EXPRESSION_FORBIDDEN_CALL",
        "().__class__": "EXPRESSION_FORBIDDEN_NODE",
        "[i for i in range(3)]": "EXPRESSION_FORBIDDEN_NODE",
        "lambda x: x": "EXPRESSION_FORBIDDEN_NODE",
        "str(1)": "EXPRESSION_TYPE_INVALID",
        "1 +": "EXPRESSION_SYNTAX_ERROR",
    }
    for expression, code in cases.items():
        with pytest.raises(OperatorError) as excinfo:
            run_op("indusmind.variable-calculation", ctx, {"integer1": 1}, {"expression": expression})
        assert excinfo.value.code == code, expression


def test_safe_expr_basics() -> None:
    assert evaluate("1 + 2 * 3", {}) == 7
    assert evaluate("<integer1> + 1", {"integer1": 4}) == 5
    assert evaluate("min(3, 1, 2)", {}) == 1
    assert evaluate("max(3, 1, 2)", {}) == 3
    assert evaluate("abs(-2)", {}) == 2
    assert evaluate("round(2.567, 1)", {}) == 2.6
    assert evaluate("clamp(5, 0, 3)", {}) == 3
    assert evaluate("if(1 > 0, 10, 20)", {}) == 10
    assert evaluate("1 < 2 < 3", {}) is True
    assert evaluate("not False", {}) is True
    assert evaluate("3 if 1 else 4", {}) == 3
    assert evaluate("len('abcd')", {}) == 4
    assert substitute_ports("<a> + <b>") == ("v_a + v_b", ["a", "b"])


def test_safe_expr_supports_recipe_if_function() -> None:
    """示例配方的 ProductRate 表达式使用 ``if(...)``，必须可解析。"""
    assert evaluate("if(<integer1> > 0, <integer2> * 100 / <integer1>, 0)", {"integer1": 4, "integer2": 1}) == 25.0
    assert evaluate("if(<integer1> > 0, 1, 2)", {"integer1": 0}) == 2
    assert evaluate("if( 1 > 0 , 'yes' , 'no' )", {}) == "yes"
    assert evaluate("str('if(1)')", {}) == "if(1)"
    assert rewrite_if_calls("if(1 > 0, 2, 3)") == "_if_fn(1 > 0, 2, 3)"
    assert rewrite_if_calls("'if(1)'") == "'if(1)'"


def test_safe_expr_rejections() -> None:
    with pytest.raises(ExpressionError) as too_long:
        evaluate("1" + "+1" * 1200, {})
    assert too_long.value.code == "EXPRESSION_TOO_LONG"

    with pytest.raises(ExpressionError) as dunder:
        evaluate("__import__('os')", {})
    assert dunder.value.code in {"EXPRESSION_FORBIDDEN_NAME", "EXPRESSION_FORBIDDEN_CALL"}

    with pytest.raises(ExpressionError) as keyword:
        evaluate("min(a=1, b=2)", {})
    assert keyword.value.code == "EXPRESSION_FORBIDDEN_CALL"

    with pytest.raises(ExpressionError) as subscript:
        evaluate("[1, 2][0]", {})
    assert subscript.value.code == "EXPRESSION_FORBIDDEN_NODE"

    with pytest.raises(ExpressionError) as attribute:
        evaluate("'a'.upper()", {})
    assert attribute.value.code == "EXPRESSION_FORBIDDEN_NODE"

    with pytest.raises(ExpressionError) as empty:
        evaluate("   ", {})
    assert empty.value.code == "EXPRESSION_EMPTY"

    with pytest.raises(ExpressionError) as call_failed:
        evaluate("int('abc')", {})
    assert call_failed.value.code == "EXPRESSION_CALL_FAILED"

    with pytest.raises(ExpressionError) as op_failed:
        evaluate("1 + 'a'", {})
    assert op_failed.value.code == "EXPRESSION_OP_FAILED"


# --------------------------------------------------------------------------- send-data


def test_parse_pairs() -> None:
    assert parse_pairs("a#b;c#d") == [("a", "b"), ("c", "d")]
    assert parse_pairs(" a # b ; ") == [("a", "b")]
    assert parse_pairs("") == []
    with pytest.raises(OperatorError) as excinfo:
        parse_pairs("no-separator")
    assert excinfo.value.code == "PARAM_INVALID"


def test_send_data_to_queue(settings: Any) -> None:
    queues = FakeQueues()
    ctx = make_ctx(make_services(settings, queues=queues))
    result = run_op(
        "indusmind.send-data",
        ctx,
        {"SendData1": "OK"},
        {"output_type": "data-queue", "data_queue": "dq-weld", "mapping": "结果#SendData1"},
    )
    assert queues.pushed == [("dq-weld", {"结果": "OK"})]
    sent = result.intermediates["sent"]
    assert sent["outputType"] == "data-queue"
    assert sent["queue"] == "dq-weld"
    assert sent["row"] == {"结果": "OK"}
    assert sent["depth"] == 1
    assert result.intermediates["result_text"] == "发送数据:{'结果': 'OK'}"


def test_send_data_queue_errors(settings: Any) -> None:
    ctx = make_ctx(make_services(settings))
    with pytest.raises(OperatorError) as no_queue:
        run_op("indusmind.send-data", ctx, {"SendData1": "x"}, {"output_type": "data-queue"})
    assert no_queue.value.code == "PARAM_INVALID"

    with pytest.raises(OperatorError) as bad_source:
        run_op(
            "indusmind.send-data",
            ctx,
            {"SendData1": "x"},
            {"output_type": "data-queue", "data_queue": "dq", "mapping": "k#ghost"},
        )
    assert bad_source.value.code == "INPUT_MISSING"

    with pytest.raises(OperatorError) as no_inputs:
        run_op("indusmind.send-data", ctx, {}, {"output_type": "data-queue", "data_queue": "dq"})
    assert no_inputs.value.code == "INPUT_MISSING"


def test_send_data_to_device(settings: Any) -> None:
    tcp = FakeTcp()
    ctx = make_ctx(make_services(settings, tcp=tcp))
    result = run_op(
        "indusmind.send-data",
        ctx,
        {"SendData1": "weld_surface,OK"},
        {
            "output_type": "communication-device",
            "communication_device": "dev-1",
            "end_enable": True,
            "end_info": "\r\n",
        },
    )
    assert result.intermediates["sent"]["recipients"] == 1
    assert result.intermediates["sent"]["text"] == "weld_surface,OK\r\n"
    assert tcp.sent == [b"weld_surface,OK\r\n"]

    multi = run_op(
        "indusmind.send-data",
        ctx,
        {"SendData1": "OK", "SendData2": "12"},
        {"output_type": "communication-device", "communication_device": "dev-1", "split_info": "|"},
    )
    assert multi.intermediates["sent"]["text"] == "out0:OK|out1:12"
    assert tcp.sent[-1] == b"out0:OK|out1:12"

    with pytest.raises(OperatorError) as no_device:
        run_op("indusmind.send-data", ctx, {"SendData1": "x"}, {"output_type": "communication-device"})
    assert no_device.value.code == "PARAM_INVALID"


def test_send_data_hex_and_warnings(settings: Any) -> None:
    tcp = FakeTcp()
    ctx = make_ctx(make_services(settings, tcp=tcp))
    hex_ok = run_op(
        "indusmind.send-data",
        ctx,
        {"SendData1": "0102"},
        {"output_type": "communication-device", "communication_device": "d", "hex_send": True},
    )
    assert tcp.sent[-1] == b"\x01\x02"
    assert hex_ok.warnings == []

    hex_bad = run_op(
        "indusmind.send-data",
        ctx,
        {"SendData1": "zz"},
        {"output_type": "communication-device", "communication_device": "d", "hex_send": True},
    )
    assert tcp.sent[-1] == b"zz"
    assert any("十六进制" in item for item in hex_bad.warnings)

    warned = run_op(
        "indusmind.send-data",
        ctx,
        {"SendData1": "x"},
        {
            "output_type": "communication-device",
            "communication_device": "d",
            "send_event_id": "7",
            "split_enable": True,
            "hex_to_hex_send": True,
        },
    )
    assert len(warned.warnings) == 3


def test_send_data_to_global_variable(settings: Any) -> None:
    globals_ = FakeGlobals()
    ctx = make_ctx(make_services(settings, globals_=globals_))
    as_int = run_op(
        "indusmind.send-data",
        ctx,
        {"SendData1": "12"},
        {"output_type": "global-variable", "global_variable": "ProductTotal"},
    )
    assert globals_.values["ProductTotal"] == 12
    assert as_int.intermediates["sent"]["value"] == 12

    run_op(
        "indusmind.send-data",
        ctx,
        {"SendData1": "12.5"},
        {"output_type": "global-variable", "global_variable": "Rate"},
    )
    assert globals_.values["Rate"] == 12.5

    run_op(
        "indusmind.send-data",
        ctx,
        {"SendData1": "text"},
        {"output_type": "global-variable", "global_variable": "Label"},
    )
    assert globals_.values["Label"] == "text"

    with pytest.raises(OperatorError) as no_name:
        run_op("indusmind.send-data", ctx, {"SendData1": "1"}, {"output_type": "global-variable"})
    assert no_name.value.code == "PARAM_INVALID"


def test_send_data_mapping_from_recipe_params(settings: Any) -> None:
    queues = FakeQueues()
    ctx = make_ctx(make_services(settings, queues=queues), recipe_params={"station": "weld"})
    run_op(
        "indusmind.send-data",
        ctx,
        {"SendData1": "OK"},
        {"output_type": "data-queue", "data_queue": "dq-weld", "mapping": "结果#SendData1;工位#station"},
    )
    assert queues.pushed[-1] == ("dq-weld", {"结果": "OK", "工位": "weld"})


# --------------------------------------------------------------------------- receive-data


def test_receive_data_from_queue(settings: Any) -> None:
    queues = FakeQueues()
    queues.push("dq-weld", {"结果": "OK", "工位": "weld"})
    ctx = make_ctx(make_services(settings, queues=queues))
    result = run_op(
        "indusmind.receive-data",
        ctx,
        {},
        {"source": "data-queue", "data_queue": "dq-weld", "outputs": "out0#0;out1#1"},
    )
    assert result.outputs == {"out0": "OK", "out1": "weld"}
    assert result.intermediates["received"]["rows"] == 1
    assert result.intermediates["received"]["fields"] == ["OK", "weld"]
    assert result.warnings == []


def test_receive_data_queue_edge_cases(settings: Any) -> None:
    queues = FakeQueues()
    ctx = make_ctx(make_services(settings, queues=queues))
    empty = run_op(
        "indusmind.receive-data",
        ctx,
        {},
        {"source": "data-queue", "data_queue": "dq-weld", "outputs": "out0#0"},
    )
    assert empty.outputs == {}
    assert empty.warnings and "没有数据" in empty.warnings[0]

    queues.push("dq-weld", {"a": "1"})
    out_of_range = run_op(
        "indusmind.receive-data",
        ctx,
        {},
        {"source": "data-queue", "data_queue": "dq-weld", "outputs": "out0#0;out1#5"},
    )
    assert out_of_range.outputs == {"out0": "1"}
    assert any("超出范围" in item for item in out_of_range.warnings)

    with pytest.raises(OperatorError) as bad_index:
        queues.push("dq", {"a": "1"})
        run_op("indusmind.receive-data", ctx, {}, {"source": "data-queue", "data_queue": "dq", "outputs": "out0#x"})
    assert bad_index.value.code == "PARAM_INVALID"

    with pytest.raises(OperatorError) as no_outputs:
        run_op("indusmind.receive-data", ctx, {}, {"source": "data-queue", "data_queue": "dq", "outputs": ""})
    assert no_outputs.value.code == "PARAM_INVALID"

    with pytest.raises(OperatorError) as no_queue:
        run_op("indusmind.receive-data", ctx, {}, {"source": "data-queue", "outputs": "out0#0"})
    assert no_queue.value.code == "PARAM_INVALID"


def test_receive_data_from_globals(settings: Any) -> None:
    globals_ = FakeGlobals({"ProductTotal": 12})
    ctx = make_ctx(make_services(settings, globals_=globals_))
    result = run_op(
        "indusmind.receive-data",
        ctx,
        {},
        {"source": "global-variable", "outputs": "out0#ProductTotal;out1#Missing"},
    )
    assert result.outputs == {"out0": 12}
    assert result.intermediates["received"]["variables"]["Missing"] is None
    assert any("Missing" in item for item in result.warnings)


def test_receive_data_from_device(settings: Any) -> None:
    ctx = make_ctx(make_services(settings, tcp=FakeTcp(last="weld_surface,trigger")))
    result = run_op(
        "indusmind.receive-data",
        ctx,
        {},
        {"source": "communication-device", "outputs": "out0#0;out1#1", "split_info": ","},
    )
    assert result.outputs == {"out0": "weld_surface", "out1": "trigger"}

    silent = make_ctx(make_services(settings, tcp=FakeTcp(last=None)))
    none_result = run_op(
        "indusmind.receive-data",
        silent,
        {},
        {"source": "communication-device", "outputs": "out0#0"},
    )
    assert none_result.outputs == {}
    assert any("尚未收到" in item for item in none_result.warnings)

    out_of_range = run_op(
        "indusmind.receive-data",
        ctx,
        {},
        {"source": "communication-device", "outputs": "out0#9"},
    )
    assert out_of_range.outputs == {}
    assert any("超出范围" in item for item in out_of_range.warnings)


def test_cursors_service_is_used_for_synthetic_seed(ctx: Any) -> None:
    services = make_services(build_settings(Path("/tmp")), cursors=FakeCursors())
    local_ctx = make_ctx(services, node_id="seeded")
    first = run_op("indusmind.image-load", local_ctx, {}, {"source_mode": "synthetic"})
    second = run_op("indusmind.image-load", local_ctx, {}, {"source_mode": "synthetic"})
    assert first.intermediates["source_info"]["seed"] == 0
    assert second.intermediates["source_info"]["seed"] == 1
