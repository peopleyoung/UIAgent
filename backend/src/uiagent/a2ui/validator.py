from __future__ import annotations

import copy
import json
import math
import re
from pathlib import Path
from typing import Any, NoReturn
from uuid import UUID

from a2ui.core.validation.schema_validator import SchemaValidator
from pydantic import ValidationError

from .models import BindingSpec, ExecuteAction, ResetAction

ROOT = Path(__file__).resolve().parents[4]
SCHEMAS = ROOT / "schemas" / "a2ui"
VISION = "https://indusmind.local/a2ui/catalogs/vision/v1/catalog.json"
BASIC = "https://a2ui.org/catalogs/basic/v1/catalog.json"
CATALOG: dict[str, Any] = json.loads((SCHEMAS / "vision.catalog.json").read_text())
PROTOCOL: dict[str, Any] = json.loads((SCHEMAS / "protocol.schema.json").read_text())

MAX_COMPONENTS = 32
MAX_TOTAL_PROPS = 128
MAX_BINDINGS = 64
MAX_ACTIONS = 16
MAX_PARAM_BINDINGS = 64
MAX_TREE_DEPTH = 8

BASIC_TEXT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["id", "component", "@catalogId", "text"],
    "properties": {
        "id": CATALOG["$defs"]["ComponentId"],
        "component": {"const": "Text"},
        "@catalogId": {"const": BASIC},
        "text": CATALOG["$defs"]["DynamicString"],
    },
    "$defs": CATALOG["$defs"],
}


class DocumentInvalid(ValueError):
    def __init__(self, code: str, path: str, message: str) -> None:
        super().__init__(message)
        self.code, self.path, self.message = code, path, message


def reject(code: str, path: str, message: str) -> NoReturn:
    raise DocumentInvalid(code, path, message)


def check_finite_numbers(value: Any, path: str = "") -> None:
    if isinstance(value, bool):
        return
    if isinstance(value, float) and not math.isfinite(value):
        reject("NON_FINITE_NUMBER", path or "/", "NaN and Infinity are not allowed")
    elif isinstance(value, dict):
        for k, v in value.items():
            check_finite_numbers(v, f"{path}/{k}")
    elif isinstance(value, list):
        for i, v in enumerate(value):
            check_finite_numbers(v, f"{path}/{i}")


def schema_check(value: Any, schema: dict[str, Any], path: str, code: str) -> None:
    errors = list(SchemaValidator(schema).iter_errors(value))
    if errors:
        error = min(errors, key=lambda e: str(list(e.absolute_path)))
        absolute_path = list(error.absolute_path)
        validator = str(getattr(error, "validator", ""))
        validator_value = getattr(error, "validator_value", None)
        detail = "value violates local schema"
        if validator == "additionalProperties" and validator_value is False:
            error_schema = getattr(error, "schema", {})
            properties = error_schema.get("properties", {}) if isinstance(error_schema, dict) else {}
            patterns = error_schema.get("patternProperties", {}) if isinstance(error_schema, dict) else {}
            instance = getattr(error, "instance", None)
            unexpected = []
            if isinstance(instance, dict):
                unexpected = [
                    str(key)
                    for key in instance
                    if key not in properties
                    and not any(re.search(pattern, str(key)) for pattern in patterns if isinstance(pattern, str))
                ]
            if unexpected:
                unexpected.sort()
                absolute_path.append(unexpected[0])
                shown = ", ".join(repr(item[:80]) for item in unexpected[:5])
                detail = f"unknown property {shown} is not allowed"
            else:
                detail = "object contains a property that is not allowed"
        elif validator == "type":
            instance = getattr(error, "instance", None)
            if instance is None:
                actual_type = "null"
            elif isinstance(instance, bool):
                actual_type = "boolean"
            elif isinstance(instance, dict):
                actual_type = "object"
            elif isinstance(instance, list):
                actual_type = "array"
            elif isinstance(instance, str):
                actual_type = "string"
            elif isinstance(instance, int):
                actual_type = "integer"
            elif isinstance(instance, float):
                actual_type = "number"
            else:
                actual_type = "unsupported"
            expected_type = json.dumps(validator_value, ensure_ascii=True, separators=(",", ":"))[:120]
            detail = f"expected type {expected_type}, received {actual_type}"
        elif validator == "enum":
            detail = "value is outside the allowed enum values " + json.dumps(validator_value, ensure_ascii=False, separators=(",", ":"))[:240]
        elif validator == "const":
            detail = "value does not match the required constant"
        elif validator in {"minimum", "exclusiveMinimum", "maximum", "exclusiveMaximum", "minLength", "maxLength", "minItems", "maxItems"}:
            detail = f"value violates {validator} constraint ({validator_value})"
        elif validator == "required":
            missing = re.search(r"'([^']+)' is a required property", str(getattr(error, "message", "")))
            detail = f"required property {missing.group(1)!r} is missing" if missing else "a required property is missing"
        suffix = "/".join(str(p).replace("~", "~0").replace("/", "~1") for p in absolute_path)
        reject(code, path + ("/" + suffix if suffix else ""), detail)


