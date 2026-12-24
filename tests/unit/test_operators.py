import cv2
import numpy as np
import pytest
from uiagent.assets.security import PathMapper
from uiagent.engine.operators import registry
from uiagent.engine.operators._base import BaseOperator, OperatorParameters
from uiagent.engine.operators.core import OperatorRegistry, Region, RegionSet
from uiagent.engine.operators.image import ImageLoadOperator
from uiagent.state import RunContext, RunState
from uiagent.values import PortValue


def run(name, version, inputs=None, params=None, context=None):
    typed_inputs = {key: PortValue.of(value) for key, value in (inputs or {}).items()}
    result = registry.get(name, version).execute(
        typed_inputs,
        OperatorParameters.model_validate(params or {}),
        context or RunContext("flow"),
    )
    result.outputs = {key: value.value for key, value in result.outputs.items()}
    return result


def test_registry_has_all_fourteen_operators(): assert len(registry.ids()) == 14


def test_image_chain_and_overlay():
    image = np.zeros((100, 100), dtype=np.uint8); image[10:30, 10:30] = 255
    threshold = run("indusmind.binarization", 2, {"image": image}, {"method": "fixed", "threshold": 128})
    regions = run("indusmind.connected-components", 2, threshold.outputs, {"connectivity": 8, "min_area": 1, "max_area": 10000})
    assert isinstance(regions.outputs["regions"], RegionSet)
    selected = run("indusmind.select-shape", 2, regions.outputs, {"min": 100, "max": 500})
    displayed = run("indusmind.region-display", 1, {"image": image, **selected.outputs}, {})
    assert displayed.outputs["region_count"] == 1 and displayed.outputs["overlay"]["kind"] == "group"


def test_threshold_scale_and_otsu():
    image = np.array([[0, 32767], [32440, 65535]], dtype=np.uint16)
    result = run("indusmind.binarization", 2, {"image": image}, {"method": "fixed", "threshold": 32767})
    assert result.state == RunState.OK and result.outputs["image"].image.dtype == np.uint8
    result = run("indusmind.binarization", 2, {"image": np.full((10, 10), 128, np.uint8)}, {"method": "otsu"})
    assert result.state == RunState.OK and "threshold_used" in result.outputs


def test_text_logic_convert_and_safe_expression():
    text = run("indusmind.format-text", 1, {"text1": True, "integer1": 3, "float1": 1.2}, {"items": "ok=<text1>,n=<integer1(%0d)>,f=<float1(%1.2f)>\\r\\n"})
    assert text.outputs["text"] == "ok=true,n=3,f=1.20\r\n"
    assert run("indusmind.logic-operation", 2, {"a": True, "b": False}, {"operation": "xor"}).outputs["result"] is True
    assert run("indusmind.value-convert", 1, {"x": 16}, {"target_type": "string", "hex_prefix": True}).outputs["value"] == "0x10"
    assert run("indusmind.variable-calculation", 1, {"integer1": 0, "integer2": 3}, {"expression": "if(<integer1> > 0, 10 / <integer1>, 0)"}).outputs["value"] == 0
    assert run("indusmind.variable-calculation", 1, {}, {"expression": "__import__('os').system('x')"}).state == RunState.ERROR


def test_condition_and_compare():
    assert run("indusmind.condition-check", 3, {"integer1": 2}, {"conditions": "integer1,0,2\n", "mode": "all"}).outputs["ok_ng"]
    assert run("indusmind.string-compare", 1, {"input1": "OK"}, {"expected": "ok", "ignore_case": True}).outputs["result"]


def test_select_shape_reuses_regions_attached_to_filtered_image():
    image = np.zeros((32, 32), dtype=np.uint8)
    image[1:3, 1:3] = 255
    image[10:20, 10:20] = 255
    filtered = run("indusmind.connected-components", 2, {"image": image}, {"min_area": 20, "max_area": 500})
    selected = run("indusmind.select-shape", 2, {"image": filtered.outputs["image"]}, {"min": 0, "max": 1000})
    assert filtered.outputs["region_count"] == 1
    assert selected.outputs["region_count"] == 1
    assert selected.outputs["regions"].regions[0].area == 100


