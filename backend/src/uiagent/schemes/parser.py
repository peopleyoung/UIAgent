from __future__ import annotations

import hashlib
import json
import math
import uuid
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from ..engine.operators import registry

MAX_BYTES = 10 * 1024 * 1024
SUPPORTED_SCHEMA = 6
UUID_NAMESPACE = uuid.UUID("2f8987a1-ef20-5eb8-b486-5f82c3df7f05")

_PARAMETER_DEFAULTS: dict[tuple[str, str], Any] = {
    ("indusmind.image-load", "source_mode"): "image_folder",
    ("indusmind.image-load", "source_path"): "",
    ("indusmind.image-load", "source_loop"): True,
    ("indusmind.binarization", "method"): "otsu",
    ("indusmind.binarization", "threshold"): 128,
    ("indusmind.binarization", "invert"): False,
    ("indusmind.binarization", "block_size"): 11,
    ("indusmind.binarization", "offset"): 2,
    ("indusmind.connected-components", "connectivity"): 8,
    ("indusmind.connected-components", "keep"): "all",
    ("indusmind.connected-components", "min_area"): 0,
    ("indusmind.connected-components", "max_area"): 4_294_967_295,
    ("indusmind.select-shape", "feature"): "area",
    ("indusmind.select-shape", "min"): 0,
    ("indusmind.select-shape", "max"): 1e12,
    ("indusmind.select-shape", "connectivity"): 8,
    ("indusmind.select-shape", "color_seed"): 0,
    ("indusmind.region-display", "feature"): "area",
    ("indusmind.region-display", "text_anchor"): "centroid",
    ("indusmind.region-display", "text_color"): "0,255,0",
    ("indusmind.condition-check", "conditions"): "integer1,0,0\n",
    ("indusmind.condition-check", "mode"): "all",
    ("indusmind.format-text", "items"): "<text1>",
    ("indusmind.format-text", "separator"): ";",
    ("indusmind.format-text", "element_separator"): ",",
    ("indusmind.format-text", "array_separator"): 0,
    ("indusmind.format-text", "end_type"): "none",
    ("indusmind.format-text", "hex_output"): False,
    ("indusmind.string-compare", "expected"): "",
    ("indusmind.string-compare", "ignore_case"): True,
    ("indusmind.string-compare", "mode"): "all-equal",
    ("indusmind.logic-operation", "operation"): "and",
    ("indusmind.value-convert", "target_type"): "int",
    ("indusmind.value-convert", "decimals"): 6,
    ("indusmind.value-convert", "hex_prefix"): False,
    ("indusmind.variable-calculation", "expression"): "0",
    ("indusmind.variable-calculation", "output_type"): "int",
    ("indusmind.variable-calculation", "initialize"): False,
    ("indusmind.variable-calculation", "initial_value"): "0",
    ("indusmind.variable-calculation", "name"): "",
    ("indusmind.receive-data", "communication_device"): "",
    ("indusmind.receive-data", "data_queue"): "",
    ("indusmind.receive-data", "global_variable"): "",
    ("indusmind.receive-data", "key"): "",
    ("indusmind.receive-data", "outputs"): "out0#0",
    ("indusmind.receive-data", "row_num"): 1,
    ("indusmind.receive-data", "source"): "data-queue",
    ("indusmind.receive-data", "split_info"): ",",
    ("indusmind.send-data", "communication_device"): "",
    ("indusmind.send-data", "data_queue"): "",
    ("indusmind.send-data", "end_enable"): False,
    ("indusmind.send-data", "end_info"): "",
    ("indusmind.send-data", "function_code"): 4,
    ("indusmind.send-data", "global_variable"): "",
    ("indusmind.send-data", "hex_send"): False,
    ("indusmind.send-data", "hex_to_hex_send"): False,
    ("indusmind.send-data", "key"): "",
    ("indusmind.send-data", "mapping"): "",
    ("indusmind.send-data", "output_type"): "communication-device",
    ("indusmind.send-data", "send_event_id"): 0,
    ("indusmind.send-data", "send_event_rule"): "",
    ("indusmind.send-data", "split_enable"): False,
    ("indusmind.send-data", "split_info"): ",",
    ("indusmind.send-data", "vision_device_type"): 0,
}

_DECORATION_DEFAULTS: dict[str, Any] = {
    "font_size": 16,
    "ng_color": "255,0,0",
    "ok_color": "102,255,0",
    "opacity": 1,
    "result_text": "",
    "text_x": 0,
    "text_y": 0,
}
_INTEGER_STRING_PARAMETERS = {"connectivity", "array_separator"}
_IDLE_ONLY_PARAMETERS = {
    "source_mode", "source_path", "target_type", "decimals", "hex_prefix",
    "expression", "output_type", "initialize", "initial_value", "name",
}


def _fallback_default(raw_type: str) -> Any:
    return {"unsignedInteger": 0, "floatingPoint": 0.0, "boolean": False, "string": ""}.get(raw_type, "")


def _contract_default(operator_id: str, key: str, raw_type: str) -> Any:
    if (operator_id, key) in _PARAMETER_DEFAULTS:
        return _PARAMETER_DEFAULTS[(operator_id, key)]
    if key in _DECORATION_DEFAULTS:
        return _DECORATION_DEFAULTS[key]
    if key in {"draw_bounding_rect", "draw_centroid", "draw_contour", "draw_convex_hull", "draw_fit_ellipse", "draw_min_circle", "draw_rotated_rect"}:
        return False
    return _fallback_default(raw_type)


