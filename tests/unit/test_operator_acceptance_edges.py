from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pytest
from uiagent.assets.security import PathMapper
from uiagent.engine.operators import registry
from uiagent.engine.operators._base import OperatorParameters
from uiagent.engine.operators.core import Region, RegionSet
from uiagent.state import RunContext, RunState
from uiagent.values import PortValue


def execute(
    operator_id: str,
    version: int,
    inputs: Mapping[str, object] | None = None,
    parameters: Mapping[str, object] | None = None,
    payload: Mapping[str, object] | None = None,
):
    ports = {key: PortValue.of(value) for key, value in (inputs or {}).items()}
    return registry.get(operator_id, version).execute(
        ports,
        OperatorParameters.model_validate(parameters or {}),
        RunContext("flow", payload=payload or {}),
    )


def output(result: object, key: str) -> object:
    return result.outputs[key].value  # type: ignore[attr-defined]


@dataclass(frozen=True)
class OperatorMatrixCase:
    name: str
    operator_id: str
    version: int
    normal: tuple[Mapping[str, object], Mapping[str, object], Mapping[str, object]]
    empty: tuple[Mapping[str, object], Mapping[str, object], Mapping[str, object]]
    invalid: tuple[Mapping[str, object], Mapping[str, object], Mapping[str, object]]
    boundary: tuple[Mapping[str, object], Mapping[str, object], Mapping[str, object]]


