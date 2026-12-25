import hashlib
from pathlib import Path
from uuid import uuid4

import pytest
from uiagent.schemes import SchemeError, import_scheme

SAMPLE = Path(__file__).parents[2] / "examples/02_定子_全局触发_TCP_算法示例版.improject"


def test_sample_counts_and_manifest_are_stable():
    scheme = import_scheme(SAMPLE)
    assert scheme.counts() == {"flows": 4, "nodes": 51, "executionConnections": 52, "inputSubscriptions": 58, "dataQueues": 3, "globalVariables": 2, "communicationDevices": 1, "receiveEvents": 4, "sendEvents": 4, "triggers": 4, "parameters": 484, "uniqueKeys": 69}
    assert hashlib.sha256(SAMPLE.read_bytes()).hexdigest() == "a0ea7bc368ea3834f117d317de5d645940be3d52dfc72d7cc0925cefec428315"
    assert scheme.manifest() == scheme.manifest()
    assert len(scheme.validate()) == 0


def test_parser_rejects_duplicate_keys_and_bad_version():
    with pytest.raises(SchemeError): import_scheme(b'{"project":{},"project":{},"schemaVersion":6}')
    with pytest.raises(SchemeError): import_scheme(b'{"project":{},"schemaVersion":5}')


def test_parser_detects_dangling_and_cycle():
    scheme = import_scheme(SAMPLE)
    scheme.raw["project"]["flows"][0]["executionConnections"][0]["targetNodeId"] = "missing"
    assert any(d["code"] == "DANGLING_EDGE" for d in scheme.validate())
    scheme = import_scheme(SAMPLE); flow = scheme.raw["project"]["flows"][0]; first, second = [n["id"] for n in flow["nodes"][:2]]
    flow["executionConnections"].append({"sourceNodeId": second, "targetNodeId": first})
    assert any(d["code"] == "CYCLE" for d in scheme.validate())


def test_export_preserves_unknown_fields_and_raw_type():
    scheme = import_scheme(SAMPLE); original = scheme.raw["project"]["flows"][0]["nodes"][0]["parameters"]["source_path"]["type"]
    out = scheme.export({scheme.manifest()["nodes"][0]["uuid"]: {"source_path": "synthetic"}})
    assert b'"source_path"' in out and original.encode() in out


def test_parser_rejects_unknown_ports_and_multiple_sources_for_one_input():
    scheme = import_scheme(SAMPLE)
    flow = scheme.raw["project"]["flows"][0]
    first = flow["inputSubscriptions"][0]
    first["sourcePortId"] = "missing-port"
    assert any(item["code"] == "PORT_NOT_FOUND" for item in scheme.validate())

    scheme = import_scheme(SAMPLE)
    flow = scheme.raw["project"]["flows"][0]
    flow["inputSubscriptions"].append(dict(flow["inputSubscriptions"][0]))
    assert any(item["code"] == "MULTIPLE_INPUT_SOURCES" for item in scheme.validate())


def test_manifest_blocks_duplicate_object_uuids_and_nonfinite_export_values():
    scheme = import_scheme(SAMPLE)
    events = scheme.project["communicationSendEvents"]
    events[1]["id"] = events[0]["id"]
    assert any(item["code"] == "DUPLICATE_UUID" for item in scheme.validate())

    scheme = import_scheme(SAMPLE)
    node = next(node for node in scheme.nodes if any(parameter.get("type") == "floatingPoint" for parameter in node.get("parameters", {}).values()))
    key = next(key for key, parameter in node["parameters"].items() if parameter.get("type") == "floatingPoint")
    node_id = next(item["uuid"] for item in scheme.manifest()["nodes"] if item["sourceId"] == node["id"])
    with pytest.raises(SchemeError):
        scheme.export({node_id: {key: float("nan")}})


def test_parser_rejects_dangling_device_event_and_queue_flow_references():
    scheme = import_scheme(SAMPLE)
    scheme.project["communicationReceiveEvents"][0]["deviceId"] = "00000000-0000-4000-8000-000000000000"
    scheme.project["dataQueues"][0]["triggerFlowIds"][0] = "00000000-0000-4000-8000-000000000000"
    codes = {item["code"] for item in scheme.validate()}
    assert {"DANGLING_DEVICE_REFERENCE", "DANGLING_FLOW_REFERENCE"} <= codes