def test_image_load_uses_natural_order_and_reports_non_looping_exhaustion(tmp_path):
    for name, pixel in (("frame10.png", 10), ("frame2.png", 2)):
        assert cv2.imwrite(str(tmp_path / name), np.full((8, 8), pixel, np.uint8))
    mapper = PathMapper([tmp_path])
    cursor = {"value": 0}
    params = {"source_path": str(tmp_path), "source_loop": False}

    first = ImageLoadOperator().execute({}, OperatorParameters.model_validate(params), RunContext("flow", payload={"path_mapper": mapper, "image_cursor_state": cursor}))
    assert first.state == RunState.OK and first.outputs["filename"].value == "frame2.png"
    assert cursor["value"] == 1

    second = ImageLoadOperator().execute({}, OperatorParameters.model_validate(params), RunContext("flow", payload={"path_mapper": mapper, "image_cursor_state": cursor}))
    assert second.state == RunState.OK and second.outputs["filename"].value == "frame10.png"
    assert cursor["value"] == 2

    exhausted = ImageLoadOperator().execute({}, OperatorParameters.model_validate(params), RunContext("flow", payload={"path_mapper": mapper, "image_cursor_state": cursor}))
    assert exhausted.state == RunState.ERROR and exhausted.error_code == "SOURCE_EXHAUSTED"


def test_image_load_resolves_every_folder_entry_and_supports_image_file_mode(tmp_path):
    approved = tmp_path / "approved"
    outside = tmp_path / "outside"
    approved.mkdir()
    outside.mkdir()
    image_path = approved / "one.png"
    escaped_path = outside / "outside.png"
    assert cv2.imwrite(str(image_path), np.full((8, 8), 77, np.uint8))
    assert cv2.imwrite(str(escaped_path), np.full((8, 8), 88, np.uint8))
    mapper = PathMapper([approved])
    file_params = {"source_mode": "image_file", "source_path": str(image_path), "fallback": "off"}
    loaded_file = ImageLoadOperator().execute(
        {}, OperatorParameters.model_validate(file_params), RunContext("flow", payload={"path_mapper": mapper})
    )
    assert loaded_file.state == RunState.OK
    assert loaded_file.outputs["filename"].value == "one.png"
    assert int(loaded_file.outputs["image"].value.image[0, 0]) == 77

    (approved / "escape.png").symlink_to(escaped_path)
    folder_params = {"source_mode": "image_folder", "source_path": str(approved), "fallback": "off"}
    rejected = ImageLoadOperator().execute(
        {}, OperatorParameters.model_validate(folder_params), RunContext("flow", payload={"path_mapper": mapper})
    )
    assert rejected.state == RunState.ERROR
    assert "escapes approved root" in str(rejected.error)


def test_operator_numeric_channel_and_boolean_boundaries():
    bgra = np.zeros((3, 3, 4), dtype=np.uint8)
    bgra[:, :, :3] = (20, 80, 160)
    expected_gray = cv2.cvtColor(bgra, cv2.COLOR_BGRA2GRAY)
    gray = run("indusmind.to-gray", 1, {"image": bgra})
    assert np.array_equal(gray.outputs["image"].image, expected_gray)
    with pytest.raises(TypeError, match="image dtype"):
        PortValue.of(np.zeros((2, 2), np.float32))

    uint8_scaled = run("indusmind.binarization", 2, {"image": np.array([[0, 255]], np.uint8)}, {"method": "fixed", "threshold": 300})
    uint16_scaled = run("indusmind.binarization", 2, {"image": np.array([[0, 65535]], np.uint16)}, {"method": "fixed", "threshold": 128})
    assert uint8_scaled.outputs["threshold_used"] == 1
    assert uint16_scaled.outputs["threshold_used"] == 32896
    adaptive_source = np.random.default_rng(17).integers(0, 256, (32, 32), dtype=np.uint8)
    for method in ("adaptive_mean", "adaptive_gaussian"):
        adaptive = run("indusmind.binarization", 2, {"image": adaptive_source}, {"method": method, "block_size": 9})
        assert adaptive.state == RunState.OK and adaptive.outputs["image"].image.dtype == np.uint8

    assert run("indusmind.condition-check", 3, {}, {"conditions": "\n"}).state == RunState.ERROR
    assert run("indusmind.condition-check", 3, {"value": True}, {"conditions": "value,0,1"}).state == RunState.ERROR
    assert run("indusmind.string-compare", 1, {"input1": "ß"}, {"expected": "SS"}).outputs["result"] is True
    assert run("indusmind.string-compare", 1, {"input1": ""}, {"expected": ""}).state == RunState.ERROR
    assert run("indusmind.logic-operation", 2, {"a": True}, {"operation": "and"}).state == RunState.ERROR
    assert run("indusmind.value-convert", 1, {"x": "0"}, {"target_type": "bool"}).outputs["out_bool"] is False
    assert run("indusmind.value-convert", 1, {"x": "16"}, {"target_type": "int", "hex_prefix": True}).state == RunState.ERROR