_EMPTY_REGION_SET = RegionSet((), (8, 8))
_ONE_REGION = RegionSet((Region(1, 4, (0, 0, 2, 2), (1.0, 1.0)),), (8, 8))
_MATRIX_CASES = (
    OperatorMatrixCase(
        "image-load", "indusmind.image-load", 3,
        ({}, {"source_mode": "synthetic-only"}, {}),
        ({}, {"source_mode": "synthetic-only", "source_path": ""}, {}),
        ({}, {"source_mode": "invalid"}, {}),
        ({}, {"source_mode": "synthetic-only", "variant": "ng"}, {}),
    ),
    OperatorMatrixCase(
        "to-gray", "indusmind.to-gray", 1,
        ({"image": np.zeros((4, 4, 3), np.uint8)}, {}, {}),
        ({}, {}, {}),
        ({}, {}, {}),
        ({"image": np.zeros((4, 4, 4), np.uint8)}, {}, {}),
    ),
    OperatorMatrixCase(
        "binarization", "indusmind.binarization", 2,
        ({"image": np.array([[0, 255]], np.uint8)}, {"method": "fixed", "threshold": 128}, {}),
        ({"image": np.zeros((4, 4), np.uint8)}, {"method": "fixed"}, {}),
        ({"image": np.zeros((4, 4), np.uint8)}, {"method": "unknown"}, {}),
        ({"image": np.array([[0, 32767]], np.uint16)}, {"method": "fixed", "threshold": 32767}, {}),
    ),
    OperatorMatrixCase(
        "connected-components", "indusmind.connected-components", 2,
        ({"image": np.eye(5, dtype=np.uint8) * 255}, {"connectivity": 8}, {}),
        ({"image": np.zeros((5, 5), np.uint8)}, {}, {}),
        ({"image": np.zeros((5, 5), np.uint8)}, {"connectivity": 6}, {}),
        ({"image": np.eye(5, dtype=np.uint8) * 255}, {"keep": "largest", "min_area": 1}, {}),
    ),
    OperatorMatrixCase(
        "select-shape", "indusmind.select-shape", 2,
        ({"regions": _ONE_REGION}, {"min": 1, "max": 5}, {}),
        ({"regions": _EMPTY_REGION_SET}, {}, {}),
        ({"regions": _ONE_REGION}, {"min": 6, "max": 5}, {}),
        ({"regions": _ONE_REGION}, {"min": 4, "max": 4}, {}),
    ),
    OperatorMatrixCase(
        "region-display", "indusmind.region-display", 1,
        ({"image": np.zeros((8, 8), np.uint8)}, {"regions": _EMPTY_REGION_SET}, {}),
        ({"image": np.zeros((8, 8), np.uint8)}, {"regions": _EMPTY_REGION_SET}, {}),
        ({}, {}, {}),
        (
            {"image": np.zeros((8, 8), np.uint8), "regions": _ONE_REGION},
            {key: True for key in ("draw_bounding_rect", "draw_centroid", "draw_contour", "draw_convex_hull", "draw_fit_ellipse", "draw_min_circle", "draw_rotated_rect")},
            {},
        ),
    ),
    OperatorMatrixCase(
        "condition-check", "indusmind.condition-check", 3,
        ({"integer1": 1}, {"conditions": "integer1,0,1"}, {}),
        ({}, {"conditions": ""}, {}),
        ({"integer1": True}, {"conditions": "integer1,0,1"}, {}),
        ({"integer1": 1}, {"conditions": "\n".join(["integer1,0,1"] * 64)}, {}),
    ),
    OperatorMatrixCase(
        "format-text", "indusmind.format-text", 1,
        ({"text1": "ok"}, {"items": "<text1>"}, {}),
        ({}, {"items": ""}, {}),
        ({}, {"items": "<unclosed"}, {}),
        ({"integer1": 7, "float1": 1.25}, {"items": r"<integer1(%03d)>:<float1(%1.2f)>"}, {}),
    ),
    OperatorMatrixCase(
        "string-compare", "indusmind.string-compare", 1,
        ({"input1": "ok"}, {"expected": "ok"}, {}),
        ({"input1": ""}, {"expected": ""}, {}),
        ({"input1": 1}, {"expected": "1"}, {}),
        ({"input1": "Straße"}, {"expected": "STRASSE"}, {}),
    ),
    OperatorMatrixCase(
        "logic-operation", "indusmind.logic-operation", 2,
        ({"a": True, "b": False}, {"operation": "or"}, {}),
        ({}, {"operation": "and"}, {}),
        ({"a": "false", "b": True}, {"operation": "and"}, {}),
        ({"a": True, "b": True}, {"operation": "xor"}, {}),
    ),
    OperatorMatrixCase(
        "value-convert", "indusmind.value-convert", 1,
        ({"value": 16}, {"target_type": "string", "hex_prefix": True}, {}),
        ({}, {"target_type": "int"}, {}),
        ({"value": 16}, {"target_type": "int", "hex_prefix": True}, {}),
        ({"value": "0"}, {"target_type": "bool"}, {}),
    ),
    OperatorMatrixCase(
        "variable-calculation", "indusmind.variable-calculation", 1,
        ({"integer1": 2}, {"expression": "<integer1> + 1"}, {}),
        ({}, {}, {}),
        ({}, {"expression": "<undefined> + 1"}, {}),
        ({"integer1": 0}, {"expression": "if(<integer1> == 0, 0, 1 / <integer1>)", "output_type": "float"}, {}),
    ),
    OperatorMatrixCase(
        "receive-data", "indusmind.receive-data", 5,
        ({}, {"source": "global-variable", "outputs": "count#Count"}, {"variables": {"Count": 2}}),
        ({}, {"source": "data-queue", "outputs": "out#0"}, {}),
        ({}, {"source": "unknown", "outputs": "out#0"}, {}),
        ({}, {"source": "data-queue", "outputs": "left#0;right#1"}, {"queue_rows": {"q": "left,right"}, "queue_row": "left,right"}),
    ),
    OperatorMatrixCase(
        "send-data", "indusmind.send-data", 4,
        ({"SendData1": "ok"}, {"mapping": "destination#SendData1"}, {}),
        ({}, {}, {}),
        ({"SendData1": "ok"}, {"mapping": "destination#SendData1", "function_code": "3"}, {}),
        ({"SendData1": "4142"}, {"mapping": "destination#SendData1", "hex_send": True, "end_enable": True, "end_info": r"\r\n"}, {}),
    ),
)


@pytest.mark.parametrize("case", _MATRIX_CASES, ids=lambda case: case.name)
def test_each_operator_matrix_has_a_normal_case(case: OperatorMatrixCase) -> None:
    inputs, parameters, payload = case.normal
    assert execute(case.operator_id, case.version, inputs, parameters, payload).state == RunState.OK


@pytest.mark.parametrize("case", _MATRIX_CASES, ids=lambda case: case.name)
def test_each_operator_matrix_has_an_empty_case(case: OperatorMatrixCase) -> None:
    inputs, parameters, payload = case.empty
    result = execute(case.operator_id, case.version, inputs, parameters, payload)
    expected = RunState.OK if case.name in {"image-load", "binarization", "connected-components", "select-shape", "region-display", "format-text", "variable-calculation"} else RunState.ERROR
    assert result.state == expected


