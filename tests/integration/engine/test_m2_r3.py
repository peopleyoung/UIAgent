"""M2 R3 communication health recovery through REST and a real TCP peer."""
from __future__ import annotations

import socket
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from uiagent import app as app_module

SAMPLE = Path(__file__).parents[3] / "examples/02_定子_全局触发_TCP_算法示例版.improject"

pytestmark = pytest.mark.usefixtures("legacy_authenticated_client")


def test_new_broadcast_recovers_health_while_history_remains_retryable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UIAGENT_START_TCP", "1")
    monkeypatch.setenv("UIAGENT_TCP_BIND_HOST", "localhost")
    monkeypatch.setenv("UIAGENT_TCP_BIND_PORT", "0")
    with TestClient(app_module.app) as client:
        imported = client.post("/api/v1/schemes/import", files={"file": ("sample.improject", SAMPLE.read_bytes())})
        assert imported.status_code == 201
        scheme_id = imported.json()["schemeId"]
        manifest = client.get(f"/api/v1/schemes/{scheme_id}/manifest").json()
        trigger = next(t for t in manifest["triggers"] if len(t["targetFlowIds"]) == 1)
        execute = f"/api/v1/schemes/{scheme_id}/triggers/{trigger['uuid']}/execute"
        assert client.post(execute, json={"variant": "ng"}).status_code == 202
        engine = app_module.engine
        assert engine is not None
        failed = [e for e in engine.events if e["type"] == "communication.event"][-1]
        assert failed["status"] == "error" and failed["pending"] == 1
        retry_id = failed["retryId"]
        server = app_module.tcp_server
        assert server is not None and server.server is not None
        port = next(s.getsockname()[1] for s in server.server.sockets if s.family == socket.AF_INET)
        with socket.create_connection(("localhost", port), timeout=3) as peer:
            assert client.post(execute, json={"variant": "ok"}).status_code == 202
            assert "结果:".encode() in peer.recv(8192)
            recovered = [e for e in engine.events if e["type"] == "communication.event"][-1]
            assert recovered["outcome"] == "sent"
            assert recovered["status"] == "connected" and recovered["pending"] == 1
            resent = client.post(f"/api/v1/schemes/{scheme_id}/communication/retry", json={"retryId": retry_id})
            assert resent.status_code == 202 and resent.json()["state"] == "resent"
            assert "结果:".encode() in peer.recv(8192)
            final = [e for e in engine.events if e["type"] == "communication.event"][-1]
            assert final["status"] == "connected" and final["pending"] == 0
