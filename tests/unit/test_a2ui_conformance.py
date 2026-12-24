from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from a2ui.core.validation.schema_validator import SchemaValidator
from uiagent.a2ui.generator import generate
from uiagent.a2ui.validator import (
    BASIC,
    CATALOG,
    VISION,
    DocumentInvalid,
    validate_component,
    validate_document,
)
from uiagent.schemes import import_scheme

ROOT = Path(__file__).parents[2]
FIXTURES = json.loads((ROOT / "schemas/a2ui/conformance.json").read_text())
OVERLAY = json.loads((ROOT / "schemas/vision/overlay.schema.json").read_text())
MANIFEST = import_scheme(next((ROOT / "examples").glob("*.improject")).read_bytes()).manifest()


@pytest.mark.parametrize("case", FIXTURES["overlays"], ids=lambda case: case["id"])
def test_overlay_schema_shared_conformance(case: dict[str, Any]) -> None:
    value = {key: value for key, value in case.items() if key != "valid"}
    result = list(SchemaValidator(OVERLAY).iter_errors(value))
    assert bool(result) is (not case["valid"])


@pytest.mark.parametrize("case", FIXTURES["componentIds"])
def test_component_id_vectors_use_a2ui_ecma_xid(case: dict[str, Any]) -> None:
    schema = {"type": "string", "pattern": r"^[\p{XID_Start}_][\p{XID_Continue}]*$"}
    errors = list(SchemaValidator(schema).iter_errors(case["value"]))
    assert bool(errors) is (not case["valid"])


@pytest.mark.parametrize("case", FIXTURES["catalogs"])
def test_catalog_vectors_require_explicit_basic_catalog(case: dict[str, Any]) -> None:
    if case["valid"]:
        validate_component(case["component"])
    else:
        with pytest.raises(DocumentInvalid):
            validate_component(case["component"])


@pytest.mark.parametrize("case", FIXTURES["components"], ids=lambda case: case["name"])
def test_all_nine_vision_catalog_component_vectors(case: dict[str, Any]) -> None:
    if case["valid"]:
        validate_component(case["component"])
    else:
        with pytest.raises(DocumentInvalid):
            validate_component(case["component"])


def test_protocol_fixtures_use_standard_v1_envelopes() -> None:
    from uiagent.a2ui.validator import PROTOCOL

    assert len(FIXTURES["messages"]) == 4
    for message in FIXTURES["messages"]:
        assert not list(SchemaValidator(PROTOCOL).iter_errors(message))


@pytest.mark.parametrize("case", FIXTURES["boundaries"], ids=lambda case: case["name"])
def test_shared_numeric_boundaries_reject_fractional_values(case: dict[str, Any]) -> None:
    with pytest.raises(DocumentInvalid):
        validate_component(case["component"])


@pytest.mark.parametrize("case", FIXTURES["grid"])
def test_grid_fixture_uses_real_validate_document(case: dict[str, Any]) -> None:
    unique_ids: list[str] = []
    for item in case["items"]:
        cid = item["componentId"]
        if cid not in unique_ids:
            unique_ids.append(cid)
    components: list[dict[str, Any]] = [
        {"id": "root", "component": "GridLayout", "columns": case["columns"], "rows": case["rows"], "gap": 12, "items": case["items"]},
        *[{"id": cid, "component": "KpiMetricTile", "label": cid, "value": 0} for cid in unique_ids],
    ]
    doc = {
        "version": "1.0",
        "createSurface": {"surfaceId": str(uuid4()), "catalogId": VISION, "components": components, "dataModel": {}},
    }
    binding = {"schemaVersion": "1.0", "documentId": str(uuid4()), "revision": 1, "bindings": [], "actions": [], "paramBindings": []}
    if case["valid"]:
        validate_document(doc, binding, MANIFEST)
    else:
        with pytest.raises(DocumentInvalid):
            validate_document(doc, binding, MANIFEST)


def test_generator_is_deterministic_has_nine_types_empty_slots_reset_and_comm_log() -> None:
    first = generate(MANIFEST)
    second = generate(MANIFEST)
    assert first == second
    components = first["a2uiDocument"]["createSurface"]["components"]
    assert {component["component"] for component in components} == set(CATALOG["components"])
    root = components[0]
    assert "placements" not in root
    assert root["columns"] == 12 and root["rows"] == 10
    occupied = sum(item["w"] * item["h"] for item in root["items"])
    assert occupied < root["columns"] * root["rows"]
    # 4 trigger actions + 1 param.reset action
    actions = first["bindingSpec"]["actions"]
    assert sum(1 for a in actions if a["actionName"] == "trigger.run") == len(MANIFEST["triggers"])
    for action in actions:
        if action["actionName"] == "trigger.run":
            component = next(c for c in components if c["id"] == action["componentId"])
            assert component["confirm"] is action["confirm"] is True
    assert any(a["actionName"] == "param.reset" for a in actions)
    panel = next(c for c in components if c["component"] == "ParamControlPanel")
    assert panel["onReset"]["event"]["name"] == "param.reset"
    assert any(b["dataPath"] == "/communication/logs" for b in first["bindingSpec"]["bindings"])
    assert any(b["dataPath"] == "/communication/lastEventAt" for b in first["bindingSpec"]["bindings"])