def test_unknown_operator_remains_importable_with_warning_diagnostic():
    scheme = import_scheme(SAMPLE)
    scheme.flows[0]["nodes"][0]["operator"]["id"] = "vendor.unknown-op"
    diagnostics = scheme.validate()
    assert any(item["code"] == "UNKNOWN_OPERATOR" and item["severity"] == "warning" for item in diagnostics)
    assert not any(item["severity"] == "error" for item in diagnostics)


def test_parser_rejects_unsupported_tcp_trigger_fields():
    scheme = import_scheme(SAMPLE)
    scheme.project["communicationTriggers"][0]["parameter"] = "unsupported"
    scheme.project["communicationReceiveEvents"][0]["rules"][0]["op"] = "contains"
    codes = {item["code"] for item in scheme.validate()}
    assert {"UNSUPPORTED_TRIGGER_VALUE", "UNSUPPORTED_RECEIVE_RULE"} <= codes


def test_manifest_disambiguates_all_trigger_labels_and_resolves_uuid_targets():
    scheme = import_scheme(SAMPLE)
    triggers = scheme.manifest()["triggers"]
    assert len(triggers) == 4
    assert all(item["name"].startswith("事件触发 · ") for item in triggers)
    target_flow_id = str(scheme.flows[0]["id"])
    scheme.project["communicationTriggers"][0]["targetId"] = target_flow_id.upper()
    trigger = scheme.manifest()["triggers"][0]
    assert trigger["targetFlowIds"] == [target_flow_id]


def test_manifest_disambiguates_duplicate_send_event_labels() -> None:
    scheme = import_scheme(SAMPLE)
    send_events = scheme.project["communicationSendEvents"]
    send_events[2]["name"] = send_events[1]["name"]
    manifest_events = scheme.manifest()["sendEvents"]
    labels = [event["name"] for event in manifest_events]
    assert len(labels) == len(set(labels))
    assert all(event["name"].endswith(f"· {event['uuid'][:8]}") for event in manifest_events if event["sourceId"] in {send_events[1]["id"], send_events[2]["id"]})


def test_parser_rejects_node_uuid_duplicates_across_flows() -> None:
    scheme = import_scheme(SAMPLE)
    scheme.flows[1]["nodes"][0]["id"] = scheme.flows[0]["nodes"][0]["id"]
    assert any(item["code"] == "DUPLICATE_UUID" for item in scheme.validate())


@pytest.mark.parametrize(
    ("collection", "index", "name"),
    [
        ("dataQueues", 1, "queue"),
        ("globalVariables", 1, "global"),
        ("communicationDevices", 0, "device"),
        ("communicationReceiveEvents", 1, "receive"),
        ("communicationTriggers", 1, "trigger"),
    ],
)
def test_parser_rejects_duplicate_named_references(collection, index, name) -> None:
    scheme = import_scheme(SAMPLE)
    items = scheme.project[collection]
    if collection == "communicationDevices":
        duplicate = dict(items[0])
        duplicate["id"] = str(uuid4())
        items.append(duplicate)
    elif collection == "communicationTriggers":
        items[0]["name"] = "duplicate trigger"
        items[index]["name"] = "duplicate trigger"
    else:
        items[index]["name"] = items[0]["name"]
    assert any(item["code"] == "DUPLICATE_NAME" for item in scheme.validate())


def test_parser_rejects_multicolumn_queue_and_dangling_send_device() -> None:
    scheme = import_scheme(SAMPLE)
    scheme.project["dataQueues"][0]["columns"].append({"name": "extra", "type": "string"})
    scheme.project["communicationSendEvents"][0]["deviceId"] = "00000000-0000-4000-8000-000000000000"
    codes = {item["code"] for item in scheme.validate()}
    assert {"QUEUE_MULTICOLUMN", "DANGLING_DEVICE_REFERENCE"} <= codes


def test_parser_rejects_dangling_trigger_event_target_and_queue_flow_references() -> None:
    scheme = import_scheme(SAMPLE)
    scheme.project["communicationTriggers"][0]["eventId"] = "00000000-0000-4000-8000-000000000000"
    scheme.project["communicationTriggers"][0]["targetId"] = "missing-flow"
    scheme.project["dataQueues"][0]["triggerFlowIds"][0] = "00000000-0000-4000-8000-000000000001"
    codes = {item["code"] for item in scheme.validate()}
    assert {"DANGLING_EVENT_REFERENCE", "DANGLING_FLOW_REFERENCE"} <= codes