def test_format_text_decodes_only_template_and_bounds_expansion():
    result = run(
        "indusmind.format-text",
        1,
        {"text1": r"value\nkept"},
        {"items": r"literal\n<text1>\\n", "end_type": "crlf"},
    )
    assert result.outputs["text"] == "literal\n" + r"value\nkept" + r"\n" + "\r\n"
    oversized = run("indusmind.format-text", 1, {"text1": "x" * 65537}, {"items": "<text1>"})
    assert oversized.state == RunState.ERROR


def test_format_text_float_default_precision_and_zero_array_separator():
    default_precision = run("indusmind.format-text", 1, {"float1": 1.23456789}, {"items": "<float1(%f)>"})
    assert default_precision.state == RunState.OK
    assert default_precision.outputs["text"] == "1.234568"
    joined_without_extra_separator = run(
        "indusmind.format-text",
        1,
        {"text1": ["left", "right"]},
        {"items": "<text1>", "array_separator": "0", "element_separator": "|"},
    )
    assert joined_without_extra_separator.state == RunState.OK
    assert joined_without_extra_separator.outputs["text"] == "leftright"


def test_variable_calculation_emits_the_requested_port_type():
    result = run(
        "indusmind.variable-calculation",
        1,
        {"integer1": 0},
        {"expression": "if(<integer1> == 0, 0, 1 / <integer1>)", "output_type": "float"},
    )
    assert result.state == RunState.OK
    assert result.outputs == {"out_float": 0.0, "value": 0.0}
    lazy = run("indusmind.variable-calculation", 1, {}, {"expression": "if(1 == 1, 7, 1 / 0)", "output_type": "int"})
    assert lazy.state == RunState.OK and lazy.outputs["out_int"] == 7
    lazy_false = run("indusmind.variable-calculation", 1, {}, {"expression": "if(1 == 0, 1 / 0, 7)", "output_type": "int"})
    assert lazy_false.state == RunState.OK and lazy_false.outputs["out_int"] == 7
    minimum = run("indusmind.variable-calculation", 1, {}, {"expression": "-2**63", "output_type": "int"})
    assert minimum.state == RunState.OK and minimum.outputs["out_int"] == -(2**63)
    minimum_literal = run("indusmind.variable-calculation", 1, {}, {"expression": "-9223372036854775808", "output_type": "int"})
    assert minimum_literal.state == RunState.OK and minimum_literal.outputs["out_int"] == -(2**63)
    overflow = run("indusmind.variable-calculation", 1, {}, {"expression": "-(-2**63)", "output_type": "int"})
    assert overflow.state == RunState.ERROR and overflow.error_code == "CALCULATION_OVERFLOW"
    multiply_overflow = run("indusmind.variable-calculation", 1, {}, {"expression": "9223372036854775807 * 2", "output_type": "int"})
    assert multiply_overflow.state == RunState.ERROR and multiply_overflow.error_code == "CALCULATION_OVERFLOW"
    input_overflow = run("indusmind.variable-calculation", 1, {"integer1": 2**63}, {"expression": "<integer1>", "output_type": "int"})
    assert input_overflow.state == RunState.ERROR and input_overflow.error_code == "CALCULATION_OVERFLOW"
    division_by_zero = run("indusmind.variable-calculation", 1, {}, {"expression": "1 / 0", "output_type": "float"})
    assert division_by_zero.state == RunState.ERROR and division_by_zero.error_code == "CALCULATION_ERROR"
    assert run("indusmind.variable-calculation", 1, {}, {"expression": "true + 1"}).state == RunState.ERROR
    assert run("indusmind.variable-calculation", 1, {}, {"expression": "5 % 2"}).state == RunState.ERROR


