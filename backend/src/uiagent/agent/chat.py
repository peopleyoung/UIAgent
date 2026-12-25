from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import replace
from time import monotonic
from typing import Any
from uuid import uuid4

from ..a2ui.generator import generate
from ..a2ui.validator import (
    CATALOG,
    MAX_ACTIONS,
    VISION,
    DocumentInvalid,
    schema_check,
    validate_document,
)
from ..documents.routes import ALLOWED, sanitize
from ..documents.store import DocumentStore, StoreError
from ..schemes.parser import Scheme
from .gateway import GatewayError, GatewaySettings, complete

MAX_OUTPUT_BYTES = 64 * 1024
ALLOWED_PATCHES = {"addComponent", "replaceProps", "removeComponent", "replaceBinding", "moveGridItem", "resizeGridItem"}
ALLOWED_CHAT_KEYS = {"schemeId", "conversationId", "message", "messages", "documentRevision", "mode", "gatewayProfile"}
_LOCAL_PATH = re.compile(r"(?<![\w])(?:/home|/mnt|/var|/tmp|/etc|/Users)/[^\s\"'<>]+|(?<![\w])[A-Za-z]:[\\/][^\s\"'<>]+")
_NETWORK_URL = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)
_ALLOWED_CATALOGS = {
    "https://indusmind.local/a2ui/catalogs/vision/v1/catalog.json",
    "https://a2ui.org/catalogs/basic/v1/catalog.json",
}
CHAT_TOTAL_BUDGET_DEFAULT_SECONDS = 105.0
CHAT_MAX_REPAIR_ROUNDS = 2
_TEXT_PROPS = ("label", "title", "text", "subtitle", "emptyText", "alt")
_LOGGER = logging.getLogger(__name__)
_TYPE_HINTS: dict[str, tuple[str, ...]] = {
    "GridLayout": ("GridLayout", "grid layout", "网格布局", "页面布局", "布局容器", "区域容器", "弹窗容器", "对话框容器"),
    "VisionImageView": ("VisionImageView", "vision image", "image view", "图像", "图片", "相机画面", "视觉画面"),
    "OkNgLamp": ("OkNgLamp", "OK/NG", "OK NG", "indicator lamp", "status lamp", "状态灯", "合格灯", "结果灯"),
    "KpiMetricTile": ("KpiMetricTile", "KPI", "metric tile", "metric card", "指标卡", "指标", "数据卡"),
    "TrendChart": ("TrendChart", "trend chart", "line chart", "趋势图", "曲线图", "趋势"),
    "InspectionTable": ("InspectionTable", "inspection table", "quality table", "records table", "检测表格", "质检表", "记录表", "表格"),
    "CommStatusBadge": ("CommStatusBadge", "communication status", "status badge", "通信状态徽章", "通信徽章", "TCP状态", "通信状态"),
    "TriggerButton": ("TriggerButton", "trigger button", "action button", "触发按钮", "检测按钮", "执行按钮", "确认按钮", "确认弹窗", "确认对话框", "按钮", "button"),
    "ParamControlPanel": ("ParamControlPanel", "parameter panel", "parameter control panel", "tuning panel", "调参面板", "参数面板", "参数设置区"),
}
_PROPERTY_INTENTS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("borderRadius", "radius"), ("边框圆角", "圆角", "border radius", "borderradius", "radius")),
    (("okColor", "ngColor", "series.color"), ("颜色", "色彩", "color")),
    (("width",), ("宽度", "宽", "width")),
    (("height",), ("高度", "高", "height")),
    (("precision",), ("精度", "小数位", "precision")),
    (("fontSize",), ("字号", "字体大小", "font size", "fontsize")),
    (("gap",), ("间距", "间隔", "margin", "padding", "gap")),
    (("showAddress", "showSource", "showFrameMeta", "previewEnabled"), ("显示", "隐藏", "可见", "visible")),
    (("disabled", "previewEnabled"), ("启用", "禁用", "使能", "enabled", "可用", "不可用", "disabled")),
    (("confirm", "disabled", "showAddress", "showSource", "showFrameMeta"), ("打开", "关闭", "关掉", "开关", "open", "close")),
    (("confirm",), ("确认弹窗", "确认对话框", "确认提示", "confirmation dialog")),
    (("variant",), ("样式", "按钮样式", "外观", "variant")),
    (("size",), ("尺寸", "大小", "灯大小", "size")),
)
_INSTRUCTION_WORDS = (
    "请把", "把", "请", "文字", "文本", "标题", "内容", "属性", "组件", "改成", "改为", "设置为", "设置", "调整为", "调整", "修改为", "修改", "一下", "改", "变成",
)


def _normalized_words(value: str) -> str:
    normalized = value.casefold()
    for word in _INSTRUCTION_WORDS:
        normalized = normalized.replace(word.casefold(), "")
    return re.sub(r"[^\w\u4e00-\u9fff]+", "", normalized)


