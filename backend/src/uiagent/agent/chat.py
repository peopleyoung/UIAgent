from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from copy import deepcopy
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


def _context(manifest: dict[str, Any], document: dict[str, Any], message: str, revision: int, display_name: object, history: list[dict[str, str]]) -> str:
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
        raise ChatError("MODEL_INVALID_RESPONSE")
    raw = content.encode()
    if len(raw) > MAX_OUTPUT_BYTES:
        raise ChatError("MODEL_OUTPUT_LIMIT")
    try:
        value = json.loads(content)
    except (TypeError, ValueError) as exc:
        raise ChatError("MODEL_INVALID_JSON") from exc
    if not isinstance(value, dict):
        raise ChatError("MODEL_INVALID_JSON")
    return value


def _component_by_id(document: dict[str, Any], component_id: str) -> dict[str, Any] | None:
    return next((c for c in document["createSurface"]["components"] if c.get("id") == component_id), None)


def apply_patch(document: dict[str, Any], binding_spec: dict[str, Any], patch: list[dict[str, Any]], expected_revision: int) -> tuple[dict[str, Any], dict[str, Any]]:
    if len(patch) > MAX_ACTIONS or len(json.dumps(patch, ensure_ascii=False).encode()) > MAX_OUTPUT_BYTES:
        raise ChatError("PATCH_OUTPUT_LIMIT")
    updated = deepcopy(document)
    updated_bindings = deepcopy(binding_spec)
    components = updated["createSurface"]["components"]
    items = next(c["items"] for c in components if c.get("id") == "root")
    for operation in patch:
        kind = operation.get("op")
        target = operation.get("targetComponentId")
        if kind not in ALLOWED_PATCHES or not isinstance(target, str) or type(operation.get("expectedDocumentRevision")) is not int or operation["expectedDocumentRevision"] != expected_revision:
            raise ChatError("PATCH_SCHEMA")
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
            raise ChatError("PATCH_SCHEMA")
        current = _component_by_id(updated, target)
        if kind == "addComponent":
            component = operation.get("component")
            grid_item = operation.get("gridItem")
            if target != "root" or not isinstance(component, dict) or not isinstance(grid_item, dict) or grid_item.get("componentId") != component.get("id") or _component_by_id(updated, str(component.get("id"))) is not None:
                raise ChatError("PATCH_COMPONENT")
            components.append(deepcopy(component))
            items.append(deepcopy(grid_item))
        elif current is None:
            raise ChatError("PATCH_TARGET")
        elif kind == "replaceProps":
            props = operation.get("props")
            if not isinstance(props, dict) or any(key in {"id", "component", "@catalogId"} for key in props):
                raise ChatError("PATCH_PROPS")
            current.update(deepcopy(props))
        elif kind == "removeComponent":
            if target == "root":
                raise ChatError("PATCH_ROOT")
            components.remove(current)
            items[:] = [item for item in items if item.get("componentId") != target]
            updated_bindings["bindings"] = [item for item in updated_bindings.get("bindings", []) if item.get("componentId") != target]
            updated_bindings["actions"] = [item for item in updated_bindings.get("actions", []) if item.get("componentId") != target]
            updated_bindings["paramBindings"] = [item for item in updated_bindings.get("paramBindings", []) if item.get("componentId") != target]
        elif kind == "replaceBinding":
            binding = operation.get("binding")
            if not isinstance(binding, dict):
                raise ChatError("PATCH_BINDING")
            binding_id = binding.get("id")
            index = next((i for i, item in enumerate(updated_bindings.get("bindings", [])) if item.get("id") == binding_id), None)
            if index is None or binding.get("componentId") != target:
                raise ChatError("PATCH_BINDING")
            updated_bindings["bindings"][index] = deepcopy(binding)
        elif kind in {"moveGridItem", "resizeGridItem"}:
            grid = next((item for item in items if item.get("componentId") == target), None)
            fields = ("x", "y") if kind == "moveGridItem" else ("w", "h")
            if grid is None or any(type(operation.get(field)) is not int or operation[field] < 0 for field in fields):
                raise ChatError("PATCH_GRID")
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
) -> dict[str, Any]:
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
    messages = [{"role": "system", "content": "Return one JSON object only. Never emit secrets, paths, network URLs, stats.clear, or role changes."}, {"role": "user", "content": _context(active_manifest, current, request["message"], expected_revision, scheme.project.get("name", ""), history)}]
    last_error = "MODEL_INVALID_RESPONSE"
    for repair_round in range(3):
        try:
            candidate_json = _json_content(await complete(gateway, messages))
            if mode == "generate":
                binding_spec = candidate_json.get("bindingSpec", {})
                if not isinstance(binding_spec, dict):
                    raise ChatError("BINDING_SCHEMA")
                binding_spec = dict(binding_spec)
                binding_spec["documentId"] = str(current["bindingSpec"]["documentId"]) if current_was_loaded and current else str(uuid4())
                binding_spec["revision"] = int(current.get("documentRevision", 0)) + 1 if current_was_loaded and current else 1
                candidate = {"schemeId": scheme.scheme_id, "name": _safe_name(candidate_json.get("name", "UIAgent 页面")), "a2uiDocument": sanitize(candidate_json.get("a2uiDocument", candidate_json)), "bindingSpec": sanitize(binding_spec), "expectedSchemeRevision": active_manifest["schemeRevision"], "generator": "llm", "templateVersion": "1.0", "catalogVersion": "1.0"}
                _validate(candidate, active_manifest)
                saved, document = await _save_candidate(store, candidate, int(current["documentRevision"]) if current_was_loaded and current else None, summary="agent generate", publish=publish)
                return {"generationId": generation_id, "conversationId": saved["documentId"], "documentRevision": document["documentRevision"], "messages": [{"role": "assistant", "content": str(candidate_json.get("explanation", "页面已生成。"))}], "documentPatch": None, "bindings": document["bindingSpec"], "repairRounds": repair_round, "validation": {"valid": True, "stages": 4}, "explanation": str(candidate_json.get("explanation", "页面已生成。"))[:500], "generator": "llm"}
            raw_patch = candidate_json.get("documentPatch", candidate_json.get("patch"))
            if not isinstance(raw_patch, list):
                raise ChatError("PATCH_SCHEMA")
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
            saved, stored = await _save_candidate(store, candidate, expected_revision, summary="agent patch", publish=publish)
            return {"generationId": generation_id, "conversationId": saved["documentId"], "documentRevision": stored["documentRevision"], "messages": [{"role": "assistant", "content": str(candidate_json.get("explanation", "页面已更新。"))}], "documentPatch": raw_patch, "bindings": stored["bindingSpec"], "repairRounds": repair_round, "validation": {"valid": True, "stages": 4}, "explanation": str(candidate_json.get("explanation", "页面已更新。"))[:500], "generator": "llm"}
        except GatewayError as exc:
            raise ChatError(exc.code, "gateway request failed", generation_id=generation_id, repair_rounds=repair_round) from exc
        except (ChatError, DocumentInvalid) as exc:
            last_error = getattr(exc, "code", "DOCUMENT_INVALID")
            if last_error == "DOCUMENT_REVISION_CONFLICT":
                raise ChatError(last_error, "document revision conflict", generation_id=generation_id, repair_rounds=repair_round) from exc
            if repair_round == 2:
                break
            pointer = exc.path if isinstance(exc, DocumentInvalid) else "/"
            messages.extend([
                {"role": "assistant", "content": "{}"},
                {
                    "role": "user",
                    "content": json.dumps(
                        {
                            "errorCode": last_error,
                            "jsonPointer": pointer[:200],
                            "description": "candidate output failed a document or action policy check",
                            "allowedCorrections": sorted(ALLOWED_PATCHES),
                        },
                        ensure_ascii=True,
                    ),
                },
            ])
    raise ChatError(last_error, "model output failed validation", generation_id=generation_id, repair_rounds=2)