def test_execute_populates_typed_frames_overlays_and_metrics():
    image = np.zeros((24, 24), dtype=np.uint8)
    region_set = RegionSet((Region(1, 9, (1, 1, 3, 3), (2.0, 2.0)),), image.shape)
    result = registry.get("indusmind.region-display", 1).execute(
        {"image": PortValue.of(image), "regions": PortValue.of(region_set)},
        OperatorParameters.model_validate({"draw_centroid": True}),
        RunContext("flow"),
    )
    assert len(result.frames) == 1
    assert len(result.overlays) == 1
    assert result.metrics["region_count"] == 1.0


def test_receive_data_sources_and_send_data_effect_contract():
    queue_row = run(
        "indusmind.receive-data",
        5,
        params={"source": "data-queue", "data_queue": "q1", "outputs": "out0#0;out1#1", "split_info": ","},
        context=RunContext("flow", payload={"queue_rows": {"q1": "left,right\r\n"}}),
    )
    assert queue_row.outputs == {"out0": "left", "out1": "right"}
    global_values = run(
        "indusmind.receive-data",
        5,
        params={"source": "global-variable", "outputs": "out0#ProductTotal;out1#ProductOK"},
        context=RunContext("flow", payload={"variables": {"ProductTotal": 12, "ProductOK": 9}}),
    )
    assert global_values.outputs == {"out0": "12", "out1": "9"}
    communication = run(
        "indusmind.receive-data",
        5,
        params={"source": "communication-device", "outputs": "out0#command"},
        context=RunContext("flow", payload={"communication_fields": {"command": "run"}}),
    )
    assert communication.outputs == {"out0": "run"}
    assert run("indusmind.receive-data", 5, params={"source": "data-queue"}).state == RunState.ERROR

    sent = run(
        "indusmind.send-data",
        4,
        {"SendData1": "4142"},
        {"output_type": "communication-device", "mapping": "destination#SendData1", "hex_send": True, "end_enable": True, "end_info": r"\r\n"},
    )
    assert sent.outputs == {"sent": True, "text": "AB\r\n", "bytes_count": 4}
    assert sent.effects[0]["kind"] == "communication-device"
    assert sent.effects[0]["bytes_count"] == 4
    byte_sent = run(
        "indusmind.send-data",
        4,
        {"SendData1": "FF"},
        {"output_type": "communication-device", "mapping": "destination#SendData1", "hex_send": True},
    )
    assert byte_sent.effects[0]["payload"] == b"\xff"
    assert byte_sent.effects[0]["bytes_count"] == 1
    assert run("indusmind.value-convert", 1, {"x": "1.25"}, {"target_type": "float"}).outputs["value"] == 1.25
    assert run("indusmind.value-convert", 1, {"x": "NaN"}, {"target_type": "float"}).state == RunState.ERROR
    assert run("indusmind.send-data", 4, {"SendData1": "x"}, {"hex_to_hex_send": True}).state == RunState.ERROR
    assert run("indusmind.send-data", 4, {"SendData1": "x"}, {"function_code": "3"}).state == RunState.ERROR


def test_operator_registry_rejects_duplicate_role_version():
    class DuplicateOperator(BaseOperator):
        operator_id = "test.duplicate"
        contract_version = 1

    local_registry = OperatorRegistry()
    local_registry.register(DuplicateOperator)
    with pytest.raises(ValueError, match="duplicate operator registration"):
        local_registry.register(DuplicateOperator)