def pointer(value: Any, path: str) -> Any:
    if path in {"", "/"}:
        return value
    if not path.startswith("/"):
        raise KeyError(path)
    for part in path[1:].split("/"):
        key = part.replace("~1", "/").replace("~0", "~")
        if key in {"__proto__", "prototype", "constructor"}:
            raise KeyError(path)
        value = value[int(key)] if isinstance(value, list) else value[key]
    return value


def dynamic_paths(value: Any, path: str = "") -> list[tuple[str, str]]:
    if isinstance(value, dict):
        if "@path" in value:
            return [(path, value["@path"])]
        return [(p, v) for k, child in value.items() for p, v in dynamic_paths(child, path + "/" + k)]
    if isinstance(value, list):
        return [(p, v) for i, child in enumerate(value) for p, v in dynamic_paths(child, path + "/" + str(i))]
    return []


def component_schema(kind: str) -> dict[str, Any]:
    if kind in CATALOG["components"]:
        return {**CATALOG["components"][kind], "$defs": CATALOG["$defs"]}
    reject("COMPONENT_TYPE", "/component", "unknown component")
    return {}


def validate_component(component: dict[str, Any], model: dict[str, Any] | None = None) -> None:
    check_finite_numbers(component)
    kind = component.get("component", "")
    catalog = component.get("@catalogId", VISION)
    if catalog == BASIC:
        # M2 exposes the safe local Text primitive from the basic catalog.
        schema_check(component, BASIC_TEXT_SCHEMA, "", "CATALOG_SCHEMA")
    elif catalog != VISION:
        reject("CATALOG_UNKNOWN", "/@catalogId", "catalog is not allowed")
    else:
        schema_check(component, component_schema(kind), "", "CATALOG_SCHEMA")
    resolved = copy.deepcopy(component)
    if model is not None:
        for prop_path, data_path in dynamic_paths(component):
            try:
                value = pointer(model, data_path)
                parent, key = prop_path.rsplit("/", 1)
                target = pointer(resolved, parent)
                if isinstance(target, list):
                    target[int(key)] = value
                else:
                    target[key] = value
            except (KeyError, IndexError, TypeError, ValueError):
                reject("BINDING_PATH", prop_path, "data path is missing")
        if catalog == BASIC:
            schema_check(resolved, BASIC_TEXT_SCHEMA, "", "BINDING_TYPE")
        else:
            schema_check(resolved, component_schema(kind), "", "BINDING_TYPE")
    if kind == "VisionImageView":
        url = resolved.get("imageUrl")
        if isinstance(url, str) and url and not url.startswith("/api/v1/frames/"):
            reject("UNSAFE_URL", "/imageUrl", "only local frame resources are allowed")
        if isinstance(resolved.get("frameId"), str) and resolved["frameId"]:
            try:
                UUID(resolved["frameId"])
            except ValueError:
                reject("FRAME_ID", "/frameId", "frame id must be UUID")
    if kind == "InspectionTable":
        keys = [c["key"] for c in resolved["columns"]]
        if len(set(keys)) != len(keys) or resolved["rowKey"] not in [*keys, "id"]:
            reject("TABLE_COLUMNS", "/columns", "columns must be unique and include row key")
    if kind == "TrendChart" and all(isinstance(resolved.get(k), (int, float)) for k in ("yMin", "yMax")) and resolved["yMin"] >= resolved["yMax"]:
        reject("CHART_RANGE", "/yMin", "yMin must be less than yMax")