def _parameter_bounds(key: str) -> dict[str, Any]:
    bounds: dict[str, tuple[int | float, int | float, int | float | None]] = {
        "threshold": (0, 65535, 1), "block_size": (3, 255, 2), "offset": (-255, 255, 1),
        "connectivity": (4, 8, None), "min_area": (0, 4_294_967_295, 1),
        "max_area": (0, 4_294_967_295, 1), "min": (0, 1e12, None), "max": (0, 1e12, None),
        "color_seed": (0, 4_294_967_295, 1), "decimals": (0, 12, 1), "row_num": (1, 256, 1),
        "font_size": (6, 512, 1), "opacity": (0, 1, 0.01),
        "text_x": (-100000, 100000, 1), "text_y": (-100000, 100000, 1),
    }
    if key not in bounds:
        return {}
    minimum, maximum, step = bounds[key]
    result: dict[str, Any] = {"minimum": minimum, "maximum": maximum}
    if step is not None:
        result["step"] = step
    return result


def _parameter_enum(operator_id: str, key: str) -> list[Any] | None:
    enums: dict[tuple[str, str], list[Any]] = {
        ("indusmind.binarization", "method"): ["fixed", "otsu", "adaptive_mean", "adaptive_gaussian"],
        ("indusmind.connected-components", "connectivity"): [4, 8],
        ("indusmind.connected-components", "keep"): ["all", "largest"],
        ("indusmind.select-shape", "feature"): ["area"],
        ("indusmind.select-shape", "connectivity"): [4, 8],
        ("indusmind.region-display", "feature"): ["area"],
        ("indusmind.region-display", "text_anchor"): ["centroid", "absolute"],
        ("indusmind.condition-check", "mode"): ["all", "any"],
        ("indusmind.format-text", "array_separator"): [0, 1],
        ("indusmind.format-text", "end_type"): ["none", "cr", "lf", "crlf"],
        ("indusmind.string-compare", "mode"): ["all-equal", "any-equal"],
        ("indusmind.logic-operation", "operation"): ["and", "or", "xor", "not"],
        ("indusmind.value-convert", "target_type"): ["int", "float", "bool", "string"],
        ("indusmind.variable-calculation", "output_type"): ["int", "float", "bool"],
        ("indusmind.receive-data", "source"): ["communication-device", "data-queue", "global-variable"],
        ("indusmind.send-data", "output_type"): ["communication-device", "data-queue", "global-variable"],
    }
    if key == "source_mode" and operator_id == "indusmind.image-load":
        return ["image_folder", "image_file"]
    if key in {"draw_bounding_rect", "draw_centroid", "draw_contour", "draw_convex_hull", "draw_fit_ellipse", "draw_min_circle", "draw_rotated_rect", "source_loop", "invert", "ignore_case", "hex_prefix", "hex_output", "initialize", "hex_send", "hex_to_hex_send", "end_enable", "split_enable"}:
        return [False, True]
    return enums.get((operator_id, key))


class SchemeError(ValueError): pass


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result: raise SchemeError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _depth(value: Any, level: int = 0) -> None:
    if level > 64: raise SchemeError("JSON nesting exceeds 64")
    if isinstance(value, dict):
        for child in value.values(): _depth(child, level + 1)
    elif isinstance(value, list):
        for child in value: _depth(child, level + 1)


def _uuid(value: object, pointer: str) -> str:
    try: return str(uuid.UUID(str(value))).lower()
    except (ValueError, AttributeError, TypeError) as exc: raise SchemeError(f"invalid UUID at {pointer}") from exc


def _parameter_text(parameters: dict[str, Any], name: str, default: str = "") -> str:
    raw_value = parameters.get(name, default)
    if isinstance(raw_value, dict):
        raw_value = raw_value.get("value", default)
    return str(raw_value)


