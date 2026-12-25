from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from uiagent.a2ui.generator import generate
from uiagent.agent import chat as chat_module
from uiagent.agent.chat import ChatError, _context, _json_content
from uiagent.agent.gateway import parse_settings
from uiagent.documents.store import DocumentStore
from uiagent.schemes import import_scheme

SAMPLE = Path(__file__).parents[2] / "examples/02_定子_全局触发_TCP_算法示例版.improject"


def _document_store(tmp_path: Path) -> tuple[Any, dict[str, Any], DocumentStore, dict[str, Any]]:
    scheme = import_scheme(SAMPLE)
    manifest = scheme.manifest()
    document = generate(manifest)
    target = next(item for item in document["a2uiDocument"]["createSurface"]["components"] if item.get("component") == "KpiMetricTile")
    target["label"] = "合格数"
    store = DocumentStore(tmp_path / "documents.sqlite3")
    saved = store.save(document, None, operator="test", summary="fixture")
    current = store.get(saved["documentId"])
    return scheme, manifest, store, current


def test_patch_context_for_large_manifest_is_compact_and_keeps_target_and_schema(tmp_path: Path) -> None:
    scheme, manifest, _, current = _document_store(tmp_path)
    message = "把合格指标卡片的标题文字改为产线A"
    old_context = _context(manifest, current, message, 1, scheme.project.get("name", ""), [])
    patch_context = _context(manifest, current, message, 1, scheme.project.get("name", ""), [], mode="patch")

    assert len(manifest["nodes"]) >= 50
    assert len(patch_context.encode()) < 100_000
    assert len(patch_context.encode()) < len(old_context.encode()) // 5
    compact = json.loads(patch_context)
    target = next(item for item in current["a2uiDocument"]["createSurface"]["components"] if item.get("label") == "合格数")
    assert any(item["id"] == target["id"] for item in compact["componentIndex"])
    assert any(item["props"].get("label") == "合格数" for item in compact["targetComponents"])
    assert "label" in compact["editableCatalog"]["KpiMetricTile"]["properties"]
    assert "catalogSchema" not in compact and "a2uiDocument" not in compact


def test_patch_context_routes_button_and_confirmation_property_requests(tmp_path: Path) -> None:
    _scheme, manifest, _, current = _document_store(tmp_path)
    components = current["a2uiDocument"]["createSurface"]["components"]
    button = next(item for item in components if item["component"] == "TriggerButton")

    rounded = json.loads(_context(manifest, current, "把按钮边框圆角改成 12", 1, "sample", [], mode="patch"))
    assert any(item["id"] == button["id"] for item in rounded["targetComponents"])
    assert "TriggerButton" in rounded["editableCatalog"]
    assert {"action", "confirm", "disabled", "variant"} <= set(rounded["editableCatalog"]["TriggerButton"]["properties"])
    assert rounded["editableCatalog"]["TriggerButton"]["properties"]["action"]["properties"]["event"]["properties"]["name"]["const"] == "trigger.run"
    assert "borderRadius" in rounded["unavailableRequestedProperties"]

    confirmation = json.loads(_context(manifest, current, "把确认弹窗关掉", 1, "sample", [], mode="patch"))
    confirmed_target = next(item for item in confirmation["targetComponents"] if item["id"] == button["id"])
    assert confirmed_target["props"].get("confirm") is not None
    assert "confirm" in confirmed_target["propertyMatches"]

    variant = json.loads(_context(manifest, current, "把检测按钮的样式改为次要", 1, "sample", [], mode="patch"))
    assert any(item["id"] == button["id"] and "variant" in item["propertyMatches"] for item in variant["targetComponents"])


def test_patch_context_selects_badge_without_table_false_positive(tmp_path: Path) -> None:
    _scheme, manifest, _, current = _document_store(tmp_path)
    context = json.loads(_context(manifest, current, "把通信状态徽章文字改成离线", 1, "sample", [], mode="patch"))

    assert any(item["type"] == "CommStatusBadge" for item in context["targetComponents"])
    assert all(item["type"] != "InspectionTable" for item in context["targetComponents"])
    assert {kind for kind in context["editableCatalog"]} == {
        component["component"] for component in current["a2uiDocument"]["createSurface"]["components"]
    }


