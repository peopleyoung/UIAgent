"""大模型网关与看板编排测试：主机白名单（SSRF）、错误码、密钥不外泄、官方解析 + 双重校验与重试。"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from conftest import build_settings, import_example, manifest_of
from uiagent.a2ui.catalog import A2uiError
from uiagent.a2ui.protocol import board_document
from uiagent.config import Settings
from uiagent.llm.gateway import LlmError, LlmGateway
from uiagent.llm.intent import build_manifest_digest, summarize_board
from uiagent.llm.orchestrator import INTENT_RETRY_SKELETON, INTENT_RULES, BoardOrchestrator

API = "/api/v1"
SECRET = "sk-test-do-not-print"
INTENT_MANIFEST: dict[str, Any] = {
    "flows": [
        {
            "id": "f1",
            "name": "焊接面",
            "nodes": [
                {
                    "id": "n_bin",
                    "opId": "indusmind.binarization",
                    "displayName": "二值化 1",
                    "inputPorts": [{"id": "image", "label": "输入图", "valueType": "image"}],
                    "outputPorts": [{"id": "image", "label": "二值图", "valueType": "image"}],
                    "intermediatePorts": [{"id": "mask", "label": "前景掩膜", "valueType": "image"}],
                },
                {
                    "id": "n_cc",
                    "opId": "indusmind.connected-components",
                    "displayName": "连通域分析 1",
                    "inputPorts": [{"id": "image", "label": "输入图", "valueType": "image"}],
                    "outputPorts": [{"id": "regions", "label": "区域列表", "valueType": "regions"}],
                    "intermediatePorts": [],
                },
                {
                    "id": "n_judge",
                    "opId": "indusmind.condition",
                    "displayName": "条件判定 2",
                    "inputPorts": [{"id": "integer1", "label": "输入", "valueType": "integer"}],
                    "outputPorts": [{"id": "ok_ng", "label": "判定结果", "valueType": "boolean"}],
                    "intermediatePorts": [],
                },
            ],
        }
    ],
    "queues": [{"id": "dq-weld", "name": "焊接面结果队列"}],
    "globals": [{"name": "ProductTotal", "type": "int"}, {"name": "ProductOK", "type": "int"}],
}
HOST = "gateway.local"
BASE_URL = f"https://{HOST}/v1"


def settings_for(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "llm_base_url": BASE_URL,
        "llm_api_key": SECRET,
        "llm_model": "test-model",
        "llm_allowed_hosts": (HOST,),
        "llm_timeout_s": 5,
        "llm_max_tokens": 256,
    }
    values.update(overrides)
    return build_settings(tmp_path, **values)


def transport(handler: Any) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def chat_body(content: str, **extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": "test-model",
        "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
    }
    body.update(extra)
    return body


def intent_text(payload: dict[str, Any], *, fence: bool = False, prose: str = "") -> str:
    body = json.dumps(payload, ensure_ascii=False)
    return f"{prose}```json\n{body}\n```" if fence else f"{prose}{body}"


def add_image_intent() -> dict[str, Any]:
    return {
        "reply": "已新增二值化图像。",
        "ops": [{"op": "add", "widget": {"kind": "image", "flow": "焊接面", "node": "二值化 1"}}],
    }


def base_board() -> dict[str, Any]:
    return board_document(
        [
            {"id": "root", "component": "BoardGrid", "columns": 12, "rowHeight": 96, "children": ["kpi_total"]},
            {
                "id": "kpi_total",
                "component": "KpiValue",
                "label": "产品总数",
                "value": {"@path": "/live/globals/ProductTotal"},
                "unit": "件",
                "tone": "neutral",
                "layout": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
        ],
        title="UIAgent 默认看板",
    )


def broken_board() -> dict[str, Any]:
    """带一条清单里不存在的全局绑定：只要没把它删掉，整份看板就过不了校验。"""
    document = base_board()
    document["components"][0]["children"] = ["kpi_total", "kpi_ghost"]
    document["components"].append(
        {
            "id": "kpi_ghost",
            "component": "KpiValue",
            "label": "幽灵",
            "value": {"@path": "/live/globals/NotExist"},
            "unit": "件",
            "tone": "neutral",
            "layout": {"x": 3, "y": 0, "w": 3, "h": 2},
        }
    )
    return document


# --------------------------------------------------------------------------- 网关配置与 SSRF


def test_endpoint_appends_chat_completions(tmp_path: Path) -> None:
    gateway = LlmGateway(settings_for(tmp_path))
    assert gateway.endpoint() == f"{BASE_URL}/chat/completions"
    assert LlmGateway(settings_for(tmp_path, llm_base_url=f"{BASE_URL}/chat/completions")).endpoint() == (
        f"{BASE_URL}/chat/completions"
    )


def test_endpoint_requires_base_url(tmp_path: Path) -> None:
    gateway = LlmGateway(settings_for(tmp_path, llm_base_url=""))
    with pytest.raises(LlmError) as excinfo:
        gateway.endpoint()
    assert excinfo.value.code == "LLM_NOT_CONFIGURED"


def test_host_allowlist_is_fail_closed(tmp_path: Path) -> None:
    gateway = LlmGateway(settings_for(tmp_path, llm_allowed_hosts=()))
    with pytest.raises(LlmError) as excinfo:
        gateway.chat([{"role": "user", "content": "hi"}])
    assert excinfo.value.code == "LLM_HOST_NOT_ALLOWED"


def test_host_not_in_allowlist_is_rejected(tmp_path: Path) -> None:
    gateway = LlmGateway(settings_for(tmp_path, llm_base_url="https://evil.example/v1"))
    with pytest.raises(LlmError) as excinfo:
        gateway.chat([{"role": "user", "content": "hi"}])
    assert excinfo.value.code == "LLM_HOST_NOT_ALLOWED"
    assert excinfo.value.details["allowed"] == [HOST]


def test_unsupported_scheme_is_rejected(tmp_path: Path) -> None:
    gateway = LlmGateway(settings_for(tmp_path, llm_base_url=f"ftp://{HOST}/v1"))
    with pytest.raises(LlmError) as excinfo:
        gateway.chat([{"role": "user", "content": "hi"}])
    assert excinfo.value.code == "LLM_URL_INVALID"


def test_url_with_credentials_is_rejected(tmp_path: Path) -> None:
    gateway = LlmGateway(settings_for(tmp_path, llm_base_url=f"https://user:pass@{HOST}/v1"))
    with pytest.raises(LlmError) as excinfo:
        gateway.chat([{"role": "user", "content": "hi"}])
    assert excinfo.value.code == "LLM_URL_INVALID"


def test_missing_api_key_is_rejected(tmp_path: Path) -> None:
    gateway = LlmGateway(settings_for(tmp_path, llm_api_key=""))
    with pytest.raises(LlmError) as excinfo:
        gateway.chat([{"role": "user", "content": "hi"}])
    assert excinfo.value.code == "LLM_NOT_CONFIGURED"


def test_configured_flag(tmp_path: Path) -> None:
    assert LlmGateway(settings_for(tmp_path)).configured is True
    assert LlmGateway(settings_for(tmp_path, llm_model="")).configured is False


# --------------------------------------------------------------------------- 网关调用


def test_successful_call_returns_public_fields(tmp_path: Path) -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["payload"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, json=chat_body("OK"))

    gateway = LlmGateway(settings_for(tmp_path), client=transport(handler))
    response = gateway.chat([{"role": "user", "content": "只回复 OK"}], temperature=0.0, max_tokens=64)

    assert seen["url"] == f"{BASE_URL}/chat/completions"
    assert seen["auth"] == f"Bearer {SECRET}"
    assert seen["payload"]["model"] == "test-model"
    assert seen["payload"]["temperature"] == 0.0
    assert seen["payload"]["max_tokens"] == 64
    assert seen["payload"]["stream"] is False

    assert response.content == "OK"
    public = response.to_public_dict()
    assert public["statusCode"] == 200
    assert public["model"] == "test-model"
    assert public["usage"]["total_tokens"] == 18
    assert public["finishReason"] == "stop"
    assert public["latencyMs"] >= 0
    assert SECRET not in json.dumps(public, ensure_ascii=False)


def test_http_error_is_reported_and_body_scrubbed(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text=f"upstream failed with key {SECRET}")

    gateway = LlmGateway(settings_for(tmp_path), client=transport(handler))
    with pytest.raises(LlmError) as excinfo:
        gateway.chat([{"role": "user", "content": "hi"}])
    assert excinfo.value.code == "LLM_HTTP_ERROR"
    assert excinfo.value.details["statusCode"] == 500
    assert SECRET not in excinfo.value.details["body"]
    assert "***" in excinfo.value.details["body"]


def test_non_json_response_is_reported(tmp_path: Path) -> None:
    gateway = LlmGateway(settings_for(tmp_path), client=transport(lambda request: httpx.Response(200, text="<html>")))
    with pytest.raises(LlmError) as excinfo:
        gateway.chat([{"role": "user", "content": "hi"}])
    assert excinfo.value.code == "LLM_BAD_JSON"


def test_empty_choices_is_reported(tmp_path: Path) -> None:
    gateway = LlmGateway(
        settings_for(tmp_path),
        client=transport(lambda request: httpx.Response(200, json={"model": "test-model", "choices": []})),
    )
    with pytest.raises(LlmError) as excinfo:
        gateway.chat([{"role": "user", "content": "hi"}])
    assert excinfo.value.code == "LLM_EMPTY_CHOICES"


def test_empty_content_is_reported(tmp_path: Path) -> None:
    body = chat_body("   ")
    gateway = LlmGateway(settings_for(tmp_path), client=transport(lambda request: httpx.Response(200, json=body)))
    with pytest.raises(LlmError) as excinfo:
        gateway.chat([{"role": "user", "content": "hi"}])
    assert excinfo.value.code == "LLM_EMPTY_CONTENT"
    assert excinfo.value.details["finishReason"] == "stop"


def test_timeout_is_reported(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout", request=request)

    gateway = LlmGateway(settings_for(tmp_path), client=transport(handler))
    with pytest.raises(LlmError) as excinfo:
        gateway.chat([{"role": "user", "content": "hi"}])
    assert excinfo.value.code == "LLM_TIMEOUT"


def test_transport_error_is_reported(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    gateway = LlmGateway(settings_for(tmp_path), client=transport(handler))
    with pytest.raises(LlmError) as excinfo:
        gateway.chat([{"role": "user", "content": "hi"}])
    assert excinfo.value.code == "LLM_TRANSPORT_ERROR"
    assert SECRET not in json.dumps(excinfo.value.details, ensure_ascii=False)


# --------------------------------------------------------------------------- 编排


def test_system_prompt_declares_intent_protocol(tmp_path: Path) -> None:
    prompt = BoardOrchestrator(settings_for(tmp_path)).system_prompt()
    assert prompt == INTENT_RULES
    for token in (
        '"reply"',
        '"ops"',
        '"op":"add"',
        '"op":"remove"',
        '"op":"update"',
        '"op":"replace"',
        '"op":"clear"',
        '"replace":true',
        '"widgets"',
        '"match"',
        "image",
        "okNg",
        "regions",
        "metric",
        "trend",
        "button",
    ):
        assert token in prompt, token
    assert "a2ui-json" not in prompt, "模型不再输出原始 A2UI 消息"


def test_intent_rules_require_node_id_for_param_reset() -> None:
    assert "param.reset" in INTENT_RULES
    assert "param.reset 必须给 node" in INTENT_RULES


def test_build_manifest_digest_keeps_ports_of_every_node() -> None:
    digest = build_manifest_digest(INTENT_MANIFEST)
    assert "[焊接面] id=f1" in digest
    assert "二值化 1 (id=n_bin)" in digest
    assert "image=二值图(image)" in digest
    assert "mask=前景掩膜(image)" in digest
    assert "regions=区域列表(regions)" in digest
    assert "ok_ng=判定结果(boolean)" in digest
    assert "dq-weld=焊接面结果队列" in digest
    assert "ProductTotal(int)" in digest


def test_summarize_board_lists_cards_in_visual_order() -> None:
    summary = summarize_board(base_board(), INTENT_MANIFEST)
    assert "当前看板共 1 张卡片" in summary
    assert "1. id=kpi_total 组件=KpiValue" in summary
    assert "全局 ProductTotal" in summary
    assert "layout={x:0,y:0,w:3,h:2}" in summary
    assert "当前看板为空" in summarize_board(None, INTENT_MANIFEST)


def test_build_messages_include_digest_board_and_feedback(tmp_path: Path) -> None:
    orchestrator = BoardOrchestrator(settings_for(tmp_path))
    messages = orchestrator.build_messages("加一张二值化图", INTENT_MANIFEST, current_board=base_board())
    assert [item["role"] for item in messages] == ["system", "user"]
    user = messages[1]["content"]
    assert "## 可用流程与节点" in user
    assert "## 当前看板" in user
    assert "## 用户指令\n加一张二值化图" in user
    assert "二值化 1 (id=n_bin)" in user
    assert "id=kpi_total" in user

    with_feedback = orchestrator.build_messages(
        "加一张二值化图",
        INTENT_MANIFEST,
        current_board=base_board(),
        feedback={"stage": "validate", "errors": [{"code": "BINDING_TARGET_MISSING"}]},
        previous_output="上一次的输出",
    )
    assert [item["role"] for item in with_feedback] == ["system", "user", "assistant", "user"]
    assert "上一次输出没有通过后端编译/校验" in with_feedback[3]["content"]
    assert "BINDING_TARGET_MISSING" in with_feedback[3]["content"]

    parse_feedback = orchestrator.build_messages(
        "加一张二值化图",
        INTENT_MANIFEST,
        feedback={"stage": "parse", "code": "INTENT_PARSE_FAILED", "message": "没有意图 JSON"},
        previous_output="我不太清楚",
    )
    assert [item["role"] for item in parse_feedback] == ["system", "user", "user"]
    assert INTENT_RETRY_SKELETON in parse_feedback[2]["content"]
    assert "不要输出 A2UI 消息" in parse_feedback[2]["content"]


def test_generate_accepts_valid_intent(tmp_path: Path) -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json=chat_body(intent_text(add_image_intent(), fence=True)))

    orchestrator = BoardOrchestrator(
        settings_for(tmp_path), gateway=LlmGateway(settings_for(tmp_path), client=transport(handler))
    )
    result = orchestrator.generate("加一张二值化图", INTENT_MANIFEST, current_board=base_board())

    assert result["attempts"] == 1
    assert len(calls) == 1
    assert result["validation"]["ok"] is True
    assert result["appliedCount"] == 1
    assert result["unchanged"] is False
    cards = [item for item in result["board"]["components"] if item["id"] != "root"]
    assert len(cards) == 2
    image = next(card for card in cards if card["component"] == "VisionImage")
    assert image["imageUrl"] == {"@path": "/live/nodes/n_bin/outputs/image/imageUrl"}
    assert image["verdict"] == {"@path": "/live/nodes/n_bin/meta/okNg"}
    assert result["board"]["title"] == "UIAgent 默认看板"
    assert result["reply"].startswith("已新增二值化图像。")
    assert result["llm"]["statusCode"] == 200
    assert SECRET not in json.dumps(result, ensure_ascii=False)


def test_generate_keeps_board_unchanged_for_chitchat(tmp_path: Path) -> None:
    orchestrator = BoardOrchestrator(
        settings_for(tmp_path),
        gateway=LlmGateway(
            settings_for(tmp_path),
            client=transport(
                lambda request: httpx.Response(
                    200, json=chat_body(intent_text({"reply": "我可以帮你增删改看板卡片。", "ops": []}))
                )
            ),
        ),
    )
    before = base_board()
    result = orchestrator.generate("你好，你能做什么", INTENT_MANIFEST, current_board=before)

    assert result["unchanged"] is True
    assert result["appliedCount"] == 0
    assert result["board"] is before
    assert result["reply"].startswith("我可以帮你增删改看板卡片。")


def test_generate_retries_once_with_validation_feedback(tmp_path: Path) -> None:
    requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        requests.append(payload)
        if len(requests) == 1:
            content = intent_text(add_image_intent())
        else:
            content = intent_text(
                {
                    "reply": "已删除幽灵卡片并新增二值化图像。",
                    "ops": [
                        {"op": "remove", "match": {"ids": ["kpi_ghost"]}},
                        {"op": "add", "widget": {"kind": "image", "flow": "焊接面", "node": "二值化 1"}},
                    ],
                }
            )
        return httpx.Response(200, json=chat_body(content))

    orchestrator = BoardOrchestrator(
        settings_for(tmp_path), gateway=LlmGateway(settings_for(tmp_path), client=transport(handler))
    )
    result = orchestrator.generate("加一张二值化图", INTENT_MANIFEST, current_board=broken_board())

    assert result["attempts"] == 2
    assert len(requests) == 2
    assert [item["role"] for item in requests[1]["messages"]] == ["system", "user", "assistant", "user"]
    assert "BINDING_TARGET_MISSING" in requests[1]["messages"][3]["content"]
    assert result["validation"]["ok"] is True
    assert result["appliedCount"] == 2
    ids = [item["id"] for item in result["board"]["components"] if item["id"] != "root"]
    assert len(ids) == 2
    assert "kpi_total" in ids
    assert "kpi_ghost" not in ids


def test_generate_gives_up_after_two_invalid_outputs(tmp_path: Path) -> None:
    orchestrator = BoardOrchestrator(
        settings_for(tmp_path),
        gateway=LlmGateway(
            settings_for(tmp_path),
            client=transport(lambda request: httpx.Response(200, json=chat_body(intent_text(add_image_intent())))),
        ),
    )
    with pytest.raises(A2uiError) as excinfo:
        orchestrator.generate("加一张二值化图", INTENT_MANIFEST, current_board=broken_board())
    assert excinfo.value.code == "BOARD_GENERATION_FAILED"
    assert excinfo.value.details["attempts"] == 2
    assert excinfo.value.details["lastFailure"]["stage"] == "validate"
    assert excinfo.value.details["llm"]["statusCode"] == 200


def test_generate_reports_unparseable_output(tmp_path: Path) -> None:
    orchestrator = BoardOrchestrator(
        settings_for(tmp_path),
        gateway=LlmGateway(
            settings_for(tmp_path),
            client=transport(lambda request: httpx.Response(200, json=chat_body("我不太清楚"))),
        ),
    )
    with pytest.raises(A2uiError) as excinfo:
        orchestrator.generate("生成看板", INTENT_MANIFEST, current_board=base_board())
    assert excinfo.value.details["lastFailure"]["stage"] == "parse"
    assert excinfo.value.details["lastFailure"]["code"] == "INTENT_PARSE_FAILED"


def test_generate_retries_gateway_once_then_raises_llm_error(tmp_path: Path) -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(503, text="busy")

    orchestrator = BoardOrchestrator(
        settings_for(tmp_path),
        gateway=LlmGateway(settings_for(tmp_path), client=transport(handler)),
    )
    with pytest.raises(LlmError) as excinfo:
        orchestrator.generate("生成看板", INTENT_MANIFEST, current_board=base_board())
    assert excinfo.value.code == "LLM_HTTP_ERROR"
    assert len(calls) == 2, "网关失败最多再重试一次"


def test_generate_rejects_empty_instruction(tmp_path: Path) -> None:
    orchestrator = BoardOrchestrator(settings_for(tmp_path))
    with pytest.raises(A2uiError) as excinfo:
        orchestrator.generate("   ", {"flows": []})
    assert excinfo.value.code == "INSTRUCTION_EMPTY"


# --------------------------------------------------------------------------- 接口层


def test_ai_ping_uses_injected_gateway(client: TestClient, tmp_path: Path) -> None:
    client.app.state.orchestrator = BoardOrchestrator(
        client.app.state.settings,
        gateway=LlmGateway(
            settings_for(tmp_path),
            client=transport(lambda request: httpx.Response(200, json=chat_body("OK"))),
        ),
    )
    response = client.post(f"{API}/ai/ping", json={"prompt": "只回复 OK"})
    assert response.status_code == 200
    body = response.json()
    assert body["content"] == "OK"
    assert body["llm"]["statusCode"] == 200
    assert SECRET not in response.text


def drain_until(ws: Any, wanted: str, limit: int = 40, timeout: float = 15.0) -> list[dict[str, Any]]:
    """读到出现指定事件类型为止；超时即失败，避免测试挂死。"""
    collected: list[dict[str, Any]] = []

    def worker() -> None:
        for _ in range(limit):
            message = ws.receive_json()
            collected.append(message)
            if any(item.get("type") == wanted for item in message.get("events", [])):
                return

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), f"等待事件 {wanted} 超时"
    return collected


def ai_add_metric_intent() -> dict[str, Any]:
    return {
        "reply": "已新增一张产品总数指标卡。",
        "ops": [{"op": "add", "widget": {"kind": "metric", "global": "ProductTotal", "title": "AI 新增产品总数"}}],
    }


def llm_orchestrator(client: TestClient, tmp_path: Path, content: str) -> BoardOrchestrator:
    return BoardOrchestrator(
        client.app.state.settings,
        gateway=LlmGateway(
            settings_for(tmp_path),
            client=transport(lambda request: httpx.Response(200, json=chat_body(content))),
        ),
    )


def test_ai_board_can_save_validated_draft(client: TestClient, tmp_path: Path) -> None:
    import_example(client)
    manifest_of(client)
    before = client.get(f"{API}/board").json()["draft"]
    client.app.state.orchestrator = llm_orchestrator(client, tmp_path, intent_text(ai_add_metric_intent()))

    response = client.post(f"{API}/ai/board", json={"instruction": "把看板整理一下", "save": True})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["attempts"] == 1
    assert body["source"] == "llm"
    assert body["appliedCount"] == 1
    assert body["unchanged"] is False
    assert body["saved"]["draft"] is True
    assert body["reply"].startswith("已新增一张产品总数指标卡。")

    after = client.get(f"{API}/board").json()["draft"]
    assert after["title"] == before["title"] == "UIAgent 默认看板"
    assert len(after["components"]) == len(before["components"]) + 1


def test_ai_board_chitchat_leaves_board_and_history_untouched(client: TestClient, tmp_path: Path) -> None:
    import_example(client)
    before = client.get(f"{API}/board").json()["draft"]
    client.app.state.orchestrator = llm_orchestrator(
        client, tmp_path, intent_text({"reply": "我可以帮你增删改看板卡片。", "ops": []})
    )

    response = client.post(f"{API}/ai/board", json={"instruction": "你好，你能做什么", "save": True})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["unchanged"] is True
    assert body["appliedCount"] == 0
    assert body["saved"] == {"draft": False, "unchanged": True}
    assert client.get(f"{API}/board").json()["draft"] == before
    undo = client.post(f"{API}/board/undo")
    assert undo.status_code == 400
    assert undo.json()["code"] == "UNDO_EMPTY"


def test_ai_board_save_broadcasts_client_origin(client: TestClient, tmp_path: Path) -> None:
    """AI 落库必须带上 X-Client-Id，否则发起页会被自己的回声重拉一次草稿。"""
    import_example(client)
    client.app.state.orchestrator = llm_orchestrator(client, tmp_path, intent_text(ai_add_metric_intent()))

    with client.websocket_connect(f"{API}/ws?snapshot=false") as ws:
        ws.receive_json()
        response = client.post(
            f"{API}/ai/board",
            json={"instruction": "把看板整理一下", "save": True},
            headers={"X-Client-Id": "tab-42"},
        )
        assert response.status_code == 200, response.text
        messages = drain_until(ws, "board.draft.updated")

    events = [event for message in messages for event in message.get("events", [])]
    updated = next(event for event in events if event["type"] == "board.draft.updated")
    assert updated["origin"] == "tab-42"


def test_ai_board_does_not_save_invalid_output(client: TestClient, tmp_path: Path) -> None:
    import_example(client)
    client.app.state.orchestrator = llm_orchestrator(client, tmp_path, "我不太清楚")
    response = client.post(f"{API}/ai/board", json={"instruction": "把看板整理一下", "save": True})
    assert response.status_code == 422
    assert response.json()["code"] == "BOARD_GENERATION_FAILED"
    assert client.get(f"{API}/board").json()["draft"]["title"] == "UIAgent 默认看板"


def test_ai_board_maps_gateway_failure_to_502(client: TestClient, tmp_path: Path) -> None:
    import_example(client)
    client.app.state.orchestrator = BoardOrchestrator(
        client.app.state.settings,
        gateway=LlmGateway(
            settings_for(tmp_path),
            client=transport(lambda request: httpx.Response(503, text="busy")),
        ),
    )
    response = client.post(f"{API}/ai/board", json={"instruction": "生成看板"})
    assert response.status_code == 502
    assert response.json()["code"] == "LLM_HTTP_ERROR"