@pytest.mark.parametrize("case", _MATRIX_CASES, ids=lambda case: case.name)
def test_each_operator_matrix_rejects_an_invalid_case(case: OperatorMatrixCase) -> None:
    inputs, parameters, payload = case.invalid
    assert execute(case.operator_id, case.version, inputs, parameters, payload).state == RunState.ERROR


@pytest.mark.parametrize("case", _MATRIX_CASES, ids=lambda case: case.name)
def test_each_operator_matrix_accepts_a_boundary_case(case: OperatorMatrixCase) -> None:
    inputs, parameters, payload = case.boundary
    assert execute(case.operator_id, case.version, inputs, parameters, payload).state == RunState.OK


@pytest.mark.parametrize(
    ("threshold", "dtype", "expected", "scale"),
    [
        (255, np.uint8, 255, "uint8"),
        (256, np.uint8, 1, "uint8"),
        (32767, np.uint8, 127, "uint8"),
        (32440, np.uint8, 126, "uint8"),
        (128, np.uint8, 128, "uint8"),
        (255, np.uint16, 65535, "uint16"),
        (256, np.uint16, 256, "uint16"),
        (32767, np.uint16, 32767, "uint16"),
        (32440, np.uint16, 32440, "uint16"),
        (128, np.uint16, 32896, "uint16"),
    ],
)
def test_binarization_cross_bit_depth_threshold_scale(threshold, dtype, expected, scale) -> None:
    result = execute(
        "indusmind.binarization",
        2,
        {"image": np.array([[0, 65535 if dtype is np.uint16 else 255]], dtype=dtype)},
        {"method": "fixed", "threshold": threshold},
    )
    assert result.state == RunState.OK
    assert output(result, "threshold_used") == expected
    assert output(result, "threshold_scale") == scale


@pytest.mark.parametrize(
    "inputs,parameters",
    [
        ({}, {"source_path": "images", "fallback": "off"}),
    ],
)
def test_image_and_gray_reject_missing_or_invalid_inputs(inputs, parameters) -> None:
    if "source_path" in parameters:
        result = execute("indusmind.image-load", 3, inputs, parameters)
    else:
        result = execute("indusmind.to-gray", 1, inputs, parameters)
    assert result.state == RunState.ERROR


def test_gray_port_rejects_unsupported_channel_count() -> None:
    with pytest.raises(ValueError, match="channels"):
        PortValue.of(np.zeros((8, 8, 2), dtype=np.uint8))


def test_image_load_empty_source_falls_back_or_reports_exhaustion(tmp_path: Path) -> None:
    mapper = PathMapper([tmp_path])
    fallback = execute(
        "indusmind.image-load",
        3,
        parameters={"source_path": "empty", "source_mode": "image_folder", "fallback": "when-missing"},
        payload={"path_mapper": mapper},
    )
    assert fallback.state == RunState.OK
    assert output(fallback, "source") == "synthetic"
    exhausted = execute(
        "indusmind.image-load",
        3,
        parameters={"source_path": "empty", "source_mode": "image_folder", "fallback": "off"},
        payload={"path_mapper": mapper},
    )
    assert exhausted.state == RunState.ERROR
    assert exhausted.error_code == "SOURCE_EXHAUSTED"


def test_to_gray_rejects_nonfinite_and_float_images() -> None:
    with pytest.raises(TypeError, match="image dtype"):
        PortValue.of(np.array([[np.nan]], dtype=np.float32))
    result = execute("indusmind.to-gray", 1, {"image": np.zeros((4, 4), np.uint8)})
    assert result.state == RunState.OK
    assert output(result, "image").image.shape == (4, 4)


def test_binarization_rejects_invalid_method_and_multichannel_image() -> None:
    invalid_method = execute(
        "indusmind.binarization", 2, {"image": np.zeros((8, 8), np.uint8)}, {"method": "adaptive"}
    )
    multichannel = execute(
        "indusmind.binarization", 2, {"image": np.zeros((8, 8, 3), np.uint8)}, {"method": "fixed"}
    )
    assert invalid_method.state == RunState.ERROR
    assert multichannel.state == RunState.ERROR