@pytest.mark.parametrize("component_confirm,action_confirm,valid", [(False, True, True), (True, False, True), (False, False, False)])
def test_trigger_confirmation_requires_component_or_binding(
    component_confirm: bool, action_confirm: bool, valid: bool
) -> None:
    document = generate(MANIFEST)
    trigger = next(component for component in document["a2uiDocument"]["createSurface"]["components"] if component["component"] == "TriggerButton")
    action = next(action for action in document["bindingSpec"]["actions"] if action["componentId"] == trigger["id"] and action["actionName"] == "trigger.run")
    trigger["confirm"] = component_confirm
    action["confirm"] = action_confirm
    if valid:
        validate_document(document["a2uiDocument"], document["bindingSpec"], MANIFEST)
    else:
        with pytest.raises(DocumentInvalid, match="trigger actions require confirmation") as error:
            validate_document(document["a2uiDocument"], document["bindingSpec"], MANIFEST)
        assert error.value.code == "ACTION_CONFIRM"


def test_generator_handles_duplicate_trigger_labels_and_minimal_manifest() -> None:
    dup_manifest = copy.deepcopy(MANIFEST)
    for t in dup_manifest["triggers"][:2]:
        t["name"] = "相同触发器"
    generated = generate(dup_manifest)
    trigger_labels = [
        c["label"]
        for c in generated["a2uiDocument"]["createSurface"]["components"]
        if c["component"] == "TriggerButton"
    ]
    assert len(set(trigger_labels[:2])) == 2
    assert all("·" in label for label in trigger_labels[:2])

    minimal = copy.deepcopy(MANIFEST)
    minimal["flows"] = []
    minimal["nodes"] = []
    minimal["triggers"] = []
    minimal_doc = generate(minimal)
    validate_document(minimal_doc["a2uiDocument"], minimal_doc["bindingSpec"], minimal)


def test_document_rejects_orphans_overlap_basic_text_binding_depth_limits_reset_and_nan() -> None:
    payload = generate(MANIFEST)
    message, binding = payload["a2uiDocument"], payload["bindingSpec"]

    # Orphan component
    orphan = copy.deepcopy(message)
    orphan["createSurface"]["components"].append({"id": "orphan", "component": "KpiMetricTile", "label": "x", "value": 1})
    with pytest.raises(DocumentInvalid, match="reachable"):
        validate_document(orphan, binding, MANIFEST)

    # Overlapping grid items
    overlap = copy.deepcopy(message)
    overlap["createSurface"]["components"][0]["items"][1]["x"] = 0
    with pytest.raises(DocumentInvalid, match="overlap"):
        validate_document(overlap, binding, MANIFEST)

    # Basic Text without @catalogId
    with pytest.raises(DocumentInvalid, match="unknown component"):
        validate_component({"id": "button", "component": "Text", "text": "ready"})

    # Basic Text @path resolving to wrong type (number instead of string)
    with pytest.raises(DocumentInvalid, match="local schema"):
        validate_component({"id": "txt", "component": "Text", "@catalogId": BASIC, "text": {"@path": "/n"}}, {"n": 123})

    # Component tree depth > 8
    deep_components: list[dict[str, Any]] = []
    for depth in range(9):
        cid = "root" if depth == 0 else f"g_{depth}"
        if depth < 8:
            deep_components.append({"id": cid, "component": "GridLayout", "columns": 12, "rows": 8, "items": [{"componentId": f"g_{depth + 1}", "x": 0, "y": 0, "w": 1, "h": 1}]})
        else:
            deep_components.append({"id": cid, "component": "KpiMetricTile", "label": "leaf", "value": 0})
    deep_doc = {"version": "1.0", "createSurface": {"surfaceId": str(uuid4()), "catalogId": VISION, "components": deep_components, "dataModel": {}}}
    empty_spec = {"schemaVersion": "1.0", "documentId": str(uuid4()), "revision": 1, "bindings": [], "actions": [], "paramBindings": []}
    with pytest.raises(DocumentInvalid, match="depth"):
        validate_document(deep_doc, empty_spec, MANIFEST)

    # ResetAction target outside manifest
    bad_reset_spec = copy.deepcopy(binding)
    bad_reset_spec["actions"].append(
        {
            "id": str(uuid4()),
            "componentId": next(c["id"] for c in message["createSurface"]["components"] if c["component"] == "ParamControlPanel"),
            "actionName": "param.reset",
            "scope": "flow",
            "target": {"flowId": str(uuid4())},
        }
    )
    with pytest.raises(DocumentInvalid, match="outside manifest"):
        validate_document(message, bad_reset_spec, MANIFEST)

    # NaN rejection
    nan_doc = copy.deepcopy(message)
    nan_doc["createSurface"]["dataModel"]["statistics"]["rate"] = float("nan")
    with pytest.raises(DocumentInvalid, match="NaN"):
        validate_document(nan_doc, binding, MANIFEST)