@pytest.mark.parametrize(
    ("operator_id", "parameter", "value", "code"),
    [
        ("indusmind.receive-data", "data_queue", "missing-queue", "DANGLING_QUEUE_REFERENCE"),
        ("indusmind.receive-data", "outputs", "out0#missing-global", "DANGLING_GLOBAL_REFERENCE"),
        ("indusmind.send-data", "communication_device", "missing-device", "DANGLING_DEVICE_REFERENCE"),
        ("indusmind.send-data", "data_queue", "missing-queue", "DANGLING_QUEUE_REFERENCE"),
        ("indusmind.send-data", "global_variable", "missing-global", "DANGLING_GLOBAL_REFERENCE"),
    ],
)
def test_parser_rejects_operator_parameters_with_dangling_references(operator_id, parameter, value, code) -> None:
    scheme = import_scheme(SAMPLE)
    node = next(item for item in scheme.nodes if item.get("operator", {}).get("id") == operator_id and parameter in item.get("parameters", {}))
    node["parameters"][parameter]["value"] = value
    if operator_id == "indusmind.receive-data" and parameter == "outputs":
        node["parameters"]["source"]["value"] = "global-variable"
    if operator_id == "indusmind.send-data":
        output_type = {"communication_device": "communication-device", "data_queue": "data-queue", "global_variable": "global-variable"}[parameter]
        node["parameters"]["output_type"]["value"] = output_type
    assert any(item["code"] == code for item in scheme.validate())


def test_parser_rejects_receive_data_unknown_communication_device() -> None:
    scheme = import_scheme(SAMPLE)
    node = next(item for item in scheme.nodes if item.get("operator", {}).get("id") == "indusmind.receive-data")
    node["parameters"]["source"]["value"] = "communication-device"
    node["parameters"]["communication_device"]["value"] = "missing-device"
    assert any(item["code"] == "DANGLING_DEVICE_REFERENCE" for item in scheme.validate())


@pytest.mark.parametrize("parameter_type", ["unsignedInteger", "floatingPoint"])
def test_export_rejects_bool_for_numeric_parameter_types(parameter_type: str) -> None:
    scheme = import_scheme(SAMPLE)
    selected_node = next(
        node for node in scheme.nodes if any(param.get("type") == parameter_type for param in node.get("parameters", {}).values())
    )
    selected_key = next(key for key, param in selected_node["parameters"].items() if param.get("type") == parameter_type)
    selected_uuid = next(item["uuid"] for item in scheme.manifest()["nodes"] if item["sourceId"] == selected_node["id"])
    with pytest.raises(SchemeError, match="boolean cannot be exported"):
        scheme.export({selected_uuid: {selected_key: True}})


def test_manifest_parameter_contract_defaults_and_canonical_region_ports() -> None:
    manifest = import_scheme(SAMPLE).manifest()
    nodes = {node["operatorId"]: node for node in manifest["nodes"]}
    connected_nodes = [node for node in manifest["nodes"] if node["operatorId"] == "indusmind.connected-components"]
    connected = next(node for node in connected_nodes if any(parameter["key"] == "min_area" and parameter["current"] == 45000 for parameter in node["parameters"]))
    connectivity = next(parameter for parameter in connected["parameters"] if parameter["key"] == "connectivity")
    assert connectivity["type"] == "integer" and connectivity["rawType"] == "string"
    assert connectivity["rawValue"] == "8" and connectivity["default"] == 8 and connectivity["current"] == 8
    assert connectivity["enum"] == [4, 8] and connectivity["applies"] == "next-run"
    area = next(parameter for parameter in connected["parameters"] if parameter["key"] == "min_area")
    assert area["default"] == 0 and area["current"] == 45000
    array_separator = next(parameter for parameter in nodes["indusmind.format-text"]["parameters"] if parameter["key"] == "array_separator")
    assert array_separator["type"] == "integer" and array_separator["default"] == 0 and array_separator["enum"] == [0, 1]
    source_path = next(parameter for parameter in nodes["indusmind.image-load"]["parameters"] if parameter["key"] == "source_path")
    assert source_path["default"] == "" and source_path["applies"] == "read-only" and source_path["writable"] is False and source_path["previewable"] is False
    assert all(parameter["applies"] in {"next-run", "idle-only", "read-only"} for node in manifest["nodes"] for parameter in node["parameters"])
    assert {port["portId"] for port in connected["outputPorts"]} >= {"region_count", "regions"}
    assert {port["portId"] for port in nodes["indusmind.select-shape"]["outputPorts"]} >= {"region_count", "selected_regions"}
    assert {port["portId"] for port in nodes["indusmind.region-display"]["outputPorts"]} >= {"overlays", "regions"}