def validate_document(document: dict[str, Any], binding_spec: dict[str, Any], manifest: dict[str, Any]) -> BindingSpec:
    check_finite_numbers(document, "/a2uiDocument")
    check_finite_numbers(binding_spec, "/bindingSpec")
    schema_check(document, PROTOCOL, "/a2uiDocument", "PROTOCOL_SCHEMA")
    if "createSurface" not in document:
        reject("DOCUMENT_SURFACE", "/a2uiDocument", "saved document requires createSurface")
    surface = document["createSurface"]
    components = surface["components"]
    model = surface["dataModel"]
    if len(components) > MAX_COMPONENTS + 1:
        reject("COMPONENT_LIMIT", "/a2uiDocument/createSurface/components", f"at most {MAX_COMPONENTS} visual components plus root allowed")
    total_props = sum(len([k for k in c if k not in {"id", "component", "@catalogId"}]) for c in components)
    if total_props > MAX_TOTAL_PROPS:
        reject("PROPS_LIMIT", "/a2uiDocument/createSurface/components", f"total props exceeds {MAX_TOTAL_PROPS}")
    by_id: dict[str, Any] = {}
    for i, c in enumerate(components):
        try:
            validate_component(c, model)
        except DocumentInvalid as exc:
            raise DocumentInvalid(exc.code, f"/a2uiDocument/createSurface/components/{i}" + exc.path, exc.message) from exc
        if c["id"] in by_id:
            reject("DUPLICATE_COMPONENT", f"/components/{i}/id", "duplicate component id")
        by_id[c["id"]] = c
    if "root" not in by_id or by_id["root"]["component"] != "GridLayout":
        reject("ROOT_REQUIRED", "/components", "root GridLayout is required")
    seen = {"root"}

    def visit(cid: str, depth: int) -> None:
        if depth > MAX_TREE_DEPTH:
            reject("TREE_DEPTH", f"/components/{cid}", f"component tree depth exceeds {MAX_TREE_DEPTH}")
        grid = by_id[cid]
        if grid["component"] != "GridLayout":
            return
        items = grid["items"]
        seen_in_grid: set[str] = set()
        for i, item in enumerate(items):
            child = item["componentId"]
            if child in seen_in_grid or child not in by_id or child in seen:
                reject("GRID_REFERENCE", f"/components/{cid}/items/{i}", "missing, duplicate or cyclic child")
            seen_in_grid.add(child)
            if item["x"] + item["w"] > grid["columns"] or item["y"] + item["h"] > grid["rows"]:
                reject("GRID_BOUNDS", f"/components/{cid}/items/{i}", "grid item exceeds bounds")
            for other in items[:i]:
                if (
                    item["x"] < other["x"] + other["w"]
                    and other["x"] < item["x"] + item["w"]
                    and item["y"] < other["y"] + other["h"]
                    and other["y"] < item["y"] + item["h"]
                ):
                    reject("GRID_COLLISION", f"/components/{cid}/items/{i}", "grid items overlap")
            seen.add(child)
            visit(child, depth + 1)

    visit("root", 1)
    if seen != set(by_id):
        reject("ORPHAN_COMPONENT", "/components", "every component must be reachable")
    try:
        spec = BindingSpec.model_validate(binding_spec)
    except (ValidationError, ValueError) as exc:
        reject("BINDING_SCHEMA", "/bindingSpec", "invalid binding specification")
        raise AssertionError from exc
    if len(spec.bindings) > MAX_BINDINGS:
        reject("BINDING_LIMIT", "/bindingSpec/bindings", f"at most {MAX_BINDINGS} bindings allowed")
    if len(spec.actions) > MAX_ACTIONS:
        reject("ACTION_LIMIT", "/bindingSpec/actions", f"at most {MAX_ACTIONS} actions allowed")
    if len(spec.paramBindings) > MAX_PARAM_BINDINGS:
        reject("PARAM_BINDING_LIMIT", "/bindingSpec/paramBindings", f"at most {MAX_PARAM_BINDINGS} paramBindings allowed")
    flow_ids = {f["uuid"] for f in manifest["flows"]}
    nodes = {n["uuid"]: n for n in manifest["nodes"]}
    param_binding_by_id = {p.id: p for p in spec.paramBindings}
    read_index: dict[tuple[str, str], Any] = {}
    for b in spec.bindings:
        schema_check(b.componentId, CATALOG["$defs"]["ComponentId"], "/bindingSpec/bindings", "COMPONENT_ID")
        node = nodes.get(b.source.nodeId)
        port = next((p for p in node["outputPorts"] if p["portId"] == b.source.portId and p["readable"]), None) if node else None
        if b.componentId not in by_id or not node or not port or node["flowId"] != b.source.flowId or b.source.schemeId != manifest["schemeId"]:
            reject("BINDING_SOURCE", "/bindingSpec/bindings", "binding source is outside manifest")
        allowed = (f"/flows/{b.source.flowId}/latest/", "/queues/", "/statistics/", "/communication/")
        if not b.dataPath.startswith(allowed) or (b.dataPath.startswith("/queues/") and b.dataPath.split("/")[2] not in {q["uuid"] for q in manifest["queues"]}):
            reject("BINDING_PATH", "/bindingSpec/bindings", "unsupported model path")
        try:
            value = pointer(model, b.dataPath)
            prop = pointer(by_id[b.componentId], b.propPath)
        except (KeyError, TypeError, IndexError):
            reject("BINDING_PATH", "/bindingSpec/bindings", "missing model or property path")
        if prop != {"@path": b.dataPath} or (b.componentId, b.propPath) in read_index:
            reject("BINDING_MISMATCH", "/bindingSpec/bindings", "binding must uniquely match component property")
        expected: type[Any] | tuple[type[Any], ...]
        if b.valueType == "string":
            expected = str
        elif b.valueType == "number":
            expected = (int, float)
        elif b.valueType == "boolean":
            expected = bool
        elif b.valueType == "object":
            expected = dict
        else:
            expected = list
        if not (value is None and b.nullable) and (not isinstance(value, expected) or b.valueType == "number" and isinstance(value, bool)):
            reject("BINDING_TYPE", "/bindingSpec/bindings", "model value does not match declared type")
        read_index[(b.componentId, b.propPath)] = b
    for c in components:
        for prop, _ in dynamic_paths(c):
            prop_value = pointer(c, prop)
            param_path = prop_value.get("@path") if isinstance(prop_value, dict) else None
            if (c["id"], prop) not in read_index and not any(p.componentId == c["id"] and p.dataPath == param_path for p in spec.paramBindings):
                reject("BINDING_MISSING", "/bindingSpec", "dynamic property requires binding")
    for a in spec.actions:
        if a.componentId not in by_id:
            reject("ACTION_SOURCE", "/bindingSpec/actions", "action references missing component")
        if isinstance(a, ExecuteAction) and not set(a.scope.flowIds) <= flow_ids:
            reject("ACTION_SCOPE", "/bindingSpec/actions", "action exceeds manifest flow scope")
        if isinstance(a, ResetAction):
            if a.target.flowId and a.target.flowId not in flow_ids:
                reject("RESET_TARGET", "/bindingSpec/actions", "reset target flowId is outside manifest")
            if a.target.nodeId:
                target_node = nodes.get(a.target.nodeId)
                if target_node is None or target_node["flowId"] != a.target.flowId:
                    reject("RESET_TARGET", "/bindingSpec/actions", "reset target nodeId is outside manifest")
            if a.bindingId is not None:
                pb = param_binding_by_id.get(a.bindingId)
                if pb is None or pb.componentId != a.componentId:
                    reject("RESET_BINDING", "/bindingSpec/actions", "reset bindingId must reference a paramBinding on the same component")
                if a.target.flowId and pb.flowId != a.target.flowId:
                    reject("RESET_TARGET", "/bindingSpec/actions", "reset target flowId does not match paramBinding")
                if a.target.nodeId and pb.nodeId != a.target.nodeId:
                    reject("RESET_TARGET", "/bindingSpec/actions", "reset target nodeId does not match paramBinding")
    for c in components:
        if c["component"] == "TriggerButton":
            action = next((a for a in spec.actions if isinstance(a, ExecuteAction) and a.componentId == c["id"] and a.actionName == "trigger.run"), None)
            if action is None or set(c["flowIds"]) != set(action.scope.flowIds):
                reject("ACTION_BINDING", "/bindingSpec/actions", "trigger action requires exact flow scope")
            if c.get("confirm") is not True and action.confirm is not True:
                reject("ACTION_CONFIRM", "/bindingSpec/actions", "trigger actions require confirmation")
            action_payload = c.get("action")
            event_payload = action_payload.get("event") if isinstance(action_payload, dict) else None
            context_payload = event_payload.get("context") if isinstance(event_payload, dict) else None
            tid = context_payload.get("triggerId") if isinstance(context_payload, dict) else None
            trigger = next((t for t in manifest["triggers"] if t["uuid"] == tid), None)
            if not trigger or set(trigger["targetFlowIds"]) != set(c["flowIds"]):
                reject("TRIGGER_UUID", "/action/event/context", "trigger UUID and scope must match manifest")
    for p in spec.paramBindings:
        node = nodes.get(p.nodeId)
        meta: dict[str, Any] | None = next((v for v in node["parameters"] if v["key"] == p.parameterKey), None) if node else None
        if meta is None:
            reject("PARAMETER_BINDING", "/bindingSpec/paramBindings", "parameter is not present in manifest")
        if p.componentId not in by_id or not node or node["flowId"] != p.flowId or not meta["writable"] or meta["type"] != p.valueType or meta["applies"] != p.apply or meta["previewable"] != p.previewable:
            reject("PARAMETER_BINDING", "/bindingSpec/paramBindings", "parameter is outside writable manifest")
        for key in ("minimum", "maximum", "step", "enum"):
            if getattr(p, key) != meta.get(key):
                reject("PARAMETER_RANGE", "/bindingSpec/paramBindings", "parameter range must match manifest")
        controls = [v for c in components if c["id"] == p.componentId for v in c.get("parameters", []) if v["bindingId"] == p.id]
        if len(controls) != 1:
            reject("PARAMETER_CONTROL", "/bindingSpec/paramBindings", "parameter requires exactly one control")
        control = controls[0]
        if any(control.get(k) != meta.get(m) for k, m in (("min", "minimum"), ("max", "maximum"), ("step", "step"), ("enum", "enum"))) or control["readOnly"]:
            reject("PARAMETER_RANGE", "/parameters", "control range must match manifest")
    return spec