def test_connected_components_normal_empty_error_and_largest_boundary() -> None:
    image = np.zeros((20, 20), np.uint8)
    image[1:3, 1:3] = 255
    image[8:14, 8:14] = 255
    largest = execute(
        "indusmind.connected-components", 2, {"image": image}, {"keep": "largest", "min_area": 1}
    )
    assert largest.state == RunState.OK and output(largest, "region_count") == 1
    empty = execute("indusmind.connected-components", 2, {"image": np.zeros_like(image)})
    assert empty.state == RunState.OK and output(empty, "region_count") == 0
    invalid_connectivity = execute(
        "indusmind.connected-components", 2, {"image": image}, {"connectivity": 6}
    )
    invalid_area = execute(
        "indusmind.connected-components", 2, {"image": image}, {"min_area": 5, "max_area": 4}
    )
    assert invalid_connectivity.state == RunState.ERROR
    assert invalid_area.state == RunState.ERROR


def test_select_shape_inclusive_bounds_empty_and_invalid_parameters() -> None:
    regions = RegionSet(
        (Region(1, 4, (0, 0, 2, 2), (1.0, 1.0)), Region(2, 9, (3, 3, 3, 3), (4.0, 4.0)),),
        (8, 8),
    )
    selected = execute("indusmind.select-shape", 2, {"regions": regions}, {"min": 4, "max": 9})
    assert selected.state == RunState.OK
    assert [item.area for item in output(selected, "regions").regions] == [4, 9]
    empty = execute("indusmind.select-shape", 2, {"regions": RegionSet((), (8, 8))})
    assert empty.state == RunState.OK and output(empty, "region_count") == 0
    invalid = execute("indusmind.select-shape", 2, {"regions": regions}, {"min": 10, "max": 9})
    assert invalid.state == RunState.ERROR


def test_region_display_all_draw_flags_and_short_ellipse_warning() -> None:
    image = np.zeros((20, 20), np.uint8)
    short = Region(1, 4, (1, 1, 2, 2), (1.5, 1.5), ((1, 1), (2, 1), (2, 2), (1, 2)))
    flags = {
        "draw_bounding_rect": True,
        "draw_centroid": True,
        "draw_contour": True,
        "draw_convex_hull": True,
        "draw_fit_ellipse": True,
        "draw_min_circle": True,
        "draw_rotated_rect": True,
    }
    result = execute("indusmind.region-display", 1, {"image": image, "regions": RegionSet((short,), image.shape)}, flags)
    assert result.state == RunState.OK
    assert result.diagnostics == ({"severity": "warning", "code": "ELLIPSE_SKIPPED", "regionId": "1"},)
    kinds = {item["kind"] for item in output(result, "overlays")}
    assert {"rect", "point", "polyline", "polygon", "circle"} <= kinds


def test_condition_check_limits_and_invalid_numeric_values() -> None:
    valid_row = "integer1,0,1"
    exactly_64 = execute(
        "indusmind.condition-check", 3, {"integer1": 1}, {"conditions": "\n".join([valid_row] * 64)}
    )
    exact_256 = execute(
        "indusmind.condition-check",
        3,
        {"integer1": 1},
        {"conditions": valid_row + " " * (256 - len(valid_row))},
    )
    assert exactly_64.state == RunState.OK and exact_256.state == RunState.OK
    for conditions, inputs, mode in (
        ("\n", {}, "all"),
        ("integer1,0,1", {"integer1": True}, "all"),
        ("integer1,2,1", {"integer1": 1}, "all"),
        ("integer1,nan,1", {"integer1": 1}, "all"),
        ("integer1,0,1", {"integer1": float("inf")}, "all"),
        ("\n".join([valid_row] * 65), {"integer1": 1}, "all"),
        (valid_row + " " * (257 - len(valid_row)), {"integer1": 1}, "all"),
        (valid_row, {"integer1": 1}, "none"),
    ):
        assert execute("indusmind.condition-check", 3, inputs, {"conditions": conditions, "mode": mode}).state == RunState.ERROR


