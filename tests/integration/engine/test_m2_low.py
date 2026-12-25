"""M1 residual regressions through the runtime and real RFC 6455 transport."""
from __future__ import annotations

import asyncio
import socket
from pathlib import Path
from uuid import uuid4

import pytest
import uvicorn
import websockets
from uiagent.app import app
from uiagent.engine.queues import AggregateBatch, QueueFullError, QueueRow
from uiagent.engine.service import EngineService
from websockets.exceptions import ConnectionClosedError, InvalidStatus

pytestmark = pytest.mark.usefixtures("legacy_authenticated_client")


def test_unknown_scheme_close_frame_after_origin_check(monkeypatch: pytest.MonkeyPatch) -> None:
    async def case() -> None:
        monkeypatch.setenv("UIAGENT_START_TCP", "0")
        host = socket.gethostbyname("localhost")
        server_socket = socket.socket()
        server_socket.bind((host, 0))
        port = server_socket.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="error", ws="websockets-sansio"))
        task = asyncio.create_task(server.serve(sockets=[server_socket]))
        try:
            for _ in range(200):
                if server.started:
                    break
                await asyncio.sleep(0.01)
            uri = f"ws://localhost:{port}/ws/v1/schemes/{uuid4()}"
            from uiagent.app import sessions

            session = sessions.create("operator")
            async with websockets.connect(uri, origin="http://localhost:5188", family=socket.AF_INET, additional_headers={"Cookie": f"uiagent_session={session.cookie_token}"}) as client:
                with pytest.raises(ConnectionClosedError) as closed:
                    await client.recv()
                assert closed.value.rcvd is not None and closed.value.rcvd.code == 4404
            del closed
            with pytest.raises(InvalidStatus) as denied:
                async with websockets.connect(uri, origin="https://evil.example", family=socket.AF_INET):
                    pass
            assert denied.value.response.status_code == 403
            del denied
            with pytest.raises(InvalidStatus) as missing_origin:
                async with websockets.connect(uri, family=socket.AF_INET):
                    pass
            assert missing_origin.value.response.status_code == 403
            del missing_origin
        finally:
            server.should_exit = True
            await task
            server_socket.close()

    asyncio.run(case())


def test_effect_error_is_reported_and_preview_does_not_change_engine_state(monkeypatch: pytest.MonkeyPatch) -> None:
    import uiagent.app as app_module
    from fastapi.testclient import TestClient

    monkeypatch.setenv("UIAGENT_START_TCP", "0")

    async def effect_error(*args: object, **kwargs: object) -> None:
        raise ValueError("effect rejected")

    monkeypatch.setattr(EngineService, "_commit_effects", effect_error)
    with TestClient(app) as client:
        imported = client.post("/api/v1/schemes/import", files={"file": ("sample.improject", (Path(__file__).parents[3] / "examples/02_定子_全局触发_TCP_算法示例版.improject").read_bytes(), "application/octet-stream")})
        scheme_id = imported.json()["schemeId"]
        flow_id = next(flow["id"] for flow in app_module.scheme.flows if flow.get("name") == "焊接面")
        result = client.post(f"/api/v1/schemes/{scheme_id}/flows/{flow_id}/trigger", json={"variant": "ok"}).json()
        assert result["state"] == "Error" and result["results"] is None
        assert app_module.engine.flows[flow_id].last_error == "effect rejected"
        sess = client.get("/api/v1/session").json()["sessionId"]
        preview = client.post(f"/api/v1/schemes/{scheme_id}/flows/{flow_id}/preview", json={"parameterOverrides": [], "sessionId": sess}).json()
        assert preview["state"] == "Ok"
        assert app_module.engine.flows[flow_id].last_error == "effect rejected"