@dataclass(slots=True)
class Scheme:
    raw: dict[str, Any]
    source_bytes: bytes
    diagnostics: list[dict[str, str]] = field(default_factory=list)
    manifest_revision: int = 1

    @property
    def project(self) -> dict[str, Any]:
        return cast(dict[str, Any], self.raw["project"])
    @property
    def scheme_id(self) -> str:
        return _uuid(self.project["id"], "/project/id")
    @property
    def source_sha256(self) -> str:
        return hashlib.sha256(self.source_bytes).hexdigest()
    @property
    def flows(self) -> list[dict[str, Any]]:
        return cast(list[dict[str, Any]], self.project.get("flows", []))
    @property
    def nodes(self) -> list[dict[str, Any]]:
        return [n for f in self.flows for n in f.get("nodes", [])]

    def counts(self) -> dict[str, int]:
        p = self.project
        return {"flows": len(self.flows), "nodes": len(self.nodes), "executionConnections": sum(len(f.get("executionConnections", [])) for f in self.flows), "inputSubscriptions": sum(len(f.get("inputSubscriptions", [])) for f in self.flows), "dataQueues": len(p.get("dataQueues", [])), "globalVariables": len(p.get("globalVariables", [])), "communicationDevices": len(p.get("communicationDevices", [])), "receiveEvents": len(p.get("communicationReceiveEvents", [])), "sendEvents": len(p.get("communicationSendEvents", [])), "triggers": len(p.get("communicationTriggers", [])), "parameters": sum(len(n.get("parameters", {})) for n in self.nodes), "uniqueKeys": len({key for n in self.nodes for key in n.get("parameters", {})})}

    def validate(self) -> list[dict[str, str]]:
        errors = list(self.diagnostics)
        queue_references = {
            reference
            for item in self.project.get("dataQueues", [])
            for reference in (str(item.get("id", "")), str(item.get("name", "")))
            if reference
        }
        global_names = {str(item.get("name", "")) for item in self.project.get("globalVariables", [])}
        device_references = {
            reference
            for item in self.project.get("communicationDevices", [])
            for reference in (str(item.get("id", "")), str(item.get("name", "")))
            if reference
        }
        flow_ids = set()
        flow_names: set[str] = set()
        global_node_ids: set[str] = set()
        object_uuids: set[str] = set()
        for collection_name in ("communicationDevices", "communicationReceiveEvents", "communicationSendEvents", "communicationTriggers"):
            for index, item in enumerate(self.project.get(collection_name, [])):
                identifier = _uuid(item.get("id"), f"/project/{collection_name}/{index}/id")
                if identifier in object_uuids:
                    errors.append({"code": "DUPLICATE_UUID", "severity": "error", "sourcePointer": f"/project/{collection_name}/{index}/id", "message": "duplicate object UUID"})
                object_uuids.add(identifier)
        for collection_name in ("dataQueues", "globalVariables", "communicationDevices", "communicationReceiveEvents", "communicationTriggers"):
            seen_names: set[str] = set()
            for index, item in enumerate(self.project.get(collection_name, [])):
                name = str(item.get("name", ""))
                if name and name in seen_names and not (collection_name == "communicationTriggers" and name == "事件触发"):
                    errors.append({"code": "DUPLICATE_NAME", "severity": "error", "sourcePointer": f"/project/{collection_name}/{index}", "message": f"duplicate name {name}"})
                seen_names.add(name)
            if collection_name == "dataQueues":
                queue_ids: set[str] = set()
                for index, item in enumerate(self.project.get(collection_name, [])):
                    queue_id = str(item.get("id", ""))
                    if not queue_id or queue_id in queue_ids:
                        errors.append({"code": "DUPLICATE_ID", "severity": "error", "sourcePointer": f"/project/{collection_name}/{index}/id", "message": "queue source ids must be non-empty and unique"})
                    queue_ids.add(queue_id)
                    if len(item.get("columns", [])) != 1:
                        errors.append({"code": "QUEUE_MULTICOLUMN", "severity": "error", "sourcePointer": f"/project/{collection_name}/{index}", "message": "M1 supports exactly one queue column"})
        for fi, flow in enumerate(self.flows):
            pointer = f"/project/flows/{fi}"
            fid = _uuid(flow.get("id"), pointer + "/id")
            if fid in flow_ids or fid in object_uuids: errors.append({"code": "DUPLICATE_UUID", "severity": "error", "sourcePointer": pointer, "message": "duplicate flow UUID"})
            flow_ids.add(fid)
            object_uuids.add(fid)
            flow_name = str(flow.get("name", ""))
            if flow_name in flow_names:
                errors.append({"code": "DUPLICATE_NAME", "severity": "error", "sourcePointer": pointer + "/name", "message": f"duplicate flow name {flow_name}"})
            flow_names.add(flow_name)
            node_ids = [_uuid(n.get("id"), f"{pointer}/nodes/{i}/id") for i, n in enumerate(flow.get("nodes", []))]
            if len(node_ids) != len(set(node_ids)): errors.append({"code": "DUPLICATE_UUID", "severity": "error", "sourcePointer": pointer + "/nodes", "message": "duplicate node UUID"})
            for node_id in node_ids:
                if node_id in global_node_ids or node_id in object_uuids:
                    errors.append({"code": "DUPLICATE_UUID", "severity": "error", "sourcePointer": pointer + "/nodes", "message": "node UUID must be unique across flows"})
                global_node_ids.add(node_id)
                object_uuids.add(node_id)
            node_id_set = set(node_ids)
            for ni, node in enumerate(flow.get("nodes", [])):
                op = node.get("operator", {}); oid, version = op.get("id"), op.get("contractVersion")
                if not registry.supported(str(oid), int(version)):
                    errors.append({"code": "UNKNOWN_OPERATOR", "severity": "warning", "sourcePointer": f"{pointer}/nodes/{ni}", "message": f"unsupported operator {oid}@{version}"})
                    continue
                if oid not in {"indusmind.receive-data", "indusmind.send-data"}:
                    continue
                parameters = node.get("parameters", {})
                source_pointer = f"{pointer}/nodes/{ni}/parameters"
                if oid == "indusmind.receive-data":
                    source = _parameter_text(parameters, "source", "data-queue")
                    queue_name = _parameter_text(parameters, "data_queue")
                    if source == "data-queue" and queue_name and queue_name not in queue_references:
                        errors.append({"code": "DANGLING_QUEUE_REFERENCE", "severity": "error", "sourcePointer": source_pointer + "/data_queue", "message": "receive-data references an unknown queue"})
                    if source == "communication-device":
                        device = _parameter_text(parameters, "communication_device")
                        if device and device not in device_references:
                            errors.append({"code": "DANGLING_DEVICE_REFERENCE", "severity": "error", "sourcePointer": source_pointer + "/communication_device", "message": "receive-data references an unknown communication device"})
                    if source == "global-variable":
                        for mapping in _parameter_text(parameters, "outputs", "out0#0").split(";"):
                            _, separator, variable_name = mapping.partition("#")
                            variable_name = variable_name if separator else mapping
                            if variable_name and variable_name not in global_names:
                                errors.append({"code": "DANGLING_GLOBAL_REFERENCE", "severity": "error", "sourcePointer": source_pointer + "/outputs", "message": f"receive-data references an unknown global variable {variable_name}"})
                else:
                    output_type = _parameter_text(parameters, "output_type", "communication-device")
                    reference_parameter, references, reference_code = {
                        "communication-device": ("communication_device", device_references, "DANGLING_DEVICE_REFERENCE"),
                        "data-queue": ("data_queue", queue_references, "DANGLING_QUEUE_REFERENCE"),
                        "global-variable": ("global_variable", global_names, "DANGLING_GLOBAL_REFERENCE"),
                    }.get(output_type, ("", set(), ""))
                    reference = _parameter_text(parameters, reference_parameter) if reference_parameter else ""
                    if reference and reference not in references:
                        errors.append({"code": reference_code, "severity": "error", "sourcePointer": source_pointer + f"/{reference_parameter}", "message": f"send-data references an unknown {output_type}"})
            edges = []
            for ei, edge in enumerate(flow.get("executionConnections", [])):
                src, dst = edge.get("sourceNodeId"), edge.get("targetNodeId")
                if src not in node_id_set or dst not in node_id_set: errors.append({"code": "DANGLING_EDGE", "severity": "error", "sourcePointer": f"{pointer}/executionConnections/{ei}", "message": "edge references a node outside this flow"})
                else: edges.append((src, dst))
            seen_target_ports: set[tuple[str, str]] = set()
            for si, sub in enumerate(flow.get("inputSubscriptions", [])):
                if sub.get("sourceNodeId") not in node_id_set or sub.get("targetNodeId") not in node_id_set: errors.append({"code": "DANGLING_SUBSCRIPTION", "severity": "error", "sourcePointer": f"{pointer}/inputSubscriptions/{si}", "message": "subscription references a node outside this flow"})
                else:
                    source_node = next(n for n in flow.get("nodes", []) if n.get("id") == sub["sourceNodeId"]); target_node = next(n for n in flow.get("nodes", []) if n.get("id") == sub["targetNodeId"])
                    source_operator = source_node.get("operator", {})
                    target_operator = target_node.get("operator", {})
                    if not registry.supported(str(source_operator.get("id")), int(source_operator.get("contractVersion", 0))) or not registry.supported(str(target_operator.get("id")), int(target_operator.get("contractVersion", 0))):
                        edges.append((sub["sourceNodeId"], sub["targetNodeId"]))
                        continue
                    source_ports = {port["portId"]: port["valueType"] for port in _ports(source_node["operator"]["id"], source_node)[1]}; target_ports = {port["portId"]: port["valueType"] for port in _ports(target_node["operator"]["id"], target_node)[0]}
                    source_port_id = str(sub.get("sourcePortId", ""))
                    target_port_id = str(sub.get("targetPortId", ""))
                    if source_port_id not in source_ports or target_port_id not in target_ports:
                        errors.append({"code": "PORT_NOT_FOUND", "severity": "error", "sourcePointer": f"{pointer}/inputSubscriptions/{si}", "message": "subscription references an unknown port"})
                        continue
                    target_key = (str(sub["targetNodeId"]), target_port_id)
                    if target_key in seen_target_ports:
                        errors.append({"code": "MULTIPLE_INPUT_SOURCES", "severity": "error", "sourcePointer": f"{pointer}/inputSubscriptions/{si}", "message": "an input port must have exactly one source"})
                    seen_target_ports.add(target_key)
                    src_type, dst_type = source_ports[source_port_id], target_ports[target_port_id]
                    allowed_adapter = (
                        source_node["operator"]["id"], source_port_id, target_node["operator"]["id"], target_port_id
                    ) in {
                        ("indusmind.connected-components", "image", "indusmind.select-shape", "regions"),
                        ("indusmind.condition-check", "ok_ng", "indusmind.format-text", "text1"),
                    }
                    if src_type not in {"unknown", "object"} and dst_type not in {"unknown", "object"} and src_type != dst_type and not allowed_adapter: errors.append({"code": "PORT_TYPE_MISMATCH", "severity": "error", "sourcePointer": f"{pointer}/inputSubscriptions/{si}", "message": f"{src_type} cannot connect to {dst_type}"})
                    edges.append((sub["sourceNodeId"], sub["targetNodeId"]))
            indegree = {node: 0 for node in node_id_set}; outgoing: dict[str, list[str]] = {node: [] for node in node_id_set}
            for src, dst in set(edges): indegree[dst] += 1; outgoing[src].append(dst)
            queue = [node for node, degree in indegree.items() if degree == 0]; visited = 0
            while queue:
                node = queue.pop(); visited += 1
                for dst in outgoing[node]:
                    indegree[dst] -= 1
                    if indegree[dst] == 0: queue.append(dst)
            if visited != len(node_ids): errors.append({"code": "CYCLE", "severity": "error", "sourcePointer": pointer, "message": "execution graph contains a cycle"})
        device_ids = {_uuid(item.get("id"), "/project/communicationDevices/id") for item in self.project.get("communicationDevices", [])}
        receive_event_ids = {_uuid(item.get("id"), "/project/communicationReceiveEvents/id") for item in self.project.get("communicationReceiveEvents", [])}
        for collection_name in ("communicationReceiveEvents", "communicationSendEvents"):
            for index, item in enumerate(self.project.get(collection_name, [])):
                try:
                    device_id = _uuid(item.get("deviceId"), f"/project/{collection_name}/{index}/deviceId")
                except SchemeError:
                    device_id = ""
                if device_id not in device_ids:
                    errors.append({"code": "DANGLING_DEVICE_REFERENCE", "severity": "error", "sourcePointer": f"/project/{collection_name}/{index}/deviceId", "message": "communication event references an unknown device"})
        for index, event in enumerate(self.project.get("communicationReceiveEvents", [])):
            fields = event.get("fields", [])
            field_names: set[str] = set()
            for field_index, field_spec in enumerate(fields):
                field_name = str(field_spec.get("name", ""))
                if not field_name or field_name in field_names:
                    errors.append({"code": "DUPLICATE_FIELD_NAME", "severity": "error", "sourcePointer": f"/project/communicationReceiveEvents/{index}/fields/{field_index}", "message": "receive field names must be non-empty and unique"})
                field_names.add(field_name)
                start, length = field_spec.get("start", 0), field_spec.get("length", 0)
                if isinstance(start, bool) or not isinstance(start, int) or isinstance(length, bool) or not isinstance(length, int) or start != 0 or length != 0:
                    errors.append({"code": "UNSUPPORTED_FIELD_SLICE", "severity": "error", "sourcePointer": f"/project/communicationReceiveEvents/{index}/fields/{field_index}", "message": "only start=0 and length=0 field slices are supported"})
            if not str(event.get("separator", ",")):
                errors.append({"code": "INVALID_SEPARATOR", "severity": "error", "sourcePointer": f"/project/communicationReceiveEvents/{index}/separator", "message": "receive event separator must not be empty"})
            for rule_index, rule in enumerate(event.get("rules", [])):
                if rule.get("op") != "equal" or str(rule.get("field", "")) not in field_names:
                    errors.append({"code": "UNSUPPORTED_RECEIVE_RULE", "severity": "error", "sourcePointer": f"/project/communicationReceiveEvents/{index}/rules/{rule_index}", "message": "receive rules require a known field and op=equal"})
        for index, data_queue in enumerate(self.project.get("dataQueues", [])):
            seen_flow_ids: set[str] = set()
            for flow_index, raw_flow_id in enumerate(data_queue.get("triggerFlowIds", [])):
                try:
                    flow_id = _uuid(raw_flow_id, f"/project/dataQueues/{index}/triggerFlowIds/{flow_index}")
                except SchemeError:
                    flow_id = ""
                if flow_id not in flow_ids:
                    errors.append({"code": "DANGLING_FLOW_REFERENCE", "severity": "error", "sourcePointer": f"/project/dataQueues/{index}/triggerFlowIds/{flow_index}", "message": "queue references an unknown flow"})
                if flow_id in seen_flow_ids:
                    errors.append({"code": "DUPLICATE_FLOW_REFERENCE", "severity": "error", "sourcePointer": f"/project/dataQueues/{index}/triggerFlowIds/{flow_index}", "message": "queue flow references must be unique"})
                seen_flow_ids.add(flow_id)
        for index, trigger in enumerate(self.project.get("communicationTriggers", [])):
            try:
                event_id = _uuid(trigger.get("eventId"), f"/project/communicationTriggers/{index}/eventId")
            except SchemeError:
                event_id = ""
            if event_id not in receive_event_ids:
                errors.append({"code": "DANGLING_EVENT_REFERENCE", "severity": "error", "sourcePointer": f"/project/communicationTriggers/{index}/eventId", "message": "trigger references an unknown receive event"})
            target_id = str(trigger.get("targetId", ""))
            if target_id and target_id not in flow_names:
                try:
                    target_uuid = _uuid(target_id, f"/project/communicationTriggers/{index}/targetId")
                except SchemeError:
                    target_uuid = ""
                if target_uuid not in flow_ids:
                    errors.append({"code": "DANGLING_FLOW_REFERENCE", "severity": "error", "sourcePointer": f"/project/communicationTriggers/{index}/targetId", "message": "trigger references an unknown flow"})
            if str(trigger.get("command", "run-flow")) != "run-flow":
                errors.append({"code": "UNSUPPORTED_COMMAND", "severity": "error", "sourcePointer": f"/project/communicationTriggers/{index}/command", "message": "only run-flow commands are supported"})
            if str(trigger.get("kind", "event")) != "event" or trigger.get("action") or trigger.get("parameter"):
                errors.append({"code": "UNSUPPORTED_TRIGGER_VALUE", "severity": "error", "sourcePointer": f"/project/communicationTriggers/{index}", "message": "only event triggers with empty action and parameter are supported"})
            priority = trigger.get("priority", 0)
            if isinstance(priority, bool) or not isinstance(priority, int):
                errors.append({"code": "INVALID_PRIORITY", "severity": "error", "sourcePointer": f"/project/communicationTriggers/{index}/priority", "message": "trigger priority must be an integer"})
        return errors

    def manifest(self) -> dict[str, Any]:
        if any(item.get("severity") == "error" for item in self.validate()):
            raise SchemeError("scheme contains blocking diagnostics")
        p = self.project; flow_meta = []
        aggregate_ids = {flow_id for queue in p.get("dataQueues", []) for flow_id in queue.get("triggerFlowIds", [])}
        queue_uuid = {q["id"]: str(uuid.uuid5(uuid.UUID(self.scheme_id), "queue/" + q["id"])) for q in p.get("dataQueues", [])}
        flow_uuid = {f["name"]: _uuid(f["id"], "/project/flows/id") for f in self.flows}
        for f in self.flows:
            fid = flow_uuid[f["name"]]
            flow_meta.append({"uuid": fid, "sourceId": fid, "name": f["name"], "sourcePointer": f"/project/flows/{self.flows.index(f)}", "nodeIds": [_uuid(n["id"], "") for n in f.get("nodes", [])], "triggerable": True, "role": "aggregate" if f.get("id") in aggregate_ids else "station", "requiredQueueUuids": [queue_uuid[q["id"]] for q in p.get("dataQueues", []) if fid in q.get("triggerFlowIds", []) or f.get("id") in q.get("triggerFlowIds", [])]})
        nodes = []
        for f in self.flows:
            fid = flow_uuid[f["name"]]
            for i, n in enumerate(f.get("nodes", [])):
                nid = _uuid(n["id"], ""); op = n.get("operator", {}); oid, version = str(op.get("id")), int(op.get("contractVersion", 0)); supported = registry.supported(oid, version)
                params = []
                writable_keys = {"method", "threshold", "invert", "block_size", "offset", "connectivity", "keep", "min_area", "max_area", "feature", "min", "max", "color_seed", "draw_bounding_rect", "draw_centroid", "draw_contour", "draw_convex_hull", "draw_fit_ellipse", "draw_min_circle", "draw_rotated_rect", "conditions", "mode", "items", "separator", "element_separator", "array_separator", "end_type", "hex_output", "expected", "ignore_case", "operation", "target_type", "decimals", "expression", "output_type", "source_mode", "source_loop", "source_path"}
                for key, wrapped in n.get("parameters", {}).items():
                    source_pointer = f"/project/flows/{self.flows.index(f)}/nodes/{i}/parameters/{key}"
                    raw_type = str(wrapped.get("type", "string")) if isinstance(wrapped, dict) else "string"
                    has_value = isinstance(wrapped, dict) and "value" in wrapped
                    raw_value = wrapped.get("value") if isinstance(wrapped, dict) else None
                    raw_default = _contract_default(oid, key, raw_type)

                    def normalize_parameter(value: Any, parameter_key: str = key, parameter_type: str = raw_type) -> Any:
                        if parameter_key in _INTEGER_STRING_PARAMETERS:
                            if isinstance(value, bool):
                                raise SchemeError(f"{parameter_key} cannot be boolean")
                            try:
                                normalized_integer = int(str(value).strip())
                            except (TypeError, ValueError) as exc:
                                raise SchemeError(f"{parameter_key} must be an integer") from exc
                            if str(value).strip() not in {str(normalized_integer), f"+{normalized_integer}"}:
                                raise SchemeError(f"{parameter_key} must be an integer")
                            return normalized_integer
                        return self._normalize(parameter_type, value)

                    default = normalize_parameter(raw_default)
                    current = normalize_parameter(raw_value) if has_value else default
                    if not has_value:
                        diagnostic = {"code": "MISSING_PARAMETER_VALUE", "severity": "warning", "sourcePointer": source_pointer, "message": "current value is missing and uses the contract default"}
                        if diagnostic not in self.diagnostics:
                            self.diagnostics.append(diagnostic)
                    known_contract = (oid, key) in _PARAMETER_DEFAULTS or key in _DECORATION_DEFAULTS or key.startswith("draw_")
                    if not known_contract:
                        diagnostic = {"code": "PARAMETER_DEFAULT_UNSPECIFIED", "severity": "warning", "sourcePointer": source_pointer, "message": "no operator contract default is defined for this parameter"}
                        if diagnostic not in self.diagnostics:
                            self.diagnostics.append(diagnostic)
                    writable = key in writable_keys
                    if oid in {"indusmind.receive-data", "indusmind.send-data"}:
                        writable = False
                    applies = "read-only" if not writable else "idle-only" if key in _IDLE_ONLY_PARAMETERS else "next-run"
                    parameter_type = "integer" if key in _INTEGER_STRING_PARAMETERS else {"unsignedInteger": "integer", "floatingPoint": "number"}.get(raw_type, raw_type)
                    parameter: dict[str, Any] = {
                        "key": key,
                        "label": key,
                        "type": parameter_type,
                        "rawType": raw_type,
                        "rawValue": raw_value,
                        "default": default,
                        "current": current,
                        "writable": writable,
                        "previewable": writable and applies == "next-run" and key != "source_path",
                        "applies": applies,
                        "sourcePointer": source_pointer,
                    }
                    parameter.update(_parameter_bounds(key))
                    enum_values = _parameter_enum(oid, key)
                    if enum_values is not None:
                        parameter["enum"] = enum_values
                    if raw_type == "string":
                        parameter["maxLength"] = 4096 if key == "source_path" else 8192
                    params.append(parameter)
                input_ports, output_ports = _ports(oid, n)
                for sub in f.get("inputSubscriptions", []):
                    if sub.get("targetNodeId") == n["id"] and not any(x["portId"] == sub["targetPortId"] for x in input_ports): input_ports.append({"portId": sub["targetPortId"], "valueType": "unknown", "required": True, "nullable": False, "readable": True, "discovery": ["subscription"]})
                nodes.append({"uuid": nid, "sourceId": nid, "name": n.get("customName") or oid, "sourcePointer": f"/project/flows/{self.flows.index(f)}/nodes/{i}", "flowId": fid, "operatorId": oid, "contractVersion": version, "supported": supported, "enabled": n.get("enabled", True), "inputPorts": input_ports, "outputPorts": output_ports, "parameters": params})
        queues = [{"uuid": queue_uuid[q["id"]], "sourceId": q["id"], "name": q["name"], "sourcePointer": f"/project/dataQueues/{i}", "cacheRows": q.get("cacheRows", 256), "imageRows": q.get("imageRows", 10), "columns": [{"name": c["name"], "type": {"string": "string", "int": "integer"}.get(c["type"], c["type"])} for c in q.get("columns", [])], "asyncTrigger": q.get("asyncTrigger", False), "triggerFlowIds": [flow_uuid.get(x, x) for x in q.get("triggerFlowIds", [])]} for i, q in enumerate(p.get("dataQueues", []))]
        globals_ = [{"uuid": str(uuid.uuid5(uuid.UUID(self.scheme_id), "global/" + g["name"])), "sourceId": g["name"], "name": g["name"], "sourcePointer": f"/project/globalVariables/{i}", "valueType": "integer" if g.get("type") == "int" else g.get("type", "string"), "initialValue": self._normalize(g.get("type", "string"), g.get("initialValue")), "resettable": True} for i, g in enumerate(p.get("globalVariables", []))]
        devices = [{"uuid": _uuid(d["id"], ""), "sourceId": d["id"], "name": d["name"], "sourcePointer": f"/project/communicationDevices/{i}", "type": d.get("type", "tcp-server"), "configuredPort": int(d["port"]) if d.get("port") is not None else None, "bindOverrideRequired": True} for i, d in enumerate(p.get("communicationDevices", []))]
        events = [{"uuid": _uuid(e["id"], ""), "sourceId": e["id"], "name": e["name"], "sourcePointer": f"/project/communicationReceiveEvents/{i}", "deviceId": _uuid(e["deviceId"], ""), "triggerIds": [_uuid(t["id"], "") for t in p.get("communicationTriggers", []) if t.get("eventId") == e.get("id")]} for i, e in enumerate(p.get("communicationReceiveEvents", []))]
        send_event_items = p.get("communicationSendEvents", [])
        send_name_counts: dict[str, int] = {}
        for event in send_event_items:
            name = str(event.get("name", ""))
            send_name_counts[name] = send_name_counts.get(name, 0) + 1
        sends = []
        for i, event in enumerate(send_event_items):
            event_uuid = _uuid(event["id"], "")
            name = str(event.get("name", ""))
            label = f"{name} · {event_uuid[:8]}" if send_name_counts[name] > 1 else name
            sends.append(
                {
                    "uuid": event_uuid,
                    "sourceId": event["id"],
                    "name": label,
                    "sourcePointer": f"/project/communicationSendEvents/{i}",
                    "deviceId": _uuid(event["deviceId"], ""),
                }
            )
        event_by_id = {str(event.get("id")): event for event in p.get("communicationReceiveEvents", [])}
        triggers = []
        for i, trigger in enumerate(p.get("communicationTriggers", [])):
            target_id = str(trigger.get("targetId", ""))
            if target_id:
                target_ids = [
                    flow_uuid[flow["name"]]
                    for flow in self.flows
                    if target_id.casefold() in {str(flow.get("name", "")).casefold(), _uuid(flow.get("id"), "").casefold()}
                ]
            else:
                target_ids = [flow["uuid"] for flow in flow_meta if flow["role"] == "station"]
            event = event_by_id.get(str(trigger.get("eventId")), {})
            target_names = [flow["name"] for flow in self.flows if flow_uuid.get(flow.get("name")) in target_ids]
            name = trigger.get("name", "")
            if name == "事件触发":
                name = f"事件触发 · {event.get('name', '')} → {'、'.join(target_names)}"
            triggers.append({"uuid": _uuid(trigger["id"], ""), "sourceId": trigger["id"], "name": name, "sourcePointer": f"/project/communicationTriggers/{i}", "eventId": _uuid(trigger["eventId"], ""), "targetFlowIds": target_ids, "priority": trigger.get("priority", 0), "command": trigger.get("command", "run-flow")})
        return {"schemaVersion": "1.0", "schemeId": self.scheme_id, "sourceSchemaVersion": 6, "sourceSha256": self.source_sha256, "schemeRevision": 1, "manifestRevision": self.manifest_revision, "flows": flow_meta, "nodes": nodes, "queues": queues, "globalVariables": globals_, "communicationDevices": devices, "receiveEvents": events, "sendEvents": sends, "triggers": triggers, "diagnostics": self.validate()}

    @staticmethod
    def _normalize(raw_type: str, value: Any) -> Any:
        if raw_type == "unsignedInteger":
            if isinstance(value, bool):
                raise SchemeError("boolean cannot be used as an integer")
            out: int | float = int(value)
            if out < 0: raise SchemeError("unsigned integer must be non-negative")
            return out
        if raw_type == "floatingPoint":
            if isinstance(value, bool):
                raise SchemeError("boolean cannot be used as a floating point")
            out = float(value)
            if not math.isfinite(out):
                raise SchemeError("floating point value must be finite")
            return out
        if raw_type == "boolean":
            if not isinstance(value, bool): raise SchemeError("boolean parameter must be boolean")
            return value
        return value

    def export(self, updates: dict[str, dict[str, Any]] | None = None) -> bytes:
        raw = deepcopy(self.raw)
        by_id = {n["uuid"]: n for n in self.manifest()["nodes"]}
        for node_id, values in (updates or {}).items():
            meta = by_id.get(node_id)
            if not meta: raise SchemeError(f"unknown node UUID {node_id}")
            node = next(n for f in raw["project"]["flows"] for n in f.get("nodes", []) if str(uuid.UUID(n["id"])) == node_id)
            for key, value in values.items():
                if key not in node.get("parameters", {}): raise SchemeError(f"unknown parameter {key}")
                raw_type = node["parameters"][key].get("type")
                if raw_type in {"unsignedInteger", "floatingPoint"} and isinstance(value, bool):
                    raise SchemeError(f"boolean cannot be exported as {raw_type}")
                if raw_type in {"unsignedInteger", "floatingPoint", "boolean"}:
                    value = self._normalize(str(raw_type), value)
                node["parameters"][key]["value"] = str(value) if node["parameters"][key].get("type") in {"unsignedInteger", "string"} and not isinstance(value, bool) else value
        return json.dumps(raw, ensure_ascii=False, indent=2).encode("utf-8")