def _text_matches_request(value: str, message: str) -> bool:
    candidate = _normalized_words(value)
    request_text = _normalized_words(message)
    if not candidate:
        return False
    if candidate in request_text:
        return True
    for run in re.findall(r"[\u4e00-\u9fff]+", candidate):
        minimum = 2 if len(run) <= 2 else 3
        if len(run) >= minimum and any(run[index:index + minimum] in request_text for index in range(len(run) - minimum + 1)):
            return True
    return False


class ChatError(ValueError):
    def __init__(
        self,
        code: str,
        message: str = "chat generation failed",
        *,
        generation_id: str | None = None,
        repair_rounds: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.generation_id = generation_id
        self.repair_rounds = repair_rounds


def _safe_name(value: object) -> str:
    text = str(value)
    return " ".join(text.replace("/", " ").replace("\\", " ").split())[:200]


def _safe_context_value(value: Any, key: str = "") -> Any:
    if isinstance(value, dict):
        hidden_keys = {"queues", "communication", "payload", "rawpayload", "tcppayload", "hiddentopology", "attachments", "environment", "env"}
        return {item_key: _safe_context_value(item, str(item_key)) for item_key, item in value.items() if str(item_key).casefold() not in hidden_keys}
    if isinstance(value, list):
        return [_safe_context_value(item, key) for item in value]
    if isinstance(value, str):
        if key in {"@catalogId", "catalogId"} and value in _ALLOWED_CATALOGS:
            return value
        return _NETWORK_URL.sub("[redacted]", _LOCAL_PATH.sub("[redacted]", value))
    return value


def _schema_node_signature(schema: dict[str, Any], depth: int = 0) -> dict[str, Any]:
    signature = {
        key: schema[key]
        for key in (
            "type", "enum", "const", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
            "minLength", "maxLength", "minItems", "maxItems", "format", "pattern", "additionalProperties", "$ref",
        )
        if key in schema
    }
    if depth >= 3:
        if "properties" in schema or "items" in schema or any(key in schema for key in ("anyOf", "oneOf", "allOf")):
            signature["nestedSchemaOmitted"] = True
        return signature
    properties = schema.get("properties")
    if isinstance(properties, dict):
        signature["properties"] = {
            key: _schema_node_signature(value, depth + 1)
            for key, value in properties.items()
            if isinstance(value, dict)
        }
    required = schema.get("required")
    if isinstance(required, list):
        signature["required"] = required
    if isinstance(schema.get("items"), dict):
        signature["items"] = _schema_node_signature(schema["items"], depth + 1)
    for union_key in ("anyOf", "oneOf", "allOf"):
        choices = schema.get(union_key)
        if isinstance(choices, list):
            signature[union_key] = [_schema_node_signature(item, depth + 1) for item in choices if isinstance(item, dict)]
    return signature


def _schema_signature(component_type: str) -> dict[str, Any]:
    schema = CATALOG["components"].get(component_type, {})
    properties = schema.get("properties", {}) if isinstance(schema, dict) else {}
    signature: dict[str, Any] = {}
    for key, prop in properties.items():
        if key in {"id", "component", "@catalogId"} or not isinstance(prop, dict):
            continue
        signature[key] = _schema_node_signature(prop)
    return {"required": [key for key in schema.get("required", []) if key not in {"id", "component", "@catalogId"}], "properties": signature}


def _requested_types(message: str, available: set[str]) -> set[str]:
    normalized = message.casefold()
    return {
        component_type
        for component_type, aliases in _TYPE_HINTS.items()
        if component_type in available and any(alias.casefold() in normalized for alias in aliases)
    }


def _requested_properties(message: str) -> set[str]:
    normalized = message.casefold()
    return {
        property_path
        for property_paths, aliases in _PROPERTY_INTENTS
        if any(alias.casefold() in normalized for alias in aliases)
        for property_path in property_paths
    }


def _schema_property_paths(schema: dict[str, Any], prefix: str = "") -> set[str]:
    paths: set[str] = set()
    properties = schema.get("properties")
    if isinstance(properties, dict):
        for name, property_schema in properties.items():
            if not isinstance(name, str) or not isinstance(property_schema, dict):
                continue
            child_path = f"{prefix}.{name}" if prefix else name
            paths.add(child_path)
            paths.update(_schema_property_paths(property_schema, child_path))
            items = property_schema.get("items")
            if isinstance(items, dict):
                paths.update(_schema_property_paths(items, child_path))
            for union_key in ("anyOf", "oneOf", "allOf"):
                choices = property_schema.get(union_key)
                if isinstance(choices, list):
                    for choice in choices:
                        if isinstance(choice, dict):
                            paths.update(_schema_property_paths(choice, child_path))
    items = schema.get("items")
    if isinstance(items, dict):
        paths.update(_schema_property_paths(items, prefix))
    return paths


def _compact_patch_context(
    manifest: dict[str, Any],
    document: dict[str, Any],
    message: str,
    revision: int,
    display_name: object,
    history: list[dict[str, str]],
) -> str:
    a2ui_document = document.get("a2uiDocument", document)
    surface = a2ui_document.get("createSurface", {}) if isinstance(a2ui_document, dict) else {}
    components = surface.get("components", []) if isinstance(surface, dict) else []
    bindings = document.get("bindingSpec", {})
    grid_items: dict[str, dict[str, Any]] = {}
    for parent in components:
        if not isinstance(parent, dict) or parent.get("component") != "GridLayout":
            continue
        for item in parent.get("items", []):
            if isinstance(item, dict) and isinstance(item.get("componentId"), str):
                grid_items[item["componentId"]] = {key: item.get(key) for key in ("x", "y", "w", "h") if key in item} | {"parentId": parent.get("id")}

    component_index: list[dict[str, Any]] = []
    component_rows: list[tuple[dict[str, Any], dict[str, Any], str]] = []
    for component in components:
        if not isinstance(component, dict):
            continue
        component_id = component.get("id")
        component_type = component.get("component")
        if not isinstance(component_id, str) or not isinstance(component_type, str):
            continue
        text_summary = {key: str(component[key])[:120] for key in _TEXT_PROPS if isinstance(component.get(key), str)}
        binding_ids: list[str] = []
        if isinstance(bindings, dict):
            for list_key, id_key in (("bindings", "id"), ("paramBindings", "parameterId"), ("actions", "actionName")):
                items = bindings.get(list_key, [])
                if isinstance(items, list):
                    binding_ids.extend(
                        str(item.get(id_key))
                        for item in items
                        if isinstance(item, dict) and item.get("componentId") == component_id and item.get(id_key) is not None
                    )
        entry = {"id": component_id, "type": component_type, "parent": grid_items.get(component_id), "text": text_summary, "bindingIds": binding_ids}
        component_index.append(entry)
        component_rows.append((component, entry, component_type))

    available_types = {component_type for _, _, component_type in component_rows if component_type in CATALOG["components"]}
    requested_types = _requested_types(message, available_types)
    requested_properties = _requested_properties(message)
    matched: list[dict[str, Any]] = []
    for component, entry, component_type in component_rows:
        if component_type not in CATALOG["components"]:
            continue
        component_schema = CATALOG["components"][component_type]
        available_properties = _schema_property_paths(component_schema)
        available_properties.difference_update({"id", "component", "@catalogId"})
        property_matches = sorted(available_properties & requested_properties)
        indexed_text_summary = entry.get("text")
        text_match = isinstance(indexed_text_summary, dict) and any(
            _text_matches_request(value, message) for value in indexed_text_summary.values() if isinstance(value, str)
        )
        if requested_types:
            text_match = text_match and component_type in requested_types
        if component_type not in requested_types and not property_matches and not text_match:
            continue
        props = {key: value for key, value in component.items() if key not in {"id", "component", "@catalogId"}}
        matched.append({"id": entry["id"], "type": component_type, "props": props, "propertyMatches": property_matches})

    message_folded = message.casefold()
    compact_nodes: list[dict[str, Any]] = []
    for node in manifest.get("nodes", []):
        if not isinstance(node, dict) or node.get("supported") is False:
            continue
        compact_node: dict[str, Any] = {key: node.get(key) for key in ("uuid", "flowId", "operatorId") if node.get(key) is not None}
        compact_node["parameters"] = [
            {
                key: parameter.get(key)
                for key in ("key", "label", "type", "value", "min", "max", "step", "options")
                if key in parameter and key not in {"source_path", "communication_device", "data_queue", "global_variable", "mapping"}
            }
            for parameter in node.get("parameters", [])
            if isinstance(parameter, dict)
            and any(
                str(parameter.get(field, "")).strip()
                and (
                    str(parameter.get(field, "")).casefold() in message_folded
                    or any(term in str(parameter.get(field, "")).casefold() for term in re.findall(r"[A-Za-z_][A-Za-z0-9_-]{1,}", message))
                )
                for field in ("key", "label")
            )
        ]
        compact_nodes.append(compact_node)

    target_types = sorted(available_types)
    unavailable_properties = sorted(
        property_name
        for property_name in requested_properties
        if not any(property_name in _schema_property_paths(CATALOG["components"].get(component_type, {})) for component_type in available_types)
    )
    flows = [{"id": flow.get("uuid"), "name": _safe_name(flow.get("name", ""))} for flow in manifest.get("flows", []) if isinstance(flow, dict)]
    context = {
        "schemeId": manifest.get("schemeId"),
        "schemeName": _safe_name(display_name),
        "schemeRevision": manifest.get("schemeRevision"),
        "documentRevision": revision,
        "request": message[:1000],
        "flows": flows,
        "nodeIndex": compact_nodes,
        "componentIndex": component_index,
        "targetComponents": matched,
        "editableCatalog": {kind: _schema_signature(kind) for kind in target_types},
        "unavailableRequestedProperties": unavailable_properties,
        "recentConversation": [{"role": item["role"], "content": item["content"][:600]} for item in history[-4:]],
        "rules": ["只修改目标组件及其必要绑定", "保留组件 id、已有绑定和未涉及属性", "只能使用 editableCatalog 列出的属性，未列出的属性不受支持", "所有操作的 expectedDocumentRevision 必须等于当前 revision"],
    }
    return json.dumps(_safe_context_value(context), ensure_ascii=False, separators=(",", ":"))


def _context(manifest: dict[str, Any], document: dict[str, Any], message: str, revision: int, display_name: object, history: list[dict[str, str]], *, mode: str = "generate") -> str:
    if mode == "patch":
        return _compact_patch_context(manifest, document, message, revision, display_name, history)
    safe_nodes = []
    for node in manifest.get("nodes", []):
        if node.get("supported") is False:
            continue
        safe_parameters = []
        for parameter in node.get("parameters", []):
            if parameter.get("key") in {"source_path", "communication_device", "data_queue", "global_variable", "mapping"}:
                continue
            safe_parameters.append({key: value for key, value in parameter.items() if key not in {"rawValue", "sourcePointer"}})
        safe_inputs = [port for port in node.get("inputPorts", []) if isinstance(port, dict) and port.get("valueType") != "unknown"]
        safe_outputs = [port for port in node.get("outputPorts", []) if isinstance(port, dict) and port.get("valueType") != "unknown"]
        safe_nodes.append({"uuid": node["uuid"], "flowId": node["flowId"], "operatorId": node.get("operatorId"), "inputPorts": safe_inputs, "outputPorts": safe_outputs, "parameters": safe_parameters})
    safe_manifest = _safe_context_value(sanitize({
        "schemeId": manifest["schemeId"],
        "schemeDisplayName": _safe_name(display_name),
        "flows": [{"uuid": f["uuid"], "name": _safe_name(f.get("name", "")), "role": f.get("role")} for f in manifest.get("flows", [])],
        "nodes": safe_nodes,
        "document": document,
        "catalogSchema": {"catalogId": VISION, "components": CATALOG["components"]},
        "documentRevision": revision,
        "request": message[:4000],
        "conversation": history,
    }))
    return json.dumps(safe_manifest, ensure_ascii=False, separators=(",", ":"))


def _json_content(response: dict[str, Any]) -> dict[str, Any]:
    choices = response.get("choices")
    content = choices[0].get("message", {}).get("content") if isinstance(choices, list) and choices else None
    if not isinstance(content, str):
        raise ChatError("MODEL_INVALID_RESPONSE", "model response is missing a text content field")
    raw = content.encode()
    if len(raw) > MAX_OUTPUT_BYTES:
        raise ChatError("MODEL_OUTPUT_LIMIT", "model response exceeds the 64 KiB output limit")
    normalized = content.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*([\s\S]*?)\s*```", normalized, flags=re.IGNORECASE)
    if fenced is not None:
        normalized = fenced.group(1)
    try:
        value = json.loads(normalized)
    except (TypeError, ValueError) as exc:
        raise ChatError("MODEL_INVALID_JSON", "model response is not valid JSON; return a single JSON object") from exc
    if not isinstance(value, dict):
        raise ChatError("MODEL_INVALID_JSON", "model response JSON root must be an object")
    return value


def _component_by_id(document: dict[str, Any], component_id: str) -> dict[str, Any] | None:
    return next((c for c in document["createSurface"]["components"] if c.get("id") == component_id), None)


def apply_patch(document: dict[str, Any], binding_spec: dict[str, Any], patch: list[dict[str, Any]], expected_revision: int) -> tuple[dict[str, Any], dict[str, Any]]:
    if len(patch) > MAX_ACTIONS or len(json.dumps(patch, ensure_ascii=False).encode()) > MAX_OUTPUT_BYTES:
        raise ChatError("PATCH_OUTPUT_LIMIT", "patch exceeds the operation count or 64 KiB limit")
    updated = deepcopy(document)
    updated_bindings = deepcopy(binding_spec)
    components = updated["createSurface"]["components"]
    items = next(c["items"] for c in components if c.get("id") == "root")
    for operation in patch:
        kind = operation.get("op")
        target = operation.get("targetComponentId")
        if kind not in ALLOWED_PATCHES or not isinstance(target, str) or type(operation.get("expectedDocumentRevision")) is not int or operation["expectedDocumentRevision"] != expected_revision:
            raise ChatError("PATCH_SCHEMA", "operation name, target id, revision, or required fields do not match the patch contract")
        schema_check(target, CATALOG["$defs"]["ComponentId"], "/documentPatch", "COMPONENT_ID")
        expected_keys = {
            "addComponent": {"op", "targetComponentId", "expectedDocumentRevision", "component", "gridItem"},
            "replaceProps": {"op", "targetComponentId", "expectedDocumentRevision", "props"},
            "removeComponent": {"op", "targetComponentId", "expectedDocumentRevision"},
            "replaceBinding": {"op", "targetComponentId", "expectedDocumentRevision", "binding"},
            "moveGridItem": {"op", "targetComponentId", "expectedDocumentRevision", "x", "y"},
            "resizeGridItem": {"op", "targetComponentId", "expectedDocumentRevision", "w", "h"},
        }
        if set(operation) != expected_keys[kind]:
            raise ChatError("PATCH_SCHEMA", "operation contains missing or unexpected fields")
        current = _component_by_id(updated, target)
        if kind == "addComponent":
            component = operation.get("component")
            grid_item = operation.get("gridItem")
            if target != "root" or not isinstance(component, dict) or not isinstance(grid_item, dict) or grid_item.get("componentId") != component.get("id") or _component_by_id(updated, str(component.get("id"))) is not None:
                raise ChatError("PATCH_COMPONENT", "addComponent requires a new component and matching root grid item")
            components.append(deepcopy(component))
            items.append(deepcopy(grid_item))
        elif current is None:
            raise ChatError("PATCH_TARGET", "operation target component does not exist in the current document")
        elif kind == "replaceProps":
            props = operation.get("props")
            if not isinstance(props, dict) or any(key in {"id", "component", "@catalogId"} for key in props):
                raise ChatError("PATCH_PROPS", "replaceProps must contain a property object without id, component, or catalog id")
            current.update(deepcopy(props))
        elif kind == "removeComponent":
            if target == "root":
                raise ChatError("PATCH_ROOT", "the root GridLayout cannot be removed")
            components.remove(current)
            items[:] = [item for item in items if item.get("componentId") != target]
            updated_bindings["bindings"] = [item for item in updated_bindings.get("bindings", []) if item.get("componentId") != target]
            updated_bindings["actions"] = [item for item in updated_bindings.get("actions", []) if item.get("componentId") != target]
            updated_bindings["paramBindings"] = [item for item in updated_bindings.get("paramBindings", []) if item.get("componentId") != target]
        elif kind == "replaceBinding":
            binding = operation.get("binding")
            if not isinstance(binding, dict):
                raise ChatError("PATCH_BINDING", "replacement binding must be an object")
            binding_id = binding.get("id")
            index = next((i for i, item in enumerate(updated_bindings.get("bindings", [])) if item.get("id") == binding_id), None)
            if index is None or binding.get("componentId") != target:
                raise ChatError("PATCH_BINDING", "replacement binding must refer to an existing binding and target component")
            updated_bindings["bindings"][index] = deepcopy(binding)
        elif kind in {"moveGridItem", "resizeGridItem"}:
            grid = next((item for item in items if item.get("componentId") == target), None)
            fields = ("x", "y") if kind == "moveGridItem" else ("w", "h")
            if grid is None or any(type(operation.get(field)) is not int or operation[field] < 0 for field in fields):
                raise ChatError("PATCH_GRID", "grid operation needs a valid current item and non-negative integer coordinates or size")
            for field in fields:
                grid[field] = operation[field]
    updated_bindings["revision"] = expected_revision + 1
    return updated, updated_bindings


def _validate(candidate: dict[str, Any], manifest: dict[str, Any]) -> None:
    binding_spec = candidate.get("bindingSpec")
    if not isinstance(binding_spec, dict):
        raise DocumentInvalid("BINDING_SCHEMA", "/bindingSpec", "invalid binding specification")
    actions = binding_spec.get("actions", [])
    if isinstance(actions, list):
        for index, action in enumerate(actions):
            if not isinstance(action, dict):
                continue
            if action.get("actionName") == "stats.clear":
                raise DocumentInvalid("AGENT_ACTION_FORBIDDEN", f"/bindingSpec/actions/{index}/actionName", "agent output cannot clear production statistics")
            scope = action.get("scope")
            if isinstance(scope, dict) and scope.get("role") != "operator":
                raise DocumentInvalid("AGENT_ROLE_ESCALATION", f"/bindingSpec/actions/{index}/scope/role", "agent output cannot elevate an action role")
    validate_document(candidate["a2uiDocument"], binding_spec, manifest)


def _editable_schema_feedback(document: dict[str, Any], path: str) -> list[dict[str, Any]]:
    surface = document.get("createSurface", {})
    components = surface.get("components", []) if isinstance(surface, dict) else []
    match = re.search(r"/components/(\d+)(?:/|$)", path)
    if match is None or not isinstance(components, list):
        return []
    index = int(match.group(1))
    if index >= len(components) or not isinstance(components[index], dict):
        return []
    component = components[index]
    component_type = component.get("component")
    if not isinstance(component_type, str) or component_type not in CATALOG["components"]:
        return []
    signature = _schema_signature(component_type)
    return [{
        "componentId": component.get("id"),
        "componentType": component_type,
        "allowedProperties": signature["properties"],
    }]


async def _save_candidate(
    store: DocumentStore,
    candidate: dict[str, Any],
    expected_revision: int | None,
    *,
    summary: str,
    publish: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    cleaned = {key: value for key, value in candidate.items() if key in ALLOWED}
    try:
        saved = store.save(cleaned, expected_revision, operator="llm", summary=summary)
        document = store.get(str(saved["documentId"]), int(saved["revision"]))
    except StoreError as exc:
        code = "DOCUMENT_REVISION_CONFLICT" if exc.code == "REVISION_CONFLICT" else exc.code
        raise ChatError(code) from exc
    if publish is not None:
        await publish({"type": "document.saved", "documentId": saved["documentId"], "revision": saved["revision"]})
    return saved, document


async def chat(
    scheme: Scheme,
    store: DocumentStore,
    request: dict[str, Any],
    gateway: GatewaySettings | None,
    *,
    manifest: dict[str, Any] | None = None,
    publish: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    is_disconnected: Callable[[], Awaitable[bool]] | None = None,
) -> dict[str, Any]:
    try:
        configured_budget = float(os.getenv("UIAGENT_AGENT_CHAT_TOTAL_TIMEOUT_SECONDS", str(CHAT_TOTAL_BUDGET_DEFAULT_SECONDS)))
    except ValueError:
        configured_budget = CHAT_TOTAL_BUDGET_DEFAULT_SECONDS
    total_budget = min(120.0, max(0.1, configured_budget))
    deadline = monotonic() + total_budget

    def ensure_budget() -> float:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise ChatError("GATEWAY_TIMEOUT", "model generation exceeded the total chat time budget", generation_id=generation_id)
        return remaining

    async def ensure_save_allowed() -> None:
        ensure_budget()
        if is_disconnected is not None and await is_disconnected():
            raise ChatError("CHAT_CLIENT_DISCONNECTED", "client disconnected before the document could be saved", generation_id=generation_id)

    if not isinstance(request, dict) or set(request) - ALLOWED_CHAT_KEYS:
        raise ChatError("CHAT_REQUEST_INVALID")
    mode = request.get("mode")
    if mode not in {"generate", "patch"} or not isinstance(request.get("message"), str) or not request["message"].strip():
        raise ChatError("CHAT_REQUEST_INVALID")
    if request.get("schemeId") != scheme.scheme_id:
        raise ChatError("SCHEME_MISMATCH")
    active_manifest = manifest if manifest is not None else scheme.manifest()
    generation_id = str(uuid4())
    expected_revision = request.get("documentRevision")
    if type(expected_revision) is not int or expected_revision < 0:
        raise ChatError("DOCUMENT_REVISION_INVALID", generation_id=generation_id)
    current: dict[str, Any] | None = None
    conversation_id = request.get("conversationId")
    if conversation_id:
        try:
            current = store.get(str(conversation_id))
        except (KeyError, OSError, ValueError):
            current = None
    current_was_loaded = current is not None
    if current is not None and int(current.get("documentRevision", current.get("revision", 0))) != expected_revision:
        raise ChatError("DOCUMENT_REVISION_CONFLICT", "document revision conflict", generation_id=generation_id)
    if current is not None and current.get("schemeId") != scheme.scheme_id:
        raise ChatError("SCHEME_MISMATCH", generation_id=generation_id)
    raw_history = request.get("messages", [])
    if not isinstance(raw_history, list) or len(raw_history) > 20:
        raise ChatError("CHAT_HISTORY_INVALID", generation_id=generation_id)
    history = [
        {"role": item["role"], "content": item["content"][:4000]}
        for item in raw_history
        if isinstance(item, dict)
        and item.get("role") in {"user", "assistant"}
        and isinstance(item.get("content"), str)
    ]
    if current is None and mode == "patch":
        raise ChatError("DOCUMENT_REQUIRED", generation_id=generation_id)
    if current is None:
        current = generate(active_manifest)
        expected_revision = 0
    if gateway is None:
        if mode == "patch":
            return {
                "generationId": generation_id,
                "conversationId": str(current["bindingSpec"]["documentId"]),
                "documentRevision": int(current.get("documentRevision", expected_revision)),
                "messages": [{"role": "assistant", "content": "本机未配置内网模型网关，无法执行自然语言增量微调，原文档保持不变。"}],
                "documentPatch": None,
                "bindings": current["bindingSpec"],
                "repairRounds": 0,
                "validation": {"valid": True, "stages": 4},
                "explanation": "本机无可用网关，增量微调未修改原文档。",
                "generator": "rules",
            }
        fallback = generate(active_manifest)
        if current_was_loaded:
            fallback["bindingSpec"]["documentId"] = str(current["bindingSpec"]["documentId"])
            fallback["bindingSpec"]["revision"] = int(current.get("documentRevision", 0)) + 1
            expected_store_revision: int | None = int(current.get("documentRevision", 0))
        else:
            try:
                existing = store.get(str(fallback["bindingSpec"]["documentId"]))
            except StoreError:
                existing = None
            expected_store_revision = int(existing["documentRevision"]) if existing else None
            if existing:
                fallback["bindingSpec"]["revision"] = int(existing["documentRevision"]) + 1
        _validate(fallback, active_manifest)
        saved, document = await _save_candidate(store, fallback, expected_store_revision, summary="offline fallback", publish=publish)
        return {"generationId": generation_id, "conversationId": saved["documentId"], "documentRevision": document["documentRevision"], "messages": [{"role": "assistant", "content": "已使用本机规则生成器创建三工位默认页面。"}], "documentPatch": None, "bindings": document["bindingSpec"], "repairRounds": 0, "validation": {"valid": True, "stages": 4}, "explanation": "本机无可用网关，使用规则生成器。", "generator": "rules"}
    if mode == "patch":
        minimal_example = json.dumps(
            {
                "documentPatch": [{
                    "op": "replaceProps",
                    "targetComponentId": "kpi-1",
                    "expectedDocumentRevision": expected_revision,
                    "props": {"label": "产线A"},
                }],
                "explanation": "已更新标题",
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        system_prompt = (
            "你是受限的 A2UI 文档改单器。只返回一个 JSON 对象，不要 Markdown、代码围栏、前后解释或 a2ui.updateComponents 包装。"
            "顶层必须含 documentPatch 数组，可选 explanation 字符串。每个操作必须且只能使用对应字段。"
            "replaceProps: {op,targetComponentId,expectedDocumentRevision,props}; "
            "addComponent: {op,targetComponentId,expectedDocumentRevision,component,gridItem}; "
            "removeComponent: {op,targetComponentId,expectedDocumentRevision}; "
            "replaceBinding: {op,targetComponentId,expectedDocumentRevision,binding}; "
            "moveGridItem: {op,targetComponentId,expectedDocumentRevision,x,y}; "
            "resizeGridItem: {op,targetComponentId,expectedDocumentRevision,w,h}. "
            f"当前 expectedDocumentRevision={expected_revision}。最小合法示例：{minimal_example}。"
            "只改用户指定的组件与属性，保留其他数据。禁止秘密、路径、网络 URL、stats.clear 和角色升级。"
        )
    else:
        system_prompt = "Return one JSON object only. Never emit secrets, paths, network URLs, stats.clear, or role changes."
    context = _context(active_manifest, current, request["message"], expected_revision, scheme.project.get("name", ""), history, mode=mode)
    messages = [{"role": "system", "content": system_prompt}, {"role": "user", "content": context}]
    last_error = "MODEL_INVALID_RESPONSE"
    model_request_count = 0
    total_prompt_bytes = 0
    total_prompt_tokens = 0
    prompt_tokens_reported = False
    for repair_round in range(CHAT_MAX_REPAIR_ROUNDS + 1):
        try:
            remaining = ensure_budget()
            bounded_gateway = replace(gateway, timeout_seconds=min(gateway.timeout_seconds, remaining))
            model_request_count += 1
            total_prompt_bytes += sum(len(item["content"].encode()) for item in messages)
            attempt_started = monotonic()
            try:
                async with asyncio.timeout(remaining):
                    completion = await complete(bounded_gateway, messages)
            except TimeoutError as exc:
                _LOGGER.warning(
                    "LLM chat attempt failed code=GATEWAY_TIMEOUT status=none elapsed_ms=%s detail=chat total budget exhausted",
                    round((monotonic() - attempt_started) * 1000),
                )
                raise ChatError("GATEWAY_TIMEOUT", "model generation exceeded the total chat time budget") from exc
            if is_disconnected is not None and await is_disconnected():
                raise ChatError("CHAT_CLIENT_DISCONNECTED", "client disconnected during model generation", generation_id=generation_id)
            ensure_budget()
            usage = completion.get("usage")
            prompt_tokens = usage.get("prompt_tokens") if isinstance(usage, dict) else None
            if type(prompt_tokens) is int and prompt_tokens >= 0:
                total_prompt_tokens += prompt_tokens
                prompt_tokens_reported = True
            candidate_json = _json_content(completion)
            generation_meta: dict[str, int] = {
                "modelRequests": model_request_count,
                "totalPromptBytes": total_prompt_bytes,
                "initialPromptBytes": len(system_prompt.encode()) + len(context.encode()),
            }
            if prompt_tokens_reported:
                generation_meta["promptTokens"] = total_prompt_tokens
            if mode == "generate":
                binding_spec = candidate_json.get("bindingSpec", {})
                if not isinstance(binding_spec, dict):
                    raise ChatError("BINDING_SCHEMA")
                binding_spec = dict(binding_spec)
                binding_spec["documentId"] = str(current["bindingSpec"]["documentId"]) if current_was_loaded and current else str(uuid4())
                binding_spec["revision"] = int(current.get("documentRevision", 0)) + 1 if current_was_loaded and current else 1
                candidate = {"schemeId": scheme.scheme_id, "name": _safe_name(candidate_json.get("name", "UIAgent 页面")), "a2uiDocument": sanitize(candidate_json.get("a2uiDocument", candidate_json)), "bindingSpec": sanitize(binding_spec), "expectedSchemeRevision": active_manifest["schemeRevision"], "generator": "llm", "templateVersion": "1.0", "catalogVersion": "1.0"}
                _validate(candidate, active_manifest)
                await ensure_save_allowed()
                saved, document = await _save_candidate(store, candidate, int(current["documentRevision"]) if current_was_loaded and current else None, summary="agent generate", publish=publish)
                return {"generationId": generation_id, "conversationId": saved["documentId"], "documentRevision": document["documentRevision"], "messages": [{"role": "assistant", "content": str(candidate_json.get("explanation", "页面已生成。"))}], "documentPatch": None, "bindings": document["bindingSpec"], "repairRounds": repair_round, "validation": {"valid": True, "stages": 4}, "explanation": str(candidate_json.get("explanation", "页面已生成。"))[:500], "generator": "llm", "generationMeta": generation_meta}
            raw_patch = candidate_json.get("documentPatch", candidate_json.get("patch"))
            if not isinstance(raw_patch, list):
                code = "PROTOCOL_SCHEMA" if any(key in candidate_json for key in ("a2ui", "type", "status", "surfaceId")) else "PATCH_SCHEMA"
                raise ChatError(code, "patch response must contain a top-level documentPatch operation array")
            document, binding_spec = apply_patch(current["a2uiDocument"], current["bindingSpec"], raw_patch, expected_revision)
            candidate = {
                **{key: value for key, value in current.items() if key in ALLOWED},
                "a2uiDocument": document,
                "bindingSpec": binding_spec,
                "expectedSchemeRevision": active_manifest["schemeRevision"],
                "generator": "llm",
            }
            candidate["a2uiDocument"] = sanitize(candidate["a2uiDocument"])
            candidate["bindingSpec"] = sanitize(candidate["bindingSpec"])
            _validate(candidate, active_manifest)
            await ensure_save_allowed()
            saved, stored = await _save_candidate(store, candidate, expected_revision, summary="agent patch", publish=publish)
            return {"generationId": generation_id, "conversationId": saved["documentId"], "documentRevision": stored["documentRevision"], "messages": [{"role": "assistant", "content": str(candidate_json.get("explanation", "页面已更新。"))}], "documentPatch": raw_patch, "bindings": stored["bindingSpec"], "repairRounds": repair_round, "validation": {"valid": True, "stages": 4}, "explanation": str(candidate_json.get("explanation", "页面已更新。"))[:500], "generator": "llm", "generationMeta": generation_meta}
        except GatewayError as exc:
            raise ChatError(exc.code, "gateway request failed", generation_id=generation_id, repair_rounds=repair_round) from exc
        except (ChatError, DocumentInvalid) as exc:
            last_error = getattr(exc, "code", "DOCUMENT_INVALID")
            if last_error == "DOCUMENT_REVISION_CONFLICT":
                raise ChatError(last_error, "document revision conflict", generation_id=generation_id, repair_rounds=repair_round) from exc
            if last_error == "GATEWAY_TIMEOUT":
                raise ChatError(last_error, "model generation exceeded the total chat time budget", generation_id=generation_id, repair_rounds=repair_round) from exc
            if last_error == "CHAT_CLIENT_DISCONNECTED":
                raise ChatError(last_error, "client disconnected before the document could be saved", generation_id=generation_id, repair_rounds=repair_round) from exc
            if repair_round >= CHAT_MAX_REPAIR_ROUNDS:
                break
            pointer = exc.path if isinstance(exc, DocumentInvalid) else "/"
            description = exc.message if isinstance(exc, (ChatError, DocumentInvalid)) else "candidate output failed validation"
            editable_schema = _editable_schema_feedback(current["a2uiDocument"], pointer) if mode == "patch" and current is not None else []
            messages.extend([
                {"role": "assistant", "content": "前一版输出未通过校验。"},
                {
                    "role": "user",
                    "content": json.dumps(
                        {
                            "errorCode": last_error,
                            "jsonPointer": pointer[:200],
                            "description": description[:500],
                            "requiredCorrection": "重新输出符合 system 契约的单个 JSON 对象，并将操作列表放在顶层 documentPatch 字段。",
                            "allowedCorrections": sorted(ALLOWED_PATCHES),
                            "editableSchema": editable_schema,
                        },
                        ensure_ascii=True,
                    ),
                },
            ])
    raise ChatError(last_error, "model output failed validation", generation_id=generation_id, repair_rounds=CHAT_MAX_REPAIR_ROUNDS)