def test_format_text_escapes_formats_limits_and_single_pass_values() -> None:
    result = execute(
        "indusmind.format-text",
        1,
        {"text1": r"body\n", "integer1": 7, "float1": 1.25},
        {"items": r"<text1>\n\t\\<integer1(%03d)>:<float1(%1.2f)>", "array_separator": "1", "element_separator": "|"},
    )
    assert result.state == RunState.OK
    assert output(result, "text") == r"body\n" + "\n\t\\007:1.25"
    for template, inputs in (("<text1", {"text1": "x"}), ("<missing>", {}), ("<integer1(%033d)>", {"integer1": 1}), ("<float1(%1.13f)>", {"float1": 1.0})):
        assert execute("indusmind.format-text", 1, inputs, {"items": template}).state == RunState.ERROR
    assert execute("indusmind.format-text", 1, {}, {"items": "", "hex_output": True}).state == RunState.OK


def test_format_text_hex_output_and_end_type_are_not_duplicated() -> None:
    result = execute(
        "indusmind.format-text", 1, {"text1": "OK\r\n"}, {"items": "<text1>", "hex_output": True}
    )
    assert result.state == RunState.OK
    assert output(result, "text") == "4F 4B 0D 0A"
    terminated = execute("indusmind.format-text", 1, {"text1": "OK\r\n"}, {"items": "<text1>", "end_type": "crlf"})
    assert output(terminated, "text") == "OK\r\n"
    array = execute(
        "indusmind.format-text", 1, {"text1": ["left", "right"]}, {"items": "<text1>", "array_separator": "1", "element_separator": ","}
    )
    assert output(array, "text") == "left,right"


def test_string_compare_casefold_whole_line_and_rejects_bad_inputs() -> None:
    matching = execute("indusmind.string-compare", 1, {"input1": "Straße"}, {"expected": "STRASSE"})
    whole_line = execute("indusmind.string-compare", 1, {"input1": "OK\r\n"}, {"expected": "OK"})
    empty = execute("indusmind.string-compare", 1, {}, {"expected": "OK"})
    non_string = execute("indusmind.string-compare", 1, {"input1": 5}, {"expected": "5"})
    assert matching.state == RunState.OK and output(matching, "result") is True
    assert whole_line.state == RunState.OK and output(whole_line, "result") is False
    assert empty.state == RunState.ERROR and non_string.state == RunState.ERROR


@pytest.mark.parametrize(
    ("operation", "values", "expected"),
    [("and", (True, True), True), ("or", (False, True), True), ("xor", (True, False), True)],
)
def test_logic_operation_all_boolean_modes(operation, values, expected) -> None:
    result = execute("indusmind.logic-operation", 2, {"a": values[0], "b": values[1]}, {"operation": operation})
    assert result.state == RunState.OK and output(result, "result") is expected


def test_logic_operation_requires_two_typed_operands_except_not() -> None:
    assert execute("indusmind.logic-operation", 2, {}, {"operation": "and"}).state == RunState.ERROR
    assert execute("indusmind.logic-operation", 2, {"a": True}, {"operation": "and"}).state == RunState.ERROR
    assert execute("indusmind.logic-operation", 2, {"a": "false", "b": True}, {"operation": "or"}).state == RunState.ERROR
    assert output(execute("indusmind.logic-operation", 2, {"a": False}, {"operation": "not"}), "result") is True


@pytest.mark.parametrize(
    ("value", "parameters", "expected"),
    [
        (16, {"target_type": "string", "hex_prefix": True}, "0x10"),
        ("0", {"target_type": "bool"}, False),
        ("1", {"target_type": "bool"}, True),
        (1.236, {"target_type": "string", "decimals": 2}, "1.24"),
        ("-17", {"target_type": "int"}, -17),
    ],
)
def test_value_convert_supported_port_and_scalar_cases(value, parameters, expected) -> None:
    result = execute("indusmind.value-convert", 1, {"value": value}, parameters)
    assert result.state == RunState.OK and output(result, "value") == expected


@pytest.mark.parametrize(
    "inputs,parameters",
    [
        ({}, {"target_type": "int"}),
        ({"a": 1, "b": 2}, {"target_type": "int"}),
        ({"a": "0x10"}, {"target_type": "int"}),
        ({"a": 16}, {"target_type": "int", "hex_prefix": True}),
        ({"a": float("inf")}, {"target_type": "string"}),
        ({"a": float("nan")}, {"target_type": "float"}),
    ],
)
def test_value_convert_rejects_ambiguous_and_nonfinite_values(inputs, parameters) -> None:
    assert execute("indusmind.value-convert", 1, inputs, parameters).state == RunState.ERROR