def _ports(operator_id: str, node: dict[str, Any] | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    image = {"portId": "image", "valueType": "image", "required": True, "nullable": False, "readable": True, "discovery": ["contract"]}
    def port(port_id: str, value_type: str) -> dict[str, Any]:
        return {"portId": port_id, "valueType": value_type, "required": False, "nullable": True, "readable": True, "discovery": ["contract"]}

    table = {
        "indusmind.image-load": ([], [{**image, "required": False}, {"portId": "source", "valueType": "string", "required": False, "nullable": True, "readable": True, "discovery": ["contract"]}]),
        "indusmind.to-gray": ([image], [image]), "indusmind.binarization": ([image], [image, {"portId": "threshold_used", "valueType": "number", "required": True, "nullable": False, "readable": True, "discovery": ["contract"]}]),
        "indusmind.connected-components": ([image], [image, {"portId": "regions", "valueType": "regions", "required": True, "nullable": False, "readable": True, "discovery": ["contract"]}, {"portId": "region_count", "valueType": "integer", "required": True, "nullable": False, "readable": True, "discovery": ["contract"]}]),
        "indusmind.select-shape": ([{**image, "portId": "regions", "valueType": "regions"}], [{"portId": "selected_regions", "valueType": "regions", "required": True, "nullable": False, "readable": True, "discovery": ["contract"]}, {"portId": "region_count", "valueType": "integer", "required": True, "nullable": False, "readable": True, "discovery": ["contract"]}]),
        "indusmind.region-display": ([image, {"portId": "regions", "valueType": "regions", "required": False, "nullable": True, "readable": True, "discovery": ["contract"]}], [image, {"portId": "overlays", "valueType": "array", "required": True, "nullable": False, "readable": True, "discovery": ["contract"]}, {"portId": "regions", "valueType": "regions", "required": True, "nullable": False, "readable": True, "discovery": ["contract"]}, {"portId": "region_count", "valueType": "integer", "required": True, "nullable": False, "readable": True, "discovery": ["contract"]}]),
        "indusmind.condition-check": ([{"portId": "integer1", "valueType": "integer", "required": False, "nullable": False, "readable": True, "discovery": ["contract"]}], [{"portId": "ok_ng", "valueType": "boolean", "required": True, "nullable": False, "readable": True, "discovery": ["contract"]}]),
        "indusmind.format-text": ([{"portId": "text1", "valueType": "string", "required": False, "nullable": False, "readable": True, "discovery": ["contract"]}], [{"portId": "text", "valueType": "string", "required": True, "nullable": False, "readable": True, "discovery": ["contract"]}]),
        "indusmind.string-compare": ([{"portId": "input1", "valueType": "string", "required": False, "nullable": False, "readable": True, "discovery": ["contract"]}], [{"portId": "result", "valueType": "boolean", "required": True, "nullable": False, "readable": True, "discovery": ["contract"]}]),
        "indusmind.logic-operation": ([], [{"portId": "result", "valueType": "boolean", "required": True, "nullable": False, "readable": True, "discovery": ["contract"]}]),
        "indusmind.value-convert": ([{"portId": "in_text", "valueType": "string", "required": True, "nullable": False, "readable": True, "discovery": ["contract"]}], [{"portId": "value", "valueType": "object", "required": True, "nullable": False, "readable": True, "discovery": ["contract"]}]),
        "indusmind.variable-calculation": ([], [{"portId": "value", "valueType": "number", "required": True, "nullable": False, "readable": True, "discovery": ["contract"]}]),
        "indusmind.receive-data": ([], [{"portId": "out0", "valueType": "string", "required": False, "nullable": True, "readable": True, "discovery": ["contract"]}]),
        "indusmind.send-data": ([{"portId": "SendData1", "valueType": "object", "required": False, "nullable": True, "readable": True, "discovery": ["contract"]}], []),
    }
    a, b = table.get(operator_id, ([], []))
    parameters = node.get("parameters", {}) if node else {}

    def parameter_value(key: str, default: str) -> str:
        value = parameters.get(key, default)
        if isinstance(value, dict):
            value = value.get("value", default)
        return str(value)

    if operator_id == "indusmind.receive-data" and node:
        outputs = parameter_value("outputs", "out0#0")
        b = [{"portId": item.split("#", 1)[0], "valueType": "string", "required": False, "nullable": True, "readable": True, "discovery": ["contract"]} for item in outputs.split(";") if item]
    elif operator_id == "indusmind.format-text":
        a = [port(f"text{i}", "string") for i in range(1, 65)]
        a.extend(port(f"integer{i}", "integer") for i in range(1, 65))
        a.extend(port(f"float{i}", "number") for i in range(1, 65))
        a.extend(port(f"boolean{i}", "boolean") for i in range(1, 65))
    elif operator_id == "indusmind.logic-operation":
        a = [port(f"operand{i}", "boolean") for i in range(1, 65)]
    elif operator_id == "indusmind.value-convert":
        a = [port("in_int", "integer"), port("in_float", "number"), port("in_bool", "boolean"), port("in_string", "string"), port("in_text", "string")]
        target = parameter_value("target_type", "int")
        output_type = {"int": "integer", "float": "number", "bool": "boolean", "string": "string"}.get(target, "object")
        output_name = {"int": "out_int", "float": "out_float", "bool": "out_bool", "string": "out_string"}.get(target, "value")
        b = [port(output_name, output_type), port("value", output_type)]
    elif operator_id == "indusmind.variable-calculation":
        a = [port(f"integer{i}", "integer") for i in range(1, 65)]
        a.extend(port(f"float{i}", "number") for i in range(1, 65))
        a.extend(port(f"boolean{i}", "boolean") for i in range(1, 65))
        output_type = parameter_value("output_type", "int")
        output_value_type = {"int": "integer", "float": "number", "bool": "boolean"}.get(output_type, "object")
        output_name = {"int": "out_int", "float": "out_float", "bool": "out_bool"}.get(output_type, "value")
        b = [port(output_name, output_value_type), port("value", output_value_type)]
    elif operator_id == "indusmind.condition-check":
        a = [port(f"integer{i}", "integer") for i in range(1, 65)]
        a.extend(port(f"float{i}", "number") for i in range(1, 65))
    elif operator_id == "indusmind.string-compare":
        a = [port(f"input{i}", "string") for i in range(1, 65)]
        a.extend(port(f"value{i}", "string") for i in range(1, 65))
    elif operator_id == "indusmind.send-data":
        a = [port(f"SendData{i}", "object") for i in range(1, 65)]
    return deepcopy(a), deepcopy(b)


def import_scheme(source: bytes | str | Path) -> Scheme:
    if isinstance(source, Path): data = source.read_bytes()
    elif isinstance(source, str) and len(source) < 4096 and Path(source).is_file(): data = Path(source).read_bytes()
    elif isinstance(source, str): data = source.encode()
    else: data = source
    if len(data) > MAX_BYTES: raise SchemeError("scheme exceeds 10 MiB")
    try: raw = json.loads(data.decode("utf-8"), object_pairs_hook=_no_duplicates, parse_constant=lambda x: (_ for _ in ()).throw(SchemeError(f"invalid constant {x}")))
    except UnicodeDecodeError as exc: raise SchemeError("scheme must be UTF-8") from exc
    if not isinstance(raw, dict) or not {"project", "schemaVersion"}.issubset(raw): raise SchemeError("root must contain project and schemaVersion")
    _depth(raw)
    if raw["schemaVersion"] != SUPPORTED_SCHEMA: raise SchemeError("unsupported schemaVersion")
    if not isinstance(raw["project"], dict): raise SchemeError("project must be object")
    scheme = Scheme(raw, data)
    return scheme