def test_patch_context_keeps_complete_target_arrays(tmp_path: Path) -> None:
    _scheme, manifest, _, current = _document_store(tmp_path)
    chart = next(item for item in current["a2uiDocument"]["createSurface"]["components"] if item["component"] == "TrendChart")
    chart["series"] = [
        {"name": f"series-{index}", "color": "#112233", "points": [{"x": 0, "y": index}]}
        for index in range(6)
    ]
    context = json.loads(_context(manifest, current, "把趋势图标题改为产线趋势", 1, "sample", [], mode="patch"))

    target = next(item for item in context["targetComponents"] if item["id"] == chart["id"])
    assert len(target["props"]["series"]) == 6
    series_schema = context["editableCatalog"]["TrendChart"]["properties"]["series"]
    array_schema = next(item for item in series_schema["anyOf"] if item.get("type") == "array")
    assert set(array_schema["items"]["properties"]) == {"name", "color", "points"}


def test_patch_protocol_wrapper_repairs_and_fenced_json_is_accepted(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    scheme, manifest, store, current = _document_store(tmp_path)
    target = next(item for item in current["a2uiDocument"]["createSurface"]["components"] if item.get("label") == "合格数")
    repair_messages: list[list[dict[str, str]]] = []
    outputs = [
        {"choices": [{"message": {"content": json.dumps({"type": "patch", "status": "ok", "a2ui": {"updateComponents": []}})}}]},
        {"choices": [{"message": {"content": "```json\n" + json.dumps({"documentPatch": [{"op": "replaceProps", "targetComponentId": target["id"], "expectedDocumentRevision": 1, "props": {"label": "产线A"}}]}, ensure_ascii=False) + "\n```"}}]},
    ]

    async def complete(settings: Any, messages: list[dict[str, str]]) -> dict[str, Any]:
        del settings
        repair_messages.append(messages)
        return outputs.pop(0)

    monkeypatch.setattr(chat_module, "complete", complete)
    gateway = parse_settings("https://gateway.example/v1", "model", "test-key", ["gateway.example"])
    result = asyncio.run(chat_module.chat(
        scheme,
        store,
        {"schemeId": scheme.scheme_id, "conversationId": current["documentId"], "message": "把合格指标卡片标题改为产线A", "documentRevision": 1, "mode": "patch"},
        gateway,
        manifest=manifest,
    ))

    assert result["repairRounds"] == 1
    assert result["documentRevision"] == 2
    assert result["generationMeta"]["modelRequests"] == 2
    assert result["generationMeta"]["initialPromptBytes"] < 100_000
    assert store.get(current["documentId"])["a2uiDocument"]["createSurface"]["components"]
    feedback = repair_messages[1][-1]["content"]
    assert "PROTOCOL_SCHEMA" in feedback
    assert "documentPatch" in feedback
    assert _json_content({"choices": [{"message": {"content": "```json\n{\"ok\":true}\n```"}}]}) == {"ok": True}


def test_extra_component_property_feedback_contains_schema_and_repairs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    scheme, manifest, store, current = _document_store(tmp_path)
    button = next(item for item in current["a2uiDocument"]["createSurface"]["components"] if item["component"] == "TriggerButton")
    messages_seen: list[list[dict[str, str]]] = []
    outputs = [
        {"choices": [{"message": {"content": json.dumps({"documentPatch": [{"op": "replaceProps", "targetComponentId": button["id"], "expectedDocumentRevision": 1, "props": {"notInCatalog": True}}]})}}]},
        {"choices": [{"message": {"content": json.dumps({"documentPatch": [{"op": "replaceProps", "targetComponentId": button["id"], "expectedDocumentRevision": 1, "props": {"disabled": False}}]})}}]},
    ]

    async def complete(settings: Any, messages: list[dict[str, str]]) -> dict[str, Any]:
        del settings
        messages_seen.append(messages)
        return outputs.pop(0)

    monkeypatch.setattr(chat_module, "complete", complete)
    gateway = parse_settings("https://gateway.example/v1", "model", "test-key", ["gateway.example"])
    result = asyncio.run(chat_module.chat(
        scheme,
        store,
        {"schemeId": scheme.scheme_id, "conversationId": current["documentId"], "message": "禁用按钮", "documentRevision": 1, "mode": "patch"},
        gateway,
        manifest=manifest,
    ))

    assert result["repairRounds"] == 1
    feedback = messages_seen[1][-1]["content"]
    assert "notInCatalog" in feedback
    assert "editableSchema" in feedback
    assert "variant" in feedback and "confirm" in feedback
    assert store.get(current["documentId"])["documentRevision"] == 2


def test_chat_total_budget_exhaustion_does_not_save_candidate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    scheme, manifest, store, current = _document_store(tmp_path)
    monkeypatch.setenv("UIAGENT_AGENT_CHAT_TOTAL_TIMEOUT_SECONDS", "0.05")

    async def slow_complete(settings: Any, messages: list[dict[str, str]]) -> dict[str, Any]:
        del settings, messages
        await asyncio.sleep(0.2)
        return {"choices": [{"message": {"content": "{}"}}]}

    monkeypatch.setattr(chat_module, "complete", slow_complete)
    gateway = parse_settings("https://gateway.example/v1", "model", "test-key", ["gateway.example"], timeout_seconds=50)
    with pytest.raises(ChatError) as timeout_error:
        asyncio.run(chat_module.chat(
            scheme,
            store,
            {"schemeId": scheme.scheme_id, "conversationId": current["documentId"], "message": "把合格标题改为产线A", "documentRevision": 1, "mode": "patch"},
            gateway,
            manifest=manifest,
        ))
    assert timeout_error.value.code == "GATEWAY_TIMEOUT"
    assert store.get(current["documentId"])["documentRevision"] == 1


def test_chat_client_disconnect_before_save_does_not_create_new_revision(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    scheme, manifest, store, current = _document_store(tmp_path)
    target = next(item for item in current["a2uiDocument"]["createSurface"]["components"] if item.get("label") == "合格数")

    async def complete(settings: Any, messages: list[dict[str, str]]) -> dict[str, Any]:
        del settings, messages
        payload = {"documentPatch": [{"op": "replaceProps", "targetComponentId": target["id"], "expectedDocumentRevision": 1, "props": {"label": "产线A"}}]}
        return {"choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}}]}

    async def disconnected() -> bool:
        return True

    monkeypatch.setattr(chat_module, "complete", complete)
    gateway = parse_settings("https://gateway.example/v1", "model", "test-key", ["gateway.example"])
    with pytest.raises(ChatError) as disconnect_error:
        asyncio.run(chat_module.chat(
            scheme,
            store,
            {"schemeId": scheme.scheme_id, "conversationId": current["documentId"], "message": "把合格标题改为产线A", "documentRevision": 1, "mode": "patch"},
            gateway,
            manifest=manifest,
            is_disconnected=disconnected,
        ))
    assert disconnect_error.value.code == "CHAT_CLIENT_DISCONNECTED"
    assert store.get(current["documentId"])["documentRevision"] == 1


def test_disconnect_after_invalid_response_prevents_paid_repair_request(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    scheme, manifest, store, current = _document_store(tmp_path)
    calls = 0

    async def invalid_complete(settings: Any, messages: list[dict[str, str]]) -> dict[str, Any]:
        nonlocal calls
        del settings, messages
        calls += 1
        return {"choices": [{"message": {"content": "not json"}}]}

    async def disconnected() -> bool:
        return True

    monkeypatch.setattr(chat_module, "complete", invalid_complete)
    gateway = parse_settings("https://gateway.example/v1", "model", "test-key", ["gateway.example"])
    with pytest.raises(ChatError) as disconnect_error:
        asyncio.run(chat_module.chat(
            scheme,
            store,
            {"schemeId": scheme.scheme_id, "conversationId": current["documentId"], "message": "改标题", "documentRevision": 1, "mode": "patch"},
            gateway,
            manifest=manifest,
            is_disconnected=disconnected,
        ))
    assert disconnect_error.value.code == "CHAT_CLIENT_DISCONNECTED"
    assert calls == 1
    assert store.get(current["documentId"])["documentRevision"] == 1