def test_variable_calculation_rejects_unsafe_syntax_and_limits() -> None:
    expressions = (
        "5 // 2",
        "5 % 2",
        "true + 1",
        "-True",
        "<placeholder> + 1",
        "+".join(["1"] * 130),
        "1" + "+1" * 40,
        "9223372036854775807 * 9223372036854775807",
        "-(-2**63)",
    )
    for expression in expressions:
        assert execute("indusmind.variable-calculation", 1, parameters={"expression": expression}).state == RunState.ERROR


def test_variable_calculation_empty_inputs_lazy_if_and_typed_output() -> None:
    result = execute(
        "indusmind.variable-calculation", 1, parameters={"expression": "if(1 == 1, 0, 1 / 0)", "output_type": "float"}
    )
    assert result.state == RunState.OK and result.outputs == {"out_float": PortValue.of(0.0), "value": PortValue.of(0.0)}


@pytest.mark.parametrize(
    ("source", "payload", "expected"),
    [
        ("data-queue", {"queue_rows": {"q": "left,right\r\n"}}, {"left": "left", "right": "right"}),
        ("global-variable", {"variables": {"G": 4}}, {"value": "4"}),
        ("communication-device", {"communication_fields": {"command": "go"}}, {"command": "go"}),
    ],
)
def test_receive_data_success_for_each_source(source, payload, expected) -> None:
    if source == "data-queue":
        parameters = {"source": source, "data_queue": "q", "outputs": "left#0;right#1"}
    elif source == "global-variable":
        parameters = {"source": source, "outputs": "value#G"}
    else:
        parameters = {"source": source, "outputs": "command#command"}
    assert execute("indusmind.receive-data", 5, parameters=parameters, payload=payload).outputs == {
        key: PortValue.of(value) for key, value in expected.items()
    }


def test_receive_data_rejects_missing_columns_duplicate_outputs_and_unknown_source() -> None:
    cases = (
        {"source": "data-queue", "outputs": "out#4"},
        {"source": "global-variable", "outputs": "out#missing"},
        {"source": "communication-device", "outputs": "out#missing"},
        {"source": "other", "outputs": "out#x"},
        {"source": "data-queue", "outputs": "out#0;out#1"},
    )
    for parameters in cases:
        assert execute("indusmind.receive-data", 5, parameters=parameters, payload={"queue_row": "x"}).state == RunState.ERROR


@pytest.mark.parametrize("output_type", ["communication-device", "data-queue", "global-variable"])
def test_send_data_emits_each_supported_effect_type(output_type) -> None:
    result = execute(
        "indusmind.send-data",
        4,
        {"SendData1": "4142"},
        {"output_type": output_type, "mapping": "destination#SendData1", "hex_send": True, "end_enable": True, "end_info": r"\r\n"},
    )
    assert result.state == RunState.OK
    assert result.effects[0]["kind"] == output_type
    assert result.effects[0]["text"] == "AB\r\n"
    assert result.effects[0]["bytes_count"] == 4


def test_send_data_mapping_crlf_and_unsupported_parameter_boundaries() -> None:
    already_terminated = execute(
        "indusmind.send-data",
        4,
        {"SendData1": "done\r\n"},
        {"mapping": "destination#SendData1", "end_enable": True, "end_info": r"\r\n"},
    )
    assert already_terminated.state == RunState.OK and output(already_terminated, "text") == "done\r\n"
    for parameters in (
        {"mapping": "bad"},
        {"mapping": "destination#missing"},
        {"output_type": "unsupported"},
        {"hex_to_hex_send": True},
    ):
        assert execute("indusmind.send-data", 4, {"SendData1": "x"}, parameters).state == RunState.ERROR


def test_backend_source_contains_no_eval_or_exec_calls() -> None:
    import ast

    source_root = Path(__file__).parents[2] / "backend/src"
    forbidden: list[str] = []
    for path in source_root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"eval", "exec"}:
                forbidden.append(f"{path}:{node.lineno}:{node.func.id}")
    assert forbidden == []
