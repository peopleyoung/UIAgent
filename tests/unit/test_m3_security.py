from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
import time
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from uiagent import app as app_module
from uiagent.a2ui.generator import generate
from uiagent.a2ui.validator import DocumentInvalid
from uiagent.agent.chat import _context, _validate
from uiagent.agent.gateway import GatewayError, parse_settings
from uiagent.app import SESSION_COOKIE, LoginRateLimiter, app, sessions
from uiagent.session import AccountStore

SAMPLE = Path(__file__).parents[2] / "examples/02_定子_全局触发_TCP_算法示例版.improject"

_LOOPBACK_V4 = str(ipaddress.IPv4Address(0x7F000001))
_PUBLIC_V4 = str(ipaddress.IPv4Address(0x01010101))
_METADATA_V4 = str(ipaddress.IPv4Address(0xA9FEA9FE))
_UNSPECIFIED_NONZERO_V4 = str(ipaddress.IPv4Address(0x00010203))


def _use_role(client: TestClient, role: str) -> tuple[Any, dict[str, str]]:
    sess = sessions.create(role)
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE, sess.cookie_token)
    return sess, {"X-CSRF-Token": sess.csrf_token}


def test_gateway_rejects_userinfo_and_ssrf_targets() -> None:
    with pytest.raises(GatewayError, match="GATEWAY_ADDRESS_DENIED"):
        parse_settings("https://user:password@llm.example", "model", "sk-test-secret-m3", ["llm.example"])
    with pytest.raises(GatewayError, match="GATEWAY_SCHEME_DENIED"):
        parse_settings(f"http://{_PUBLIC_V4}:8080", "model", "sk-test-secret-m3", [])
    for denied in (
        f"http://{_LOOPBACK_V4}:1234",
        "http://[::1]:1234",
        f"http://[::ffff:{_LOOPBACK_V4}]:1234",
        f"https://{_UNSPECIFIED_NONZERO_V4}",
        f"https://{_METADATA_V4}",
        "https://[fe80::1]",
    ):
        with pytest.raises(GatewayError, match="GATEWAY_ADDRESS_DENIED"):
            parse_settings(denied, "model", "sk-test-secret-m3", [_LOOPBACK_V4, "::1", _METADATA_V4, "fe80::/10"])
    allowed = parse_settings(f"http://{_LOOPBACK_V4}:1234", "model", "sk-test-secret-m3", [f"{_LOOPBACK_V4}/32"], allow_loopback=True)
    assert allowed.allow_loopback


@pytest.mark.asyncio
async def test_gateway_timeout_is_an_overall_deadline_including_destination_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    from uiagent.agent import gateway

    async def slow_destination(settings: Any) -> str:
        del settings
        await asyncio.sleep(0.2)
        return _PUBLIC_V4

    monkeypatch.setattr(gateway, "validate_destination", slow_destination)
    candidate = parse_settings(
        "https://llm.example/v1",
        "mock-model",
        "sk-test-timeout",
        [_PUBLIC_V4],
        timeout_seconds=0.1,
    )
    started = time.monotonic()
    with pytest.raises(GatewayError, match="GATEWAY_TIMEOUT"):
        await gateway.request_json(candidate, "/models")
    assert time.monotonic() - started < 0.5


def test_login_uses_persistent_role_and_ignores_client_role(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    manager = type(sessions)(account_store=AccountStore(tmp_path / "login-role.sqlite3"))
    manager.accounts.create("test-user", "Test User", "operator", "test-password")
    first = manager.authenticate_login("test-user", "test-password", "admin")
    assert first is not None and first.role == "operator"
    monkeypatch.setenv("UIAGENT_DEV_ALLOWED_ROLES", "admin")
    elevated = manager.authenticate_login("test-user", "test-password", "admin")
    assert elevated is not None and elevated.role == "operator"


def test_login_rate_limit_uses_real_ip_from_trusted_nginx_proxy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("UIAGENT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    monkeypatch.setenv("UIAGENT_TRUSTED_PROXY_CIDRS", "172.30.0.2/32")
    monkeypatch.setattr(app_module, "login_rate_limiter", LoginRateLimiter(username_limit=10, ip_limit=2))
    sessions.accounts.create("line-user", "Line User", "operator", "correct-password")

    with TestClient(app, client=("172.30.0.2", 50000)) as client:
        for index in range(2):
            failed = client.post(
                "/api/v1/session/login",
                headers={"X-Real-IP": "192.0.2.10", "X-Forwarded-For": "203.0.113.77, 192.0.2.10"},
                json={"username": f"spray-{index}", "password": "wrong-password"},
            )
            assert failed.status_code == 401

        blocked_source = client.post(
            "/api/v1/session/login",
            headers={"X-Real-IP": "192.0.2.10", "X-Forwarded-For": "203.0.113.77, 192.0.2.10"},
            json={"username": "spray-blocked", "password": "wrong-password"},
        )
        assert blocked_source.status_code == 429
        assert blocked_source.json()["error"]["code"] == "LOGIN_RATE_LIMITED"

        other_source = client.post(
            "/api/v1/session/login",
            headers={"X-Real-IP": "192.0.2.11", "X-Forwarded-For": "203.0.113.77, 192.0.2.11"},
            json={"username": "line-user", "password": "correct-password"},
        )
        assert other_source.status_code == 200
        another_success = client.post(
            "/api/v1/session/login",
            headers={"X-Real-IP": "192.0.2.11", "X-Forwarded-For": "203.0.113.77, 192.0.2.11"},
            json={"username": "line-user", "password": "correct-password"},
        )
        assert another_success.status_code == 200
        third_success = client.post(
            "/api/v1/session/login",
            headers={"X-Real-IP": "192.0.2.11", "X-Forwarded-For": "203.0.113.77, 192.0.2.11"},
            json={"username": "line-user", "password": "correct-password"},
        )
        assert third_success.status_code == 200

    monkeypatch.setattr(app_module, "login_rate_limiter", LoginRateLimiter(username_limit=10, ip_limit=1))
    with TestClient(app, client=("198.51.100.8", 50001)) as direct_client:
        direct_failure = direct_client.post(
            "/api/v1/session/login",
            headers={"X-Real-IP": "192.0.2.21", "X-Forwarded-For": "192.0.2.21"},
            json={"username": "direct-spray-a", "password": "wrong-password"},
        )
        assert direct_failure.status_code == 401
        spoofed_change = direct_client.post(
            "/api/v1/session/login",
            headers={"X-Real-IP": "192.0.2.22", "X-Forwarded-For": "192.0.2.22"},
            json={"username": "direct-spray-b", "password": "wrong-password"},
        )
        assert spoofed_change.status_code == 429


def test_agent_context_redacts_paths_and_rejects_privileged_actions() -> None:
    context = _context(
        {"schemeId": "scheme", "flows": [], "nodes": []},
        {"a2uiDocument": {"createSurface": {"components": [{"text": "open /home/private/image.png"}]}}, "bindingSpec": {}},
        "inspect /mnt/line/image.png and https://outside.example/data",
        3,
        "Stator Line",
        [{"role": "user", "content": "keep parameter values stable at /tmp/secret.csv"}],
    )
    assert "/home/private" not in context
    assert "/mnt/line" not in context
    assert "https://outside.example" not in context
    assert "/tmp/secret.csv" not in context
    assert "Stator Line" in context
    with pytest.raises(DocumentInvalid) as forbidden:
        _validate({"bindingSpec": {"actions": [{"actionName": "stats.clear"}]}}, {})
    assert forbidden.value.code == "AGENT_ACTION_FORBIDDEN"
    with pytest.raises(DocumentInvalid) as escalated:
        _validate({"bindingSpec": {"actions": [{"actionName": "trigger.run", "scope": {"role": "admin"}}]}}, {})
    assert escalated.value.code == "AGENT_ROLE_ESCALATION"


@pytest.mark.asyncio
async def test_gateway_enforces_allowlist_mixed_dns_and_ip_pinning(monkeypatch: pytest.MonkeyPatch) -> None:
    from uiagent.agent import gateway

    public_addr = ipaddress.ip_address(_PUBLIC_V4)
    loopback_addr = ipaddress.ip_address(_LOOPBACK_V4)
    link_local_v6 = ipaddress.ip_address("fe80::1")
    mapped_loopback = ipaddress.ip_address(f"::ffff:{_LOOPBACK_V4}")

    # Default empty allowlist denies even global HTTPS targets.
    empty_allowlist = parse_settings("https://gateway.example", "model", "sk-test-secret-m3", [])

    async def resolve_public(host: str, port: int) -> tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, ...]:
        return (public_addr,)

    monkeypatch.setattr(gateway, "_resolve_all", resolve_public)
    with pytest.raises(GatewayError, match="GATEWAY_HOST_NOT_ALLOWED"):
        await gateway.validate_destination(empty_allowlist)

    allowlisted = parse_settings("https://gateway.example", "model", "sk-test-secret-m3", [f"{_PUBLIC_V4}/32"])
    for bad_answers in (
        (public_addr, loopback_addr),
        (public_addr, mapped_loopback),
        (public_addr, link_local_v6),
        (ipaddress.ip_address(_METADATA_V4),),
        (ipaddress.ip_address(_UNSPECIFIED_NONZERO_V4),),
    ):
        async def resolve_bad(host: str, port: int, answers: tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, ...] = bad_answers) -> tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, ...]:
            return answers

        monkeypatch.setattr(gateway, "_resolve_all", resolve_bad)
        with pytest.raises(GatewayError, match="GATEWAY_ADDRESS_DENIED"):
            await gateway.validate_destination(allowlisted)

    monkeypatch.setattr(gateway, "_resolve_all", resolve_public)
    pinned = await gateway.validate_destination(allowlisted)
    backend = gateway._PinnedNetworkBackend("gateway.example", pinned)
    destinations: list[tuple[str, int]] = []

    class RecordingBackend:
        async def connect_tcp(self, host: str, port: int, **kwargs: object) -> object:
            destinations.append((host, port))
            return object()

        async def sleep(self, seconds: float) -> None:
            return None

    monkeypatch.setattr(backend, "_backend", RecordingBackend())
    await backend.connect_tcp("gateway.example", 443)
    assert destinations == [(_PUBLIC_V4, 443)]