def test_preview_queue_full_isolated_from_production_state(monkeypatch: pytest.MonkeyPatch) -> None:
    import uiagent.app as app_module
    from fastapi.testclient import TestClient

    monkeypatch.setenv("UIAGENT_START_TCP", "0")

    async def queue_full(*args: object, **kwargs: object) -> dict[str, object]:
        raise QueueFullError("preview-queue")

    monkeypatch.setattr(EngineService, "_run_nodes", queue_full)
    with TestClient(app) as client:
        imported = client.post("/api/v1/schemes/import", files={"file": ("sample.improject", (Path(__file__).parents[3] / "examples/02_定子_全局触发_TCP_算法示例版.improject").read_bytes(), "application/octet-stream")})
        scheme_id = imported.json()["schemeId"]
        flow_id = next(flow["id"] for flow in app_module.scheme.flows if flow.get("name") == "焊接面")
        engine = app_module.engine
        before = len(engine.events)
        sess = client.get("/api/v1/session").json()["sessionId"]
        preview_resp = client.post(f"/api/v1/schemes/{scheme_id}/flows/{flow_id}/preview", json={"parameterOverrides": [], "sessionId": sess})
        assert preview_resp.status_code == 422
        assert engine.flows[flow_id].last_error is None
        assert all(ev.get("preview") is True for ev in list(engine.events)[before:])


def test_retry_trigger_exception_returns_batch_to_failed_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    import uiagent.app as app_module
    from fastapi.testclient import TestClient

    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    with TestClient(app) as client:
        imported = client.post("/api/v1/schemes/import", files={"file": ("sample.improject", (Path(__file__).parents[3] / "examples/02_定子_全局触发_TCP_算法示例版.improject").read_bytes(), "application/octet-stream")})
        scheme_id = imported.json()["schemeId"]
        engine = app_module.engine
        coordinator = engine.coordinator
        batch_id = "retry-low-regression"
        rows = tuple(QueueRow(value="station-result", queue_uuid=queue_id) for queue_id in coordinator.required)
        batch = AggregateBatch(batch_id, rows, coordinator.required, coordinator.stats_epoch, 0.0)
        coordinator._failed[batch_id] = batch
        coordinator.failed_batches.add(batch_id)

        async def busy(*args: object, **kwargs: object) -> dict[str, object]:
            raise RuntimeError("BUSY")

        monkeypatch.setattr(engine, "trigger", busy)
        with pytest.raises(RuntimeError, match="BUSY"):
            client.post(f"/api/v1/schemes/{scheme_id}/batches/{batch_id}/retry", json={"expectedStatsEpoch": coordinator.stats_epoch})
        assert batch_id in coordinator.failed_batches
        assert batch_id not in coordinator._reserved


def test_execute_trigger_maps_replaced_engine_to_conflict(monkeypatch: pytest.MonkeyPatch) -> None:
    import uiagent.app as app_module
    from fastapi.testclient import TestClient

    monkeypatch.setenv("UIAGENT_START_TCP", "0")

    async def replaced(*args: object, **kwargs: object) -> dict[str, object]:
        raise RuntimeError("ENGINE_REPLACED")

    monkeypatch.setattr(EngineService, "trigger", replaced)
    with TestClient(app) as client:
        imported = client.post(
            "/api/v1/schemes/import",
            files={
                "file": (
                    "sample.improject",
                    (Path(__file__).parents[3] / "examples/02_定子_全局触发_TCP_算法示例版.improject").read_bytes(),
                    "application/octet-stream",
                )
            },
        )
        scheme_id = imported.json()["schemeId"]
        trigger_id = app_module.scheme.manifest()["triggers"][0]["uuid"]

        response = client.post(
            f"/api/v1/schemes/{scheme_id}/triggers/{trigger_id}/execute",
            json={"origin": "web"},
        )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ENGINE_REPLACED"


def test_engine_close_advances_flow_epochs_and_rejects_new_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    import uiagent.app as app_module
    from fastapi.testclient import TestClient

    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    with TestClient(app) as client:
        imported = client.post(
            "/api/v1/schemes/import",
            files={
                "file": (
                    "sample.improject",
                    (Path(__file__).parents[3] / "examples/02_定子_全局触发_TCP_算法示例版.improject").read_bytes(),
                    "application/octet-stream",
                )
            },
        )
        assert imported.status_code == 201
        engine = app_module.engine
        epochs = {flow_id: runtime.epoch for flow_id, runtime in engine.flows.items()}
        engine.close()

        assert {flow_id: runtime.epoch for flow_id, runtime in engine.flows.items()} == {
            flow_id: epoch + 1 for flow_id, epoch in epochs.items()
        }
        with pytest.raises(RuntimeError, match="ENGINE_REPLACED"):
            asyncio.run(engine.trigger(next(iter(engine.flows))))