def test_session_cookie_bearer_roles_and_frame_authentication(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    with TestClient(app) as client:
        client.cookies.clear()
        anonymous = client.get("/api/v1/frames/not-found")
        assert anonymous.status_code == 401
        session = client.get("/api/v1/session")
        assert session.status_code == 401
        local_session = sessions.create("operator")
        client.cookies.set(SESSION_COOKIE, local_session.cookie_token)
        assert client.get("/api/v1/session").json()["role"] == "operator"
        assert client.get("/api/v1/frames/not-found").status_code == 404
        assert client.post("/api/v1/session/logout").status_code == 403
        roles_resp = client.get("/api/v1/roles")
        assert roles_resp.status_code == 200 and roles_resp.json()["role"] == "operator"
        bearer_session = sessions.create("operator")
        client.cookies.clear()
        bearer_roles = client.get("/api/v1/roles", headers={"Authorization": f"Bearer {bearer_session.bearer_token}"})
        assert bearer_roles.status_code == 200 and bearer_roles.json()["role"] == "operator"
        client.cookies.set(SESSION_COOKIE, bearer_session.cookie_token)
        mixed = client.post(
            "/api/v1/session/logout",
            headers={"Authorization": f"Bearer {bearer_session.bearer_token}", "X-CSRF-Token": bearer_session.csrf_token},
        )
        assert mixed.status_code == 401
        assert mixed.json()["error"]["code"] == "AUTH_SCHEME_MIXED"


def test_offline_agent_fallback_returns_rules_and_parameter_revision(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    monkeypatch.setenv("UIAGENT_DATA_DIR", str(tmp_path))
    with TestClient(app) as client:
        _, headers = _use_role(client, "operator")
        imported = client.post("/api/v1/schemes/import", headers=headers, files={"file": ("sample.improject", SAMPLE.read_bytes(), "application/octet-stream")})
        assert imported.status_code == 201, imported.text
        scheme_id = imported.json()["schemeId"]
        generated = client.post("/api/v1/agent/chat", headers=headers, json={"schemeId": scheme_id, "message": "创建三工位页面", "documentRevision": 0, "mode": "generate"})
        assert generated.status_code == 200, generated.text
        assert generated.json()["generator"] == "rules"
        doc_id = generated.json()["conversationId"]
        doc_rev = generated.json()["documentRevision"]
        document = client.get(f"/api/v1/documents/{doc_id}").json()
        trigger = next(component for component in document["a2uiDocument"]["createSurface"]["components"] if component["component"] == "TriggerButton")
        trigger_id = trigger["action"]["event"]["context"]["triggerId"]
        forged = client.post(
            f"/api/v1/surfaces/{document['a2uiDocument']['createSurface']['surfaceId']}/actions",
            headers=headers,
            json={"actionName": "filesystem.delete", "componentId": trigger["id"]},
        )
        assert forged.status_code == 403
        accepted = client.post(
            f"/api/v1/surfaces/{document['a2uiDocument']['createSurface']['surfaceId']}/actions",
            headers={**headers, "Idempotency-Key": "m3-trigger-test"},
            json={"actionName": "trigger.run", "componentId": trigger["id"], "triggerId": trigger_id},
        )
        assert accepted.status_code == 202, accepted.text
        stale_patch = client.post(
            "/api/v1/agent/chat",
            headers=headers,
            json={"schemeId": scheme_id, "conversationId": doc_id, "message": "过期修订", "documentRevision": doc_rev + 5, "mode": "patch"},
        )
        assert stale_patch.status_code == 409
        patched_offline = client.post(
            "/api/v1/agent/chat",
            headers=headers,
            json={"schemeId": scheme_id, "conversationId": doc_id, "message": "微调一下", "documentRevision": doc_rev, "mode": "patch"},
        )
        assert patched_offline.status_code == 200, patched_offline.text
        assert patched_offline.json()["generator"] == "rules"
        assert patched_offline.json()["documentRevision"] == doc_rev
        assert client.get(f"/api/v1/documents/{doc_id}").json()["documentRevision"] == doc_rev
        manifest = imported.json()["manifest"]
        node = next(item for item in manifest["nodes"] if any(parameter["writable"] and parameter["type"] == "integer" for parameter in item["parameters"]))
        parameter = next(item for item in node["parameters"] if item["writable"] and item["type"] == "integer")
        update = client.patch(
            f"/api/v1/schemes/{scheme_id}/parameters",
            headers=headers,
            json={"expectedSchemeRevision": 1, "expectedParameterRevision": 1, "changes": [{"flowId": node["flowId"], "nodeId": node["uuid"], "key": parameter["key"], "value": parameter["current"] + int(parameter.get("step", 1))}]},
        )
        assert update.status_code == 200
        assert update.json()["parameterRevision"] == 2
        conflict = client.patch(
            f"/api/v1/schemes/{scheme_id}/parameters",
            headers=headers,
            json={"expectedSchemeRevision": 1, "expectedParameterRevision": 1, "changes": []},
        )
        assert conflict.status_code == 409


def test_online_parameters_four_operators_export_and_reset(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    monkeypatch.setenv("UIAGENT_DATA_DIR", str(tmp_path))
    with TestClient(app) as client:
        _, headers = _use_role(client, "operator")
        imported = client.post("/api/v1/schemes/import", headers=headers, files={"file": ("sample.improject", SAMPLE.read_bytes(), "application/octet-stream")})
        assert imported.status_code == 201
        scheme_id = imported.json()["schemeId"]
        manifest = imported.json()["manifest"]

        # Select 4 distinct representative operator classes with writable next-run parameters.
        target_ops = (
            ("indusmind.binarization", "threshold", 150),
            ("indusmind.connected-components", "min_area", 25),
            ("indusmind.select-shape", "min", 12.5),
            ("indusmind.region-display", "draw_contour", True),
        )
        changes: list[dict[str, Any]] = []
        originals: dict[tuple[str, str], Any] = {}
        for op_id, key, new_val in target_ops:
            node = next(n for n in manifest["nodes"] if n["operatorId"] == op_id)
            param = next(p for p in node["parameters"] if p["key"] == key)
            originals[(node["uuid"], key)] = param["current"]
            changes.append({"flowId": node["flowId"], "nodeId": node["uuid"], "key": key, "value": new_val})

        # Operator role: out-of-range rejected 422, valid 4-operator batch accepted 200.
        _, headers = _use_role(client, "operator")
        bad_range = {**changes[0], "value": 999999}
        assert client.patch(
            f"/api/v1/schemes/{scheme_id}/parameters",
            headers=headers,
            json={"expectedSchemeRevision": 1, "expectedParameterRevision": 1, "changes": [bad_range]},
        ).status_code == 422

        updated = client.patch(
            f"/api/v1/schemes/{scheme_id}/parameters",
            headers=headers,
            json={"expectedSchemeRevision": 1, "expectedParameterRevision": 1, "changes": changes},
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["parameterRevision"] == 2

        # Exported .improject writes back accepted parameter values.
        exported = client.get(f"/api/v1/schemes/{scheme_id}/export?format=improject")
        assert exported.status_code == 200
        assert exported.headers["content-type"].startswith("application/json")
        exported_json = exported.json()
        bin_node_id = changes[0]["nodeId"]
        exported_bin = next(
            n for f in exported_json["project"]["flows"] for n in f["nodes"] if n["id"].lower() == bin_node_id
        )
        assert exported_bin["parameters"]["threshold"]["value"] == "150"

        # Next run succeeds with updated parameters.
        run = client.post(
            f"/api/v1/schemes/{scheme_id}/flows/{changes[0]['flowId']}/trigger",
            headers=headers,
            json={"variant": "ok"},
        )
        assert run.status_code == 202 and run.json()["parameterRevision"] == 2

        # Reset restores exact imported values.
        reset = client.post(
            f"/api/v1/schemes/{scheme_id}/parameters/reset",
            headers=headers,
            json={"scope": "scheme", "target": {}, "expectedSchemeRevision": 1, "expectedParameterRevision": 2},
        )
        assert reset.status_code == 200, reset.text
        assert reset.json()["parameterRevision"] == 3
        refreshed = client.get(f"/api/v1/schemes/{scheme_id}/manifest").json()
        for (node_uuid, key), expected_val in originals.items():
            node = next(n for n in refreshed["nodes"] if n["uuid"] == node_uuid)
            param = next(p for p in node["parameters"] if p["key"] == key)
            assert param["current"] == expected_val


def test_preview_is_read_only_and_frame_access_is_session_scoped(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    monkeypatch.setenv("UIAGENT_DATA_DIR", str(tmp_path))
    with TestClient(app) as client:
        owner, headers = _use_role(client, "operator")
        imported = client.post("/api/v1/schemes/import", headers=headers, files={"file": ("sample.improject", SAMPLE.read_bytes(), "application/octet-stream")})
        assert imported.status_code == 201
        scheme_id = imported.json()["schemeId"]
        manifest = imported.json()["manifest"]
        flow_id = manifest["flows"][0]["uuid"]
        bin_node = next(n for n in manifest["nodes"] if n["flowId"] == flow_id and n["operatorId"] == "indusmind.binarization")
        from uiagent import app as app_module

        assert app_module.engine is not None
        _, runtime = app_module.engine._flow(flow_id)
        initial_cursor = runtime.image_cursor
        initial_variables = client.get("/api/v1/variables").json()
        initial_revision = app_module.engine.parameter_revision
        initial_stats_epoch = app_module.engine.stats_epoch

        preview = client.post(
            f"/api/v1/schemes/{scheme_id}/flows/{flow_id}/preview",
            headers=headers,
            json={"parameterOverrides": [{"nodeId": bin_node["uuid"], "key": "threshold", "value": 160}], "sessionId": owner.session_id},
        )
        assert preview.status_code == 202, preview.text
        run_id = preview.json()["previewRunId"]
        frame_ids = app_module.engine.preview_assets[owner.session_id]
        assert frame_ids
        frame_id = frame_ids[-1]
        assert run_id in app_module.engine.preview_run_ids[owner.session_id]
        frame_response = client.get(f"/api/v1/frames/{frame_id}")
        assert frame_response.status_code == 200
        assert client.get(f"/api/v1/frames/{frame_id}", headers={"If-None-Match": frame_response.headers["etag"]}).status_code == 304
        # Production state, variables, parameterRevision, statsEpoch, and image cursor must be unchanged.
        assert client.get("/api/v1/variables").json() == initial_variables
        assert app_module.engine.parameter_revision == initial_revision
        assert app_module.engine.stats_epoch == initial_stats_epoch
        assert runtime.image_cursor == initial_cursor
        assert all(q.depth() == 0 for q in app_module.queues.values())

        # All emitted preview events must carry preview=True and previewSessionId=owner.session_id.
        preview_events = [ev for ev in app_module.events if ev.get("runId") == run_id]
        assert preview_events and all(ev.get("preview") is True and ev.get("previewSessionId") == owner.session_id for ev in preview_events)

        other = sessions.create("operator")
        client.cookies.set(SESSION_COOKIE, other.cookie_token)
        forbidden = client.get(f"/api/v1/frames/{frame_id}")
        assert forbidden.status_code == 403
        assert forbidden.json()["error"]["code"] == "PREVIEW_FRAME_FORBIDDEN"


def test_loopback_mock_gateway_chat_repair_timeout_and_zero_key_leak(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    secret = "sk-test-secret-m3-gateway"
    observed_auth: list[str] = []
    chat_responses: list[tuple[int, dict[str, Any] | str, float]] = []

    class MockHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            observed_auth.append(self.headers.get("Authorization", ""))
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "/models")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"data":[{"id":"mock-model"}]}')

        def do_POST(self) -> None:
            observed_auth.append(self.headers.get("Authorization", ""))
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            status, body, delay = chat_responses.pop(0)
            if delay > 0:
                time.sleep(delay)
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            try:
                if isinstance(body, str):
                    self.wfile.write(body.encode())
                else:
                    self.wfile.write(json.dumps({"choices": [{"message": {"content": json.dumps(body, ensure_ascii=False)}}]}).encode())
            except OSError:
                return

        def log_message(self, format: str, *args: object) -> None:
            return

    host = socket.gethostbyname("localhost")
    server = ThreadingHTTPServer((host, 0), MockHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    monkeypatch.setenv("UIAGENT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("UIAGENT_LLM_ALLOW_LOOPBACK", "true")
    monkeypatch.setenv("UIAGENT_LLM_TIMEOUT_SECONDS", "5.0")
    monkeypatch.setenv("UIAGENT_AGENT_CHAT_TOTAL_TIMEOUT_SECONDS", "1.0")
    try:
        with TestClient(app) as client:
            operator_session, headers = _use_role(client, "operator")
            imported = client.post("/api/v1/schemes/import", headers=headers, files={"file": ("sample.improject", SAMPLE.read_bytes(), "application/octet-stream")})
            assert imported.status_code == 201
            scheme_id = imported.json()["schemeId"]
            manifest = imported.json()["manifest"]
            admin_session, admin_headers = _use_role(client, "admin")

            base_url = f"http://{host}:{server.server_port}"
            # Disallowed host on gateway/test returns 403.
            denied_test = client.post(
                "/api/v1/agent/gateway/test",
                headers=admin_headers,
                json={"baseUrl": f"https://{_PUBLIC_V4}", "model": "mock-model", "apiKey": secret, "allowedHosts": []},
            )
            assert denied_test.status_code == 403 and secret not in denied_test.text

            tested = client.post(
                "/api/v1/agent/gateway/test",
                headers=admin_headers,
                json={"baseUrl": base_url, "model": "mock-model", "apiKey": secret, "allowedHosts": [f"{host}/32"]},
            )
            assert tested.status_code == 200 and tested.json()["reachable"] is True
            assert secret not in tested.text
            assert observed_auth[-1] == f"Bearer {secret}"

            from uiagent.agent.gateway import request_json

            candidate = parse_settings(base_url, "mock-model", secret, [f"{host}/32"], allow_loopback=True)
            with pytest.raises(GatewayError, match="GATEWAY_REDIRECT_DENIED"):
                client.portal.call(request_json, candidate, "/redirect")

            saved = client.put(
                "/api/v1/agent/gateway",
                headers=admin_headers,
                json={"baseUrl": base_url, "model": "mock-model", "apiKey": secret, "allowedHosts": [f"{host}/32"]},
            )
            assert saved.status_code == 200 and secret not in saved.text
            status = client.get("/api/v1/agent/gateway/status", headers=admin_headers)
            assert status.status_code == 200 and secret not in status.text
            client.cookies.set(SESSION_COOKIE, operator_session.cookie_token)

            # 1) Mock LLM generate succeeds (repairRounds=0).
            valid_doc = generate(manifest)
            chat_responses.append((200, {"name": "LLM 三工位", "a2uiDocument": valid_doc["a2uiDocument"], "bindingSpec": valid_doc["bindingSpec"], "explanation": "已生成三工位监控页"}, 0.0))
            gen_resp = client.post(
                "/api/v1/agent/chat",
                headers=headers,
                json={"schemeId": scheme_id, "message": "生成三工位页面", "documentRevision": 0, "mode": "generate"},
            )
            assert gen_resp.status_code == 200, gen_resp.text
            gen_body = gen_resp.json()
            assert gen_body["generator"] == "llm" and gen_body["repairRounds"] == 0 and gen_body["documentRevision"] == 1
            assert secret not in gen_resp.text
            doc_id = gen_body["conversationId"]
            doc_v1 = client.get(f"/api/v1/documents/{doc_id}").json()
            first_non_root = next(c for c in doc_v1["a2uiDocument"]["createSurface"]["components"] if c["id"] != "root" and "title" in c)

            # 2) Protocol-wrapped output is repaired, then fenced JSON is accepted.
            chat_responses.append((200, {"type": "patch", "status": "ok", "a2ui": {"updateComponents": []}}, 0.0))
            repaired_json = json.dumps({
                "documentPatch": [
                    {"op": "replaceProps", "targetComponentId": first_non_root["id"], "expectedDocumentRevision": 1, "props": {"title": "改版标题 v2"}},
                ],
                "explanation": "已更新标题",
            }, ensure_ascii=False)
            fenced = f"```json\n{repaired_json}\n```"
            chat_responses.append((200, json.dumps({"choices": [{"message": {"content": fenced}}]}, ensure_ascii=False), 0.0))
            patch1 = client.post(
                "/api/v1/agent/chat",
                headers=headers,
                json={"schemeId": scheme_id, "conversationId": doc_id, "message": "修改标题", "documentRevision": 1, "mode": "patch"},
            )
            assert patch1.status_code == 200, patch1.text
            assert patch1.json()["repairRounds"] == 1 and patch1.json()["documentRevision"] == 2

            # 3) Mock LLM patch with 2-round auto-repair (2 bad attempts, 3rd succeeds).
            chat_responses.append((200, {"documentPatch": [{"op": "replaceProps", "targetComponentId": "missing_id", "expectedDocumentRevision": 2, "props": {"title": "x"}}]}, 0.0))
            chat_responses.append((200, {"documentPatch": [{"op": "removeComponent", "targetComponentId": "root", "expectedDocumentRevision": 2}]}, 0.0))
            chat_responses.append((
                200,
                {
                    "documentPatch": [
                        {"op": "replaceProps", "targetComponentId": first_non_root["id"], "expectedDocumentRevision": 2, "props": {"title": "改版标题 v3"}},
                    ],
                    "explanation": "第二次修复成功",
                },
                0.0,
            ))
            patch2 = client.post(
                "/api/v1/agent/chat",
                headers=headers,
                json={"schemeId": scheme_id, "conversationId": doc_id, "message": "再次修改标题", "documentRevision": 2, "mode": "patch"},
            )
            assert patch2.status_code == 200, patch2.text
            assert patch2.json()["repairRounds"] == 2 and patch2.json()["documentRevision"] == 3

            # 4) Failed after 2 repair rounds preserves previous valid revision v3.
            for _ in range(3):
                chat_responses.append((200, {"documentPatch": [{"op": "removeComponent", "targetComponentId": "root", "expectedDocumentRevision": 3}]}, 0.0))
            failed = client.post(
                "/api/v1/agent/chat",
                headers=headers,
                json={"schemeId": scheme_id, "conversationId": doc_id, "message": "删除根节点", "documentRevision": 3, "mode": "patch"},
            )
            assert failed.status_code == 422
            assert failed.json()["error"]["generationId"]
            assert failed.json()["error"]["repairRounds"] == 2
            assert secret not in failed.text
            preserved = client.get(f"/api/v1/documents/{doc_id}").json()
            assert preserved["documentRevision"] == 3

            # 5) Gateway timeout returns 504 and preserves document.
            chat_responses.append((200, {"documentPatch": []}, 1.5))
            timed_out = client.post(
                "/api/v1/agent/chat",
                headers=headers,
                json={"schemeId": scheme_id, "conversationId": doc_id, "message": "超时测试", "documentRevision": 3, "mode": "patch"},
            )
            assert timed_out.status_code == 504
            assert secret not in timed_out.text
            assert "code=GATEWAY_TIMEOUT" in caplog.text and "elapsed_ms=" in caplog.text
            assert client.get(f"/api/v1/documents/{doc_id}").json()["documentRevision"] == 3

            # 6) Upstream failures retain a safe status/detail summary without logging the API key.
            chat_responses.append((401, f'{{"message":"Bearer {secret}"}}', 0.0))
            with pytest.raises(GatewayError) as auth_error:
                client.portal.call(request_json, candidate, "/chat/completions", {"model": "mock-model"})
            assert auth_error.value.status_code == 401
            assert "status=401" in caplog.text and secret not in caplog.text

            chat_responses.append((500, f'{{"message":"upstream failed key={secret} backend unavailable"}}', 0.0))
            with pytest.raises(GatewayError) as upstream_error:
                client.portal.call(request_json, candidate, "/chat/completions", {"model": "mock-model"})
            assert upstream_error.value.status_code == 500
            assert upstream_error.value.detail is not None and secret not in upstream_error.value.detail
            assert "status=500" in caplog.text and "upstream failed" in caplog.text
            assert secret not in caplog.text

            # Zero API key leak check across SQLite DB and logs.
            database = tmp_path / "documents.sqlite3"
            assert not database.exists() or secret.encode() not in database.read_bytes()
            assert secret not in caplog.text

            client.cookies.set(SESSION_COOKIE, admin_session.cookie_token)
            deleted = client.delete("/api/v1/agent/gateway", headers=admin_headers)
            assert deleted.status_code == 204
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def test_m3_settings_tcp_override_assets_and_stats_clear_contracts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    monkeypatch.setenv("UIAGENT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("UIAGENT_ALLOWED_IMAGE_ROOTS", str(tmp_path))
    with TestClient(app) as client:
        _, operator_headers = _use_role(client, "operator")
        imported = client.post("/api/v1/schemes/import", headers=operator_headers, files={"file": ("sample.improject", SAMPLE.read_bytes(), "application/octet-stream")})
        assert imported.status_code == 201
        scheme_id = imported.json()["schemeId"]
        flow_id = imported.json()["manifest"]["flows"][0]["uuid"]

        # Settings GET / PUT + stale revision 409.
        get_settings = client.get(f"/api/v1/schemes/{scheme_id}/settings")
        assert get_settings.status_code == 200 and get_settings.json()["schemeRevision"] == 1
        put_settings = client.put(
            f"/api/v1/schemes/{scheme_id}/settings",
            headers=operator_headers,
            json={"expectedSchemeRevision": 1, "runtime": {"mode": "sim"}, "broadcastPolicy": {"allowBroadcast": False}, "pathMapper": {}},
        )
        assert put_settings.status_code == 200 and put_settings.json()["schemeRevision"] == 2
        assert client.put(
            f"/api/v1/schemes/{scheme_id}/settings",
            headers=operator_headers,
            json={"expectedSchemeRevision": 1, "runtime": {}},
        ).status_code == 409

        # Runtime settings belong to operators. Non-loopback bindings are
        # rejected because this role boundary has no administrator approval path.
        denied_tcp = client.put(
            f"/api/v1/schemes/{scheme_id}/tcp/override",
            headers=operator_headers,
            json={"host": "0.0.0.0", "port": 15099, "expectedSchemeRevision": 2},
        )
        assert denied_tcp.status_code == 403
        assert denied_tcp.json()["error"]["code"] == "TCP_BINDING_DENIED"
        override = client.put(
            f"/api/v1/schemes/{scheme_id}/tcp/override",
            headers=operator_headers,
            json={"host": "127.0.0.1", "port": 15099, "expectedSchemeRevision": 2},
        )
        assert override.status_code == 200 and override.json()["schemeRevision"] == 3
        assert client.delete(f"/api/v1/schemes/{scheme_id}/tcp/override", headers={**operator_headers, "If-Match": "1"}).status_code == 409
        assert client.delete(f"/api/v1/schemes/{scheme_id}/tcp/override", headers={**operator_headers, "If-Match": "3"}).status_code == 204

        # PathMapper PUT + DELETE by mappingId.
        pm_put = client.put(f"/api/v1/schemes/{scheme_id}/path-mapper", headers=operator_headers, json={"roots": [str(tmp_path)]})
        assert pm_put.status_code == 200
        pm_rev = pm_put.json()["schemeRevision"]
        assert client.delete(f"/api/v1/schemes/{scheme_id}/path-mapper/0", headers={**operator_headers, "If-Match": str(pm_rev)}).status_code == 204

        # Asset sets + assets upload (duplicate assetSetId rejected 422, referenced delete 409).
        current_rev = client.get(f"/api/v1/schemes/{scheme_id}/settings").json()["schemeRevision"]
        created_set = client.post(
            f"/api/v1/schemes/{scheme_id}/assets/sets",
            headers=operator_headers,
            json={"name": "金样集 A", "expectedSchemeRevision": current_rev},
        )
        assert created_set.status_code == 201
        asset_set_id = created_set.json()["assetSetId"]
        current_rev = created_set.json()["schemeRevision"]
        updated_set = client.put(
            f"/api/v1/schemes/{scheme_id}/assets/sets/{asset_set_id}",
            headers=operator_headers,
            json={"name": "金样集 B", "expectedSchemeRevision": current_rev},
        )
        assert updated_set.status_code == 200
        assert client.put(
            f"/api/v1/schemes/{scheme_id}/assets/sets/{asset_set_id}/assignment",
            headers=operator_headers,
            json={"flowId": flow_id, "loop": True},
        ).status_code == 200

        ok, encoded = cv2.imencode(".png", np.zeros((32, 32, 3), dtype=np.uint8))
        assert ok
        dup_upload = client.post(
            f"/api/v1/schemes/{scheme_id}/assets",
            headers=operator_headers,
            files=[("file", ("a.png", encoded.tobytes(), "image/png")), ("assetSetId", (None, asset_set_id)), ("assetSetId", (None, asset_set_id))],
        )
        assert dup_upload.status_code == 422
        uploaded = client.post(
            f"/api/v1/schemes/{scheme_id}/assets",
            headers=operator_headers,
            files={"file": ("a.png", encoded.tobytes(), "image/png")},
            data={"assetSetId": asset_set_id},
        )
        assert uploaded.status_code == 201
        asset_id = uploaded.json()["assetId"]
        listed = client.get(f"/api/v1/schemes/{scheme_id}/assets", params={"assetSetId": asset_set_id})
        assert listed.status_code == 200 and any(a["assetId"] == asset_id for a in listed.json()["assets"])
        # Deleting non-empty asset set returns 409.
        assert client.delete(f"/api/v1/schemes/{scheme_id}/assets/sets/{asset_set_id}", headers=operator_headers).status_code == 409
        # Retaining asset causes 409 on delete, releasing allows 204.
        from uiagent import app as app_module

        app_module.frame_store.retain(asset_id)
        del_rev = client.get(f"/api/v1/schemes/{scheme_id}/settings").json()["schemeRevision"]
        assert client.delete(f"/api/v1/schemes/{scheme_id}/assets/{asset_id}", headers={**operator_headers, "If-Match": str(del_rev)}).status_code == 409
        app_module.frame_store.release(asset_id)
        assert client.delete(f"/api/v1/schemes/{scheme_id}/assets/{asset_id}", headers={**operator_headers, "If-Match": str(del_rev)}).status_code == 204
        # Empty but still assigned asset set returns 409 until unassigned.
        del_rev = client.get(f"/api/v1/schemes/{scheme_id}/settings").json()["schemeRevision"]
        still_assigned = client.delete(f"/api/v1/schemes/{scheme_id}/assets/sets/{asset_set_id}", headers={**operator_headers, "If-Match": str(del_rev)})
        assert still_assigned.status_code == 409
        assert still_assigned.json()["error"]["code"] == "ASSET_SET_IN_USE"
        assert client.put(
            f"/api/v1/schemes/{scheme_id}/assets/sets/{asset_set_id}/assignment",
            headers=operator_headers,
            json={"flowId": None},
        ).status_code == 200
        del_rev = client.get(f"/api/v1/schemes/{scheme_id}/settings").json()["schemeRevision"]
        assert client.delete(f"/api/v1/schemes/{scheme_id}/assets/sets/{asset_set_id}", headers={**operator_headers, "If-Match": str(del_rev)}).status_code == 204

        # Stats clear idempotency & stale epoch conflict.
        idem_headers = {**operator_headers, "Idempotency-Key": "11111111-1111-4111-8111-111111111111"}
        cleared1 = client.post(f"/api/v1/schemes/{scheme_id}/stats/clear", headers=idem_headers, json={"expectedStatsEpoch": 0})
        assert cleared1.status_code == 200 and cleared1.json()["newEpoch"] == 1
        cleared_repeat = client.post(f"/api/v1/schemes/{scheme_id}/stats/clear", headers=idem_headers, json={"expectedStatsEpoch": 0})
        assert cleared_repeat.status_code == 200 and cleared_repeat.json() == cleared1.json()
        stale_clear = client.post(
            f"/api/v1/schemes/{scheme_id}/stats/clear",
            headers={**operator_headers, "Idempotency-Key": "22222222-2222-4222-8222-222222222222"},
            json={"expectedStatsEpoch": 0},
        )
        assert stale_clear.status_code == 409

        # Communication retry returns 404 for unknown retryId.
        assert client.post(f"/api/v1/schemes/{scheme_id}/communication/retry", headers=operator_headers, json={"retryId": "missing"}).status_code == 404
        _ = deepcopy(imported.json())


def test_r2_b2_preview_asset_pinned_source_exhausted_cursor_and_surface_action(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    monkeypatch.setenv("UIAGENT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("UIAGENT_ALLOWED_IMAGE_ROOTS", str(tmp_path))
    with TestClient(app) as client:
        owner, headers = _use_role(client, "operator")
        imported = client.post("/api/v1/schemes/import", headers=headers, files={"file": ("sample.improject", SAMPLE.read_bytes(), "application/octet-stream")})
        assert imported.status_code == 201
        scheme_id = imported.json()["schemeId"]
        manifest = imported.json()["manifest"]
        flow_id = manifest["flows"][0]["uuid"]
        bin_node = next(n for n in manifest["nodes"] if n["flowId"] == flow_id and n["operatorId"] == "indusmind.binarization")

        # 1) Upload explicit source asset and verify preview consumes it (dimensions match uploaded 40x24 image).
        ok, encoded = cv2.imencode(".png", np.full((24, 40, 3), 200, dtype=np.uint8))
        assert ok
        uploaded = client.post(f"/api/v1/schemes/{scheme_id}/assets", headers=headers, files={"file": ("custom.png", encoded.tobytes(), "image/png")})
        assert uploaded.status_code == 201
        asset_id = uploaded.json()["assetId"]
        preview_asset = client.post(
            f"/api/v1/schemes/{scheme_id}/flows/{flow_id}/preview",
            headers=headers,
            json={"assetId": asset_id, "parameterOverrides": [{"nodeId": bin_node["uuid"], "key": "threshold", "value": 120}], "sessionId": owner.session_id},
        )
        assert preview_asset.status_code == 202, preview_asset.text
        from uiagent import app as app_module

        assert app_module.engine is not None
        preview_frame_id = app_module.engine.preview_assets[owner.session_id][-1]
        preview_record = app_module.frame_store.get(preview_frame_id)
        assert preview_record is not None and (preview_record.image.shape[1], preview_record.image.shape[0]) == (40, 24)

        # Cross-session preview assetId reuse must be rejected 403 PREVIEW_FRAME_FORBIDDEN.
        other, other_headers = _use_role(client, "operator")
        cross_session = client.post(
            f"/api/v1/schemes/{scheme_id}/flows/{flow_id}/preview",
            headers=other_headers,
            json={"assetId": preview_frame_id, "parameterOverrides": [], "sessionId": other.session_id},
        )
        assert cross_session.status_code == 403 and cross_session.json()["error"]["code"] == "PREVIEW_FRAME_FORBIDDEN"

        # 2) Exhausted PathMapper image cursor on production flow must NOT break preview (preview uses image_cursor=0).
        _, headers = _use_role(client, "operator")
        owner_id = client.get("/api/v1/session").json()["sessionId"]
        disk_img = tmp_path / "disk.png"
        cv2.imwrite(str(disk_img), np.full((30, 50, 3), 180, dtype=np.uint8))
        assert client.put(f"/api/v1/schemes/{scheme_id}/path-mapper", headers=headers, json={"roots": [str(tmp_path)]}).status_code == 200
        _, runtime = app_module.engine._flow(flow_id)
        runtime.image_cursor = 999  # Exhausted production cursor
        preview_disk = client.post(
            f"/api/v1/schemes/{scheme_id}/flows/{flow_id}/preview",
            headers=headers,
            json={"parameterOverrides": [], "sessionId": owner_id},
        )
        assert preview_disk.status_code == 202, preview_disk.text
        assert preview_disk.json()["state"] == "Ok"
        assert runtime.image_cursor == 999

        # 3) surface_action param.preview forwards to unified _run_preview with flow scope validation.
        default_doc = client.post(f"/api/v1/schemes/{scheme_id}/documents/default", headers=headers).json()["document"]
        surface_id = default_doc["a2uiDocument"]["createSurface"]["surfaceId"]
        panel_binding = next(b for b in default_doc["bindingSpec"]["paramBindings"] if b.get("previewable") and b.get("parameterKey") == "threshold")
        sa_preview = client.post(
            f"/api/v1/surfaces/{surface_id}/actions",
            headers=headers,
            json={
                "actionName": "param.preview",
                "componentId": panel_binding["componentId"],
                "flowId": panel_binding["flowId"],
                "parameterOverrides": [{"nodeId": panel_binding["nodeId"], "key": panel_binding["parameterKey"], "value": 140}],
            },
        )
        assert sa_preview.status_code == 202 and sa_preview.json()["previewRunId"]
        wrong_flow = next(f["uuid"] for f in manifest["flows"] if f["uuid"] != panel_binding["flowId"])
        sa_wrong_flow = client.post(
            f"/api/v1/surfaces/{surface_id}/actions",
            headers=headers,
            json={"actionName": "param.preview", "componentId": panel_binding["componentId"], "flowId": wrong_flow},
        )
        assert sa_wrong_flow.status_code == 403


def test_r2_h1_chat_context_preserves_allowed_catalog_ids() -> None:
    from uiagent.agent.chat import _ALLOWED_CATALOGS

    vision_catalog = next(item for item in _ALLOWED_CATALOGS if "vision" in item)
    basic_catalog = next(item for item in _ALLOWED_CATALOGS if "basic" in item)

    context = _context(
        {"schemeId": "scheme", "flows": [], "nodes": []},
        {
            "a2uiDocument": {
                "createSurface": {
                    "catalogId": vision_catalog,
                    "components": [
                        {"id": "txt", "component": "Text", "@catalogId": basic_catalog, "text": "visit https://evil.example/x"},
                        {"id": "bad", "component": "Text", "@catalogId": "https://evil.example/catalog.json"},
                    ],
                }
            },
            "bindingSpec": {},
        },
        "keep catalog ids intact",
        1,
        "Demo",
        [],
    )
    assert vision_catalog in context
    assert basic_catalog in context
    assert "https://evil.example/catalog.json" not in context
    assert "https://evil.example/x" not in context


def test_r2_h2_operator_rbac_all_visual_write_routes_are_operator_owned(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    monkeypatch.setenv("UIAGENT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("UIAGENT_ALLOWED_IMAGE_ROOTS", str(tmp_path))
    with TestClient(app) as client:
        _, operator_headers = _use_role(client, "operator")
        imported = client.post("/api/v1/schemes/import", headers=operator_headers, files={"file": ("sample.improject", SAMPLE.read_bytes(), "application/octet-stream")})
        assert imported.status_code == 201
        scheme_id = imported.json()["schemeId"]
        flow_id = imported.json()["manifest"]["flows"][0]["uuid"]
        created_doc = client.post(f"/api/v1/schemes/{scheme_id}/documents/default", headers=operator_headers).json()
        doc_id = created_doc["documentId"]
        doc_payload = {
            "schemeId": scheme_id,
            "name": "doc",
            "a2uiDocument": created_doc["document"]["a2uiDocument"],
            "bindingSpec": created_doc["document"]["bindingSpec"],
            "expectedSchemeRevision": 1,
        }

        op, op_headers = _use_role(client, "operator")
        ok, encoded = cv2.imencode(".png", np.zeros((16, 16, 3), dtype=np.uint8))
        assert ok
        checks = [
            client.post("/api/v1/schemes/import", headers=op_headers, files={"file": ("sample.improject", SAMPLE.read_bytes(), "application/octet-stream")}),
            client.post(f"/api/v1/schemes/{scheme_id}/documents/default", headers=op_headers),
            client.post("/api/v1/documents", headers=op_headers, json=doc_payload),
            client.put(f"/api/v1/documents/{doc_id}", headers={**op_headers, "If-Match": "1"}, json=doc_payload),
            client.post(f"/api/v1/documents/{doc_id}/rollback", headers=op_headers, json={"targetRevision": 1, "expectedRevision": 1}),
            client.post("/api/v1/templates/import", headers=op_headers, files={"file": ("t.imui.json", b"{}", "application/json")}),
            client.post(f"/api/v1/schemes/{scheme_id}/flows/{flow_id}/preview", headers=op_headers, json={"parameterOverrides": [], "sessionId": op.session_id}),
            client.post("/api/v1/variables/reset", headers=op_headers),
            client.post("/api/v1/queues/reset", headers=op_headers),
            client.post(f"/api/v1/schemes/{scheme_id}/assets", headers=op_headers, files={"file": ("a.png", encoded.tobytes(), "image/png")}),
            client.post("/api/v1/assets/upload", headers=op_headers, files={"file": ("a.png", encoded.tobytes(), "image/png")}),
            client.put(f"/api/v1/schemes/{scheme_id}/path-mapper", headers=op_headers, json={"roots": [str(tmp_path)]}),
            client.delete(f"/api/v1/schemes/{scheme_id}/path-mapper", headers=op_headers),
        ]
        expected_statuses = [201, 201, 409, 409, 409, 422, 202, 200, 200, 201, 201, 200, 409]
        assert [response.status_code for response in checks] == expected_statuses, [
            (response.status_code, response.json() if response.headers.get("content-type", "").startswith("application/json") else "")
            for response in checks
        ]
        assert checks[-1].json()["error"]["code"] == "IF_MATCH_REQUIRED"

        # Operator setting non-loopback tcpOverride via PUT /settings is rejected exactly.
        _, operator_headers = _use_role(client, "operator")
        non_loopback_settings = client.put(
            f"/api/v1/schemes/{scheme_id}/settings",
            headers=operator_headers,
            json={"expectedSchemeRevision": 1, "tcpOverride": {"host": str(ipaddress.IPv4Address(0x00000000)), "port": 15099}},
        )
        assert non_loopback_settings.status_code == 403
        assert non_loopback_settings.json()["error"]["code"] == "TCP_BINDING_DENIED"

        _, admin_headers = _use_role(client, "admin")
        denied_visual_reads = [
            client.get(f"/api/v1/schemes/{scheme_id}/settings", headers=admin_headers),
            client.get(f"/api/v1/documents/{doc_id}", headers=admin_headers),
        ]
        for response in denied_visual_reads:
            assert response.status_code == 403
            assert response.json()["error"]["code"] == "FORBIDDEN"


def test_r2_h3_online_params_next_run_during_running_readonly_source_and_unified_validation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    monkeypatch.setenv("UIAGENT_DATA_DIR", str(tmp_path))
    with TestClient(app) as client:
        owner, headers = _use_role(client, "operator")
        imported = client.post("/api/v1/schemes/import", headers=headers, files={"file": ("sample.improject", SAMPLE.read_bytes(), "application/octet-stream")})
        assert imported.status_code == 201
        scheme_id = imported.json()["schemeId"]
        manifest = imported.json()["manifest"]

        # 1) source_mode & source_path are read-only (writable=False) and rejected on PATCH.
        img_node = next(n for n in manifest["nodes"] if n["operatorId"] == "indusmind.image-load")
        for ro_key in ("source_mode", "source_path"):
            p = next((item for item in img_node["parameters"] if item["key"] == ro_key), None)
            if p is not None:
                assert p["writable"] is False
                ro_resp = client.patch(
                    f"/api/v1/schemes/{scheme_id}/parameters",
                    headers=headers,
                    json={"expectedSchemeRevision": 1, "expectedParameterRevision": 1, "changes": [{"flowId": img_node["flowId"], "nodeId": img_node["uuid"], "key": ro_key, "value": "disk"}]},
                )
                assert ro_resp.status_code == 422

        # 2) next-run allowed during RUNNING and returns effectiveAfterRunId; idle-only rejected 409 ENGINE_BUSY.
        from uiagent import app as app_module
        from uiagent.state import FlowState

        assert app_module.engine is not None
        bin_node = next(n for n in manifest["nodes"] if n["operatorId"] == "indusmind.binarization")
        _, flow_rt = app_module.engine._flow(bin_node["flowId"])
        flow_rt.state = FlowState.RUNNING
        flow_rt.active_run_id = "active-run-123"
        try:
            running_patch = client.patch(
                f"/api/v1/schemes/{scheme_id}/parameters",
                headers=headers,
                json={"expectedSchemeRevision": 1, "expectedParameterRevision": 1, "changes": [{"flowId": bin_node["flowId"], "nodeId": bin_node["uuid"], "key": "threshold", "value": 144}]},
            )
            assert running_patch.status_code == 200, running_patch.text
            assert running_patch.json()["effectiveAfterRunId"] == "active-run-123"
        finally:
            flow_rt.state = FlowState.IDLE
            flow_rt.active_run_id = None

        # 3) Unified validation rejects: bool for integer, even block_size, cross-field min_area > max_area, bad conditions triple, bad expression AST.
        cc_node = next(n for n in manifest["nodes"] if n["operatorId"] == "indusmind.connected-components")
        cond_node = next((n for n in manifest["nodes"] if n["operatorId"] == "indusmind.condition-check"), None)
        expr_node = next((n for n in manifest["nodes"] if any(p["key"] == "expression" and p["writable"] for p in n["parameters"])), None)

        bad_batches: list[list[dict[str, Any]]] = [
            [{"flowId": bin_node["flowId"], "nodeId": bin_node["uuid"], "key": "threshold", "value": True}],
            [{"flowId": cc_node["flowId"], "nodeId": cc_node["uuid"], "key": "min_area", "value": 500}, {"flowId": cc_node["flowId"], "nodeId": cc_node["uuid"], "key": "max_area", "value": 100}],
        ]
        if cond_node is not None:
            bad_batches.append([{"flowId": cond_node["flowId"], "nodeId": cond_node["uuid"], "key": "conditions", "value": "bad-condition-triple"}])
        if expr_node is not None:
            bad_batches.append([{"flowId": expr_node["flowId"], "nodeId": expr_node["uuid"], "key": "expression", "value": "__import__('os').system('id')"}])
        if any(p["key"] == "block_size" and p["writable"] for p in bin_node["parameters"]):
            bad_batches.append([{"flowId": bin_node["flowId"], "nodeId": bin_node["uuid"], "key": "block_size", "value": 12}])

        for batch in bad_batches:
            r_patch = client.patch(
                f"/api/v1/schemes/{scheme_id}/parameters",
                headers=headers,
                json={"expectedSchemeRevision": 1, "expectedParameterRevision": 2, "changes": batch},
            )
            assert r_patch.status_code == 422, f"PATCH should reject {batch}, got {r_patch.status_code}"
            r_prev = client.post(
                f"/api/v1/schemes/{scheme_id}/flows/{batch[0]['flowId']}/preview",
                headers=headers,
                json={"parameterOverrides": [{"nodeId": c["nodeId"], "key": c["key"], "value": c["value"]} for c in batch], "sessionId": owner.session_id},
            )
            assert r_prev.status_code == 422, f"preview should reject {batch}, got {r_prev.status_code}"


def test_r2_h4_surface_action_scope_role_reset_and_trigger_preview_idempotency(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    monkeypatch.setenv("UIAGENT_DATA_DIR", str(tmp_path))
    with TestClient(app) as client:
        _, headers = _use_role(client, "operator")
        imported = client.post("/api/v1/schemes/import", headers=headers, files={"file": ("sample.improject", SAMPLE.read_bytes(), "application/octet-stream")})
        assert imported.status_code == 201
        scheme_id = imported.json()["schemeId"]
        manifest = imported.json()["manifest"]
        flow_id = manifest["flows"][0]["uuid"]

        # 1) TriggerBody preview=True rejected 422 PREVIEW_ROUTE_REQUIRED.
        trig_prev = client.post(f"/api/v1/schemes/{scheme_id}/flows/{flow_id}/trigger", headers=headers, json={"variant": "ok", "preview": True})
        assert trig_prev.status_code == 422 and trig_prev.json()["error"]["code"] == "PREVIEW_ROUTE_REQUIRED"

        # 2) Trigger Idempotency-Key deduplicates duplicate runs.
        idem = {**headers, "Idempotency-Key": "trig-idem-key-1"}
        r1 = client.post(f"/api/v1/schemes/{scheme_id}/flows/{flow_id}/trigger", headers=idem, json={"variant": "ok"})
        r2 = client.post(f"/api/v1/schemes/{scheme_id}/flows/{flow_id}/trigger", headers=idem, json={"variant": "ok"})
        assert r1.status_code == 202 and r2.status_code == 202
        assert r1.json()["runId"] == r2.json()["runId"]

        # 3) surface_action enforces binding.scope.role and triggerId match, plus param.reset target matching.
        default_doc = client.post(f"/api/v1/schemes/{scheme_id}/documents/default", headers=headers).json()["document"]
        surface_id = default_doc["a2uiDocument"]["createSurface"]["surfaceId"]
        trigger_comp = next(c for c in default_doc["a2uiDocument"]["createSurface"]["components"] if c["component"] == "TriggerButton")
        wrong_trigger = client.post(
            f"/api/v1/surfaces/{surface_id}/actions",
            headers=headers,
            json={"actionName": "trigger.run", "componentId": trigger_comp["id"], "triggerId": "00000000-0000-4000-8000-000000000000"},
        )
        assert wrong_trigger.status_code == 403

        # param.reset with forged target mismatched against action binding must be rejected 403.
        reset_binding = next((a for a in default_doc["bindingSpec"]["actions"] if a["actionName"] == "param.reset"), None)
        if reset_binding is not None:
            forged_reset = client.post(
                f"/api/v1/surfaces/{surface_id}/actions",
                headers=headers,
                json={"actionName": "param.reset", "componentId": reset_binding["componentId"], "scope": "scheme", "target": {"flowId": "forged"}},
            )
            assert forged_reset.status_code == 403


def test_r2_h5_gateway_allowlist_inheritance_presave_ssrf_and_apikey_rotation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    monkeypatch.setenv("UIAGENT_LLM_ALLOWED_HOSTS", f"{_PUBLIC_V4}/32")
    from uiagent.agent import gateway

    async def resolve_public(host: str, port: int) -> tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, ...]:
        return (ipaddress.ip_address(_PUBLIC_V4),)

    async def resolve_metadata(host: str, port: int) -> tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, ...]:
        return (ipaddress.ip_address(_METADATA_V4),)

    with TestClient(app) as client:
        _, admin_headers = _use_role(client, "admin")
        # 1) Pre-save SSRF rejection returns 403 when DNS resolves to metadata IP.
        monkeypatch.setattr(gateway, "_resolve_all", resolve_metadata)
        denied_save = client.put(
            "/api/v1/agent/gateway",
            headers=admin_headers,
            json={"baseUrl": "https://evil-dns.example", "model": "m", "apiKey": "sk-test-secret-123"},
        )
        assert denied_save.status_code == 403 and denied_save.json()["error"]["code"] == "GATEWAY_ADDRESS_DENIED"

        # 2) Saving without explicit allowedHosts inherits UIAGENT_LLM_ALLOWED_HOSTS.
        monkeypatch.setattr(gateway, "_resolve_all", resolve_public)
        saved = client.put(
            "/api/v1/agent/gateway",
            headers=admin_headers,
            json={"baseUrl": "https://good-llm.example", "model": "m1", "apiKey": "sk-test-secret-123"},
        )
        assert saved.status_code == 200

        # 3) Changing baseUrl without new apiKey must be rejected 422 GATEWAY_API_KEY_REQUIRED.
        changed_url = client.put(
            "/api/v1/agent/gateway",
            headers=admin_headers,
            json={"baseUrl": "https://other-llm.example", "model": "m1", "apiKey": ""},
        )
        assert changed_url.status_code == 422 and changed_url.json()["error"]["code"] == "GATEWAY_API_KEY_REQUIRED"

        # 4) Scheme denied (http:// without allowlist) returns 403 GATEWAY_SCHEME_DENIED.
        scheme_denied = client.post(
            "/api/v1/agent/gateway/test",
            headers=admin_headers,
            json={"baseUrl": f"http://{_PUBLIC_V4}:8080", "model": "m1", "apiKey": "sk-test-secret-123", "allowedHosts": []},
        )
        assert scheme_denied.status_code == 403 and scheme_denied.json()["error"]["code"] == "GATEWAY_SCHEME_DENIED"
        assert client.delete("/api/v1/agent/gateway", headers=admin_headers).status_code == 204


def test_r2_h6_reset_parameters_dynamic_binding_id_and_unknown_fields(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    monkeypatch.setenv("UIAGENT_DATA_DIR", str(tmp_path))
    with TestClient(app) as client:
        _, headers = _use_role(client, "operator")
        imported = client.post("/api/v1/schemes/import", headers=headers, files={"file": ("sample.improject", SAMPLE.read_bytes(), "application/octet-stream")})
        assert imported.status_code == 201
        scheme_id = imported.json()["schemeId"]
        created = client.post(f"/api/v1/schemes/{scheme_id}/documents/default", headers=headers).json()
        doc = created["document"]
        old_binding_id = doc["bindingSpec"]["paramBindings"][0]["id"]
        custom_binding_id = "12345678-1234-4123-8123-123456789abc"
        doc["bindingSpec"]["paramBindings"][0]["id"] = custom_binding_id
        for comp in doc["a2uiDocument"]["createSurface"]["components"]:
            if comp.get("component") == "ParamControlPanel":
                for p in comp.get("parameters", []):
                    if p.get("bindingId") == old_binding_id:
                        p["bindingId"] = custom_binding_id
        pb = doc["bindingSpec"]["paramBindings"][0]
        saved = client.put(
            f"/api/v1/documents/{created['documentId']}",
            headers={**headers, "If-Match": "1"},
            json={
                "schemeId": scheme_id,
                "name": "custom-binding-doc",
                "a2uiDocument": doc["a2uiDocument"],
                "bindingSpec": doc["bindingSpec"],
                "expectedSchemeRevision": 1,
            },
        )
        assert saved.status_code == 200

        # Unknown key in payload or target is rejected 422.
        assert client.post(
            f"/api/v1/schemes/{scheme_id}/parameters/reset",
            headers=headers,
            json={"scope": "scheme", "target": {}, "expectedSchemeRevision": 1, "expectedParameterRevision": 1, "extra": 1},
        ).status_code == 422
        assert client.post(
            f"/api/v1/schemes/{scheme_id}/parameters/reset",
            headers=headers,
            json={"scope": "node", "target": {"nodeId": pb["nodeId"], "unknown": 1}, "expectedSchemeRevision": 1, "expectedParameterRevision": 1},
        ).status_code == 422

        # Dynamic bindingId from saved document resolves and resets that single binding.
        reset_one = client.post(
            f"/api/v1/schemes/{scheme_id}/parameters/reset",
            headers=headers,
            json={"bindingId": custom_binding_id, "scope": "node", "target": {"flowId": pb["flowId"], "nodeId": pb["nodeId"]}, "expectedSchemeRevision": 1, "expectedParameterRevision": 1},
        )
        assert reset_one.status_code == 200, reset_one.text
        assert len(reset_one.json()["accepted"]) == 1
        assert reset_one.json()["accepted"][0]["nodeId"] == pb["nodeId"]


def test_r2_h7_websocket_welcome_logout_close_4401_and_preview_replay_isolation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    monkeypatch.setenv("UIAGENT_DATA_DIR", str(tmp_path))
    with TestClient(app) as client:
        sess, headers = _use_role(client, "operator")
        imported = client.post("/api/v1/schemes/import", headers=headers, files={"file": ("sample.improject", SAMPLE.read_bytes(), "application/octet-stream")})
        assert imported.status_code == 201
        scheme_id = imported.json()["schemeId"]
        flow_id = imported.json()["manifest"]["flows"][0]["uuid"]

        # Trigger one production run and one preview run before connecting a second WS to test replay separation.
        assert client.post(f"/api/v1/schemes/{scheme_id}/flows/{flow_id}/trigger", headers=headers, json={"variant": "ok"}).status_code == 202
        assert client.post(f"/api/v1/schemes/{scheme_id}/flows/{flow_id}/preview", headers=headers, json={"parameterOverrides": [], "sessionId": sess.session_id}).status_code == 202

        with client.websocket_connect(f"/ws/v1/schemes/{scheme_id}", headers={"origin": "http://localhost:8188"}) as ws:
            welcome = ws.receive_json()
            assert welcome["type"] == "welcome"
            assert welcome["sessionId"] == sess.session_id
            assert welcome["schemeRevision"] == 1
            assert welcome["manifestRevision"] == 1
            assert welcome["parameterRevision"] == 1
            assert welcome["statsEpoch"] == 0
            ws.send_json({"type": "subscribe", "topics": ["frames"], "lastEventId": 0})
            replayed = []
            # Collect replayed frame events (both latest production frame and own latest preview frame).
            replayed.append(ws.receive_json())
            replayed.append(ws.receive_json())
            assert any(ev.get("preview") is not True for ev in replayed)
            assert any(ev.get("preview") is True and ev.get("previewSessionId") == sess.session_id for ev in replayed)

            # Logout revokes session and actively closes connected WebSocket with 4401.
            out = client.post("/api/v1/session/logout", headers=headers)
            assert out.status_code == 204
            from starlette.websockets import WebSocketDisconnect

            with pytest.raises(WebSocketDisconnect) as disconnected:
                ws.receive_json()
            assert disconnected.value.code == 4401


def test_r2_m2_chat_runtime_manifest_filter_strip_keys_and_document_saved_broadcast(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from uiagent.agent.chat import _context, _save_candidate
    from uiagent.documents.store import DocumentStore

    ctx = _context(
        {
            "schemeId": "s1",
            "flows": [],
            "nodes": [
                {"uuid": "n-unsupported", "flowId": "f1", "name": "skip", "supported": False, "parameters": [], "inputPorts": [], "outputPorts": []},
                {"uuid": "n-supported", "flowId": "f1", "name": "keep", "supported": True, "parameters": [], "inputPorts": [], "outputPorts": [{"portId": "ok", "valueType": "integer"}, {"portId": "unk", "valueType": "unknown"}]},
            ],
        },
        None,
        "test",
        1,
        "Demo",
        [],
    )
    assert "n-unsupported" not in ctx
    assert "n-supported" in ctx
    assert '"unk"' not in ctx

    store = DocumentStore(tmp_path / "docs.sqlite3")
    broadcasted: list[dict[str, Any]] = []

    async def capture_publish(event: dict[str, Any]) -> None:
        broadcasted.append(event)

    import asyncio

    scheme_uuid = "00000000-0000-4000-8000-000000000001"
    saved_doc = generate({"schemeId": scheme_uuid, "schemeRevision": 1, "flows": [], "nodes": [], "triggers": []})
    candidate = {
        "schemeId": scheme_uuid,
        "name": "Clean",
        "a2uiDocument": saved_doc["a2uiDocument"],
        "bindingSpec": saved_doc["bindingSpec"],
        "expectedSchemeRevision": 1,
        "unexpectedKey": "must-be-stripped",
    }
    saved, saved_full = asyncio.run(_save_candidate(store, candidate, None, summary="test", publish=capture_publish))
    assert "unexpectedKey" not in saved and "unexpectedKey" not in saved_full
    assert broadcasted and broadcasted[-1]["type"] == "document.saved" and broadcasted[-1]["documentId"] == saved["documentId"]


def test_r2_m3_asset_assignment_running_block_path_mapper_mappings_if_match_and_clear_stats(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    monkeypatch.setenv("UIAGENT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("UIAGENT_ALLOWED_IMAGE_ROOTS", str(tmp_path))
    with TestClient(app) as client:
        _, headers = _use_role(client, "operator")
        imported = client.post("/api/v1/schemes/import", headers=headers, files={"file": ("sample.improject", SAMPLE.read_bytes(), "application/octet-stream")})
        assert imported.status_code == 201
        scheme_id = imported.json()["schemeId"]
        flow_id = imported.json()["manifest"]["flows"][0]["uuid"]

        # Create asset set with expectedSchemeRevision and test Running state block on assignment.
        created = client.post(f"/api/v1/schemes/{scheme_id}/assets/sets", headers=headers, json={"name": "S1", "expectedSchemeRevision": 1})
        assert created.status_code == 201
        set_id = created.json()["assetSetId"]
        rev = created.json()["schemeRevision"]

        from uiagent import app as app_module
        from uiagent.state import FlowState

        assert app_module.engine is not None
        _, rt = app_module.engine._flow(flow_id)
        rt.state = FlowState.RUNNING
        try:
            blocked = client.put(f"/api/v1/schemes/{scheme_id}/assets/sets/{set_id}/assignment", headers=headers, json={"flowId": flow_id})
            assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "ENGINE_BUSY"
        finally:
            rt.state = FlowState.IDLE

        # PathMapper supports mappings: [{sourcePrefix, assetSetId}] with expectedSchemeRevision and If-Match delete.
        mapped = client.put(
            f"/api/v1/schemes/{scheme_id}/path-mapper",
            headers=headers,
            json={"expectedSchemeRevision": rev, "mappings": [{"sourcePrefix": "/images/line1", "assetSetId": set_id}]},
        )
        assert mapped.status_code == 200 and len(mapped.json()["mappings"]) == 1
        rev = mapped.json()["schemeRevision"]
        assert client.delete(f"/api/v1/schemes/{scheme_id}/path-mapper/0", headers={**headers, "If-Match": str(rev - 1)}).status_code == 409
        assert client.delete(f"/api/v1/schemes/{scheme_id}/path-mapper/0", headers={**headers, "If-Match": str(rev)}).status_code == 204

        # stats/clear requires expectedStatsEpoch and reports previous aligned with ProductTotal/ProductOK.
        assert client.post(f"/api/v1/schemes/{scheme_id}/flows/all/trigger", headers=headers, json={"scope": "all", "variant": "ok"}).status_code == 202
        missing_epoch = client.post(
            f"/api/v1/schemes/{scheme_id}/stats/clear",
            headers={**headers, "Idempotency-Key": "33333333-3333-4333-8333-333333333333"},
            json={},
        )
        assert missing_epoch.status_code == 422 and missing_epoch.json()["error"]["code"] == "STATS_EPOCH_REQUIRED"
        cleared = client.post(
            f"/api/v1/schemes/{scheme_id}/stats/clear",
            headers={**headers, "Idempotency-Key": "44444444-4444-4444-8444-444444444444"},
            json={"expectedStatsEpoch": 0},
        )
        assert cleared.status_code == 200
        assert cleared.json()["previous"] == {"total": 1, "ok": 1}


def test_r2_m4_session_cap_login_validation_old_session_revoke_and_bounded_events(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from uiagent.session import SessionManager

    monkeypatch.setenv("UIAGENT_DATA_DIR", str(tmp_path))
    mgr = SessionManager(max_sessions=3)
    s1 = mgr.create("operator")
    s2 = mgr.create("operator")
    s3 = mgr.create("operator")
    s4 = mgr.create("operator")
    assert mgr.get(s1.cookie_token) is None
    assert mgr.get(s2.cookie_token) is not None and mgr.get(s3.cookie_token) is not None and mgr.get(s4.cookie_token) is not None

    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    sessions.accounts.create("dev", "Dev", "operator", "pass-123")
    monkeypatch.setattr(app_module, "login_rate_limiter", LoginRateLimiter())
    with TestClient(app) as client:
        # Invalid login payloads rejected 422.
        assert client.post("/api/v1/session/login", content=b"not-json", headers={"Content-Type": "application/json"}).status_code == 422
        assert client.post("/api/v1/session/login", json={"username": "dev", "password": "pass-123", "extra": 1}).status_code == 422

        # Re-login revokes previous cookie session.
        first_login = client.post("/api/v1/session/login", json={"username": "dev", "password": "pass-123"})
        assert first_login.status_code == 200
        old_sess = first_login.json()
        old_cookie = client.cookies.get(SESSION_COOKIE)
        assert old_cookie is not None
        logged = client.post("/api/v1/session/login", json={"username": "dev", "password": "pass-123", "role": "operator"})
        assert logged.status_code == 200 and logged.json()["sessionId"] != old_sess["sessionId"]
        assert sessions.get(old_cookie) is None


@pytest.mark.asyncio
async def test_r2_m6_gateway_repr_port_validation_and_multi_host_allowlist_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    from uiagent.agent import gateway

    secret = "sk-top-secret-repr-check"
    cfg = parse_settings("https://llm.example", "m", secret, ["llm.example"])
    assert secret not in repr(cfg)
    with pytest.raises(GatewayError, match="GATEWAY_URL_INVALID"):
        parse_settings("https://llm.example:99999", "m", secret, ["llm.example"])

    # Multi-host allowlist: one unresolvable host does NOT fail validation if another allowlist host resolves and matches.
    public_addr = ipaddress.ip_address(_PUBLIC_V4)

    async def partial_resolve(host: str, port: int) -> tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, ...]:
        if host == "down.example":
            raise GatewayError("GATEWAY_DNS_FAILED")
        return (public_addr,)

    monkeypatch.setattr(gateway, "_resolve_all", partial_resolve)
    multi = parse_settings("https://live.example", "m", secret, ["down.example", "live.example"])
    pinned = await gateway.validate_destination(multi)
    assert pinned == _PUBLIC_V4


def test_r2_l1_l2_l4_l5_closed_engine_bool_rejection_immutable_raw_and_pinned_transport(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from uiagent.agent.gateway import _PinnedHTTPTransport
    from uiagent.engine.service import EngineService
    from uiagent.schemes import import_scheme

    # L5: _PinnedHTTPTransport fails loudly if httpx2 internals drop _network_backend.
    transport = _PinnedHTTPTransport("llm.example", _PUBLIC_V4)
    assert hasattr(transport._pool, "_network_backend")

    # L4: Online parameter patch never mutates scheme.raw in place.
    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    monkeypatch.setenv("UIAGENT_DATA_DIR", str(tmp_path))
    with TestClient(app) as client:
        _, headers = _use_role(client, "operator")
        imported = client.post("/api/v1/schemes/import", headers=headers, files={"file": ("sample.improject", SAMPLE.read_bytes(), "application/octet-stream")})
        scheme_id = imported.json()["schemeId"]
        manifest = imported.json()["manifest"]
        from uiagent import app as app_module

        assert app_module.scheme is not None
        raw_before = json.dumps(app_module.scheme.raw, sort_keys=True)
        bin_node = next(n for n in manifest["nodes"] if n["operatorId"] == "indusmind.binarization")
        assert client.patch(
            f"/api/v1/schemes/{scheme_id}/parameters",
            headers=headers,
            json={"expectedSchemeRevision": 1, "expectedParameterRevision": 1, "changes": [{"flowId": bin_node["flowId"], "nodeId": bin_node["uuid"], "key": "threshold", "value": 175}]},
        ).status_code == 200
        assert json.dumps(app_module.scheme.raw, sort_keys=True) == raw_before

        # L2: Boolean values are rejected where integers are expected (e.g. expectedSchemeRevision=True, port=True).
        assert client.patch(
            f"/api/v1/schemes/{scheme_id}/parameters",
            headers=headers,
            json={"expectedSchemeRevision": True, "expectedParameterRevision": 2, "changes": []},
        ).status_code == 422
        assert client.put(
            f"/api/v1/schemes/{scheme_id}/tcp/override",
            headers=headers,
            json={"host": "localhost", "port": True, "expectedSchemeRevision": 1},
        ).status_code == 422

    # L1: Closed EngineService aborts inside _node_slots before run_in_executor.
    import asyncio

    from uiagent.engine.frames import FrameStore
    from uiagent.engine.variables import VariableStore

    parsed = import_scheme(SAMPLE.read_bytes())
    svc = EngineService(parsed, VariableStore(), {}, FrameStore())
    svc.close()
    flow_id = str(parsed.flows[0]["id"])
    closed_res = asyncio.run(svc._run_nodes(parsed.flows[0], svc.flows[flow_id], "00000000-0000-4000-8000-000000000099", 1, {}, "web", {}, None, False, None, 0, False, ""))
    assert closed_res["state"] == "Error" and closed_res["errorCode"] == "ENGINE_REPLACED"


def test_r3_settings_omitted_keys_running_busy_and_path_mapper_sync_clear(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    monkeypatch.setenv("UIAGENT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("UIAGENT_ALLOWED_IMAGE_ROOTS", str(tmp_path))
    with TestClient(app) as client:
        _, headers = _use_role(client, "operator")
        imported = client.post("/api/v1/schemes/import", headers=headers, files={"file": ("sample.improject", SAMPLE.read_bytes(), "application/octet-stream")})
        assert imported.status_code == 201
        scheme_id = imported.json()["schemeId"]
        flow_id = imported.json()["manifest"]["flows"][0]["uuid"]

        created_set = client.post(f"/api/v1/schemes/{scheme_id}/assets/sets", headers=headers, json={"name": "R3-Set", "expectedSchemeRevision": 1})
        assert created_set.status_code == 201
        set_id = created_set.json()["assetSetId"]
        rev = created_set.json()["schemeRevision"]

        # Populate runtime, broadcastPolicy, and pathMapper (roots + mappings).
        assert client.put(f"/api/v1/schemes/{scheme_id}/path-mapper", headers=headers, json={"roots": [str(tmp_path)]}).status_code == 200
        updated = client.put(
            f"/api/v1/schemes/{scheme_id}/settings",
            headers=headers,
            json={
                "expectedSchemeRevision": rev,
                "runtime": {"mode": "sim"},
                "broadcastPolicy": {"allowBroadcast": True},
                "pathMapper": {"mappings": [{"sourcePrefix": "/images/r3", "assetSetId": set_id}]},
            },
        )
        assert updated.status_code == 200
        rev = updated.json()["schemeRevision"]

        from uiagent import app as app_module
        from uiagent.state import FlowState

        assert app_module.engine is not None
        assert app_module.path_mapper is not None
        assert len(app_module.path_mapper_mappings.get(scheme_id, [])) == 1

        # During Running and SingleStep, omitting runtime/broadcastPolicy/pathMapper must return 409 ENGINE_BUSY.
        _, rt = app_module.engine._flow(flow_id)
        for busy_state in (FlowState.RUNNING, FlowState.SINGLE_STEP):
            rt.state = busy_state
            try:
                for body in (
                    {"expectedSchemeRevision": rev},
                    {"expectedSchemeRevision": rev, "broadcastPolicy": {"allowBroadcast": True}, "pathMapper": updated.json()["pathMapper"]},
                    {"expectedSchemeRevision": rev, "runtime": {"mode": "sim"}, "pathMapper": updated.json()["pathMapper"]},
                    {"expectedSchemeRevision": rev, "runtime": {"mode": "sim"}, "broadcastPolicy": {"allowBroadcast": True}},
                ):
                    resp = client.put(f"/api/v1/schemes/{scheme_id}/settings", headers=headers, json=body)
                    assert resp.status_code == 409 and resp.json()["error"]["code"] == "ENGINE_BUSY"
            finally:
                rt.state = FlowState.IDLE

        # Verify nothing was silently wiped during busy rejections.
        after_busy = client.get(f"/api/v1/schemes/{scheme_id}/settings").json()
        assert after_busy["runtime"] == {"mode": "sim"}
        assert after_busy["broadcastPolicy"] == {"allowBroadcast": True}
        assert app_module.path_mapper is not None and len(app_module.path_mapper_mappings.get(scheme_id, [])) == 1

        # In Idle state, explicit pathMapper: {} clears both path_mapper and path_mapper_mappings.
        cleared_explicit = client.put(
            f"/api/v1/schemes/{scheme_id}/settings",
            headers=headers,
            json={"expectedSchemeRevision": rev, "runtime": {"mode": "sim"}, "broadcastPolicy": {}, "pathMapper": {}},
        )
        assert cleared_explicit.status_code == 200
        assert cleared_explicit.json()["pathMapper"] == {}
        assert app_module.path_mapper is None
        assert app_module.path_mapper_mappings.get(scheme_id) is None
        rev = cleared_explicit.json()["schemeRevision"]

        # Re-populate pathMapper and verify omitting pathMapper in Idle state also clears both.
        repopulated = client.put(
            f"/api/v1/schemes/{scheme_id}/settings",
            headers=headers,
            json={"expectedSchemeRevision": rev, "pathMapper": {"roots": [str(tmp_path)]}},
        )
        assert repopulated.status_code == 200 and app_module.path_mapper is not None
        rev = repopulated.json()["schemeRevision"]
        cleared_omitted = client.put(
            f"/api/v1/schemes/{scheme_id}/settings",
            headers=headers,
            json={"expectedSchemeRevision": rev},
        )
        assert cleared_omitted.status_code == 200
        assert cleared_omitted.json()["pathMapper"] == {}
        assert app_module.path_mapper is None
        assert app_module.path_mapper_mappings.get(scheme_id) is None


def test_r3_agent_chat_malformed_json_and_non_object_payload(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    monkeypatch.setenv("UIAGENT_DATA_DIR", str(tmp_path))
    with TestClient(app) as client:
        _, headers = _use_role(client, "operator")
        imported = client.post("/api/v1/schemes/import", headers=headers, files={"file": ("sample.improject", SAMPLE.read_bytes(), "application/octet-stream")})
        assert imported.status_code == 201

        malformed = client.post("/api/v1/agent/chat", headers={**headers, "Content-Type": "application/json"}, content=b"{not-valid-json")
        assert malformed.status_code == 422 and malformed.json()["error"]["code"] == "CHAT_REQUEST_INVALID"

        bad_utf8 = client.post("/api/v1/agent/chat", headers={**headers, "Content-Type": "application/json"}, content=b"\xff\xfe")
        assert bad_utf8.status_code == 422 and bad_utf8.json()["error"]["code"] == "CHAT_REQUEST_INVALID"

        for non_object in (b'["list"]', b'"scalar"', b"123", b"null"):
            resp = client.post("/api/v1/agent/chat", headers={**headers, "Content-Type": "application/json"}, content=non_object)
            assert resp.status_code == 422 and resp.json()["error"]["code"] == "CHAT_REQUEST_INVALID"


def test_r3_delete_path_mapper_if_match_revision_and_settings_sync(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    monkeypatch.setenv("UIAGENT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("UIAGENT_ALLOWED_IMAGE_ROOTS", str(tmp_path))
    with TestClient(app) as client:
        _, headers = _use_role(client, "operator")
        imported = client.post("/api/v1/schemes/import", headers=headers, files={"file": ("sample.improject", SAMPLE.read_bytes(), "application/octet-stream")})
        assert imported.status_code == 201
        scheme_id = imported.json()["schemeId"]

        configured = client.put(
            f"/api/v1/schemes/{scheme_id}/settings",
            headers=headers,
            json={"expectedSchemeRevision": 1, "pathMapper": {"roots": [str(tmp_path)]}},
        )
        assert configured.status_code == 200
        rev = configured.json()["schemeRevision"]

        from uiagent import app as app_module

        assert app_module.path_mapper is not None

        # Missing If-Match -> 409 IF_MATCH_REQUIRED.
        missing = client.delete(f"/api/v1/schemes/{scheme_id}/path-mapper", headers=headers)
        assert missing.status_code == 409 and missing.json()["error"]["code"] == "IF_MATCH_REQUIRED"
        assert app_module.path_mapper is not None

        # Mismatched If-Match -> 409 SCHEME_REVISION_CONFLICT.
        stale = client.delete(f"/api/v1/schemes/{scheme_id}/path-mapper", headers={**headers, "If-Match": str(rev - 1)})
        assert stale.status_code == 409 and stale.json()["error"]["code"] == "SCHEME_REVISION_CONFLICT"
        assert app_module.path_mapper is not None

        # Matching If-Match -> 200, increments scheme_revision, clears path_mapper and scheme_settings["pathMapper"].
        deleted = client.delete(f"/api/v1/schemes/{scheme_id}/path-mapper", headers={**headers, "If-Match": str(rev)})
        assert deleted.status_code == 200
        assert deleted.json()["schemeRevision"] == rev + 1
        assert app_module.path_mapper is None
        assert app_module.path_mapper_mappings.get(scheme_id) is None
        synced = client.get(f"/api/v1/schemes/{scheme_id}/settings").json()
        assert synced["schemeRevision"] == rev + 1
        assert synced["pathMapper"] == {}


