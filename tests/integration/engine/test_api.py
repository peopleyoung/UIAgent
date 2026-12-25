from __future__ import annotations

import asyncio
import json
import os
import struct
from pathlib import Path

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from uiagent.app import app

PROJECT = Path(__file__).parents[3]
SAMPLE = PROJECT / "examples/02_定子_全局触发_TCP_算法示例版.improject"

pytestmark = pytest.mark.usefixtures("legacy_authenticated_client")


@pytest.fixture(autouse=True)
def use_ephemeral_tcp_port(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UIAGENT_TCP_BIND_PORT", "0")


def test_multipart_runtime_frames_ws_stats_and_asset_errors(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("UIAGENT_START_TCP", "1")
    monkeypatch.setenv("UIAGENT_TCP_BIND_HOST", "127.0.0.1")
    monkeypatch.setenv("UIAGENT_TCP_BIND_PORT", "0")
    monkeypatch.setenv("UIAGENT_ALLOWED_IMAGE_ROOTS", str(tmp_path))
    with TestClient(app) as client:
        assert client.get("/api/v1/health").json()["uptimeSeconds"] >= 0
        response = client.post("/api/v1/schemes/import", files={"file": ("sample.improject", SAMPLE.read_bytes(), "application/octet-stream")})
        assert response.status_code == 201
        assert response.json()["counts"]["nodes"] == 51
        scheme_id = response.json()["schemeId"]
        assert client.get("/api/v1/ready").json()["operators"] == 14
        mapper = client.put(f"/api/v1/schemes/{scheme_id}/path-mapper", json={"roots": [str(tmp_path)]})
        assert mapper.status_code == 200
        assert client.put(f"/api/v1/schemes/{scheme_id}/path-mapper", json={"roots": []}).status_code == 422
        assert client.delete(f"/api/v1/schemes/{scheme_id}/path-mapper", headers={"If-Match": str(mapper.json()["schemeRevision"])}).status_code == 200
        success, encoded = cv2.imencode(".png", np.zeros((8, 8), dtype=np.uint8))
        assert success
        valid_asset = client.post(f"/api/v1/schemes/{scheme_id}/assets", files={"file": ("small.png", encoded.tobytes(), "image/png")})
        assert valid_asset.status_code == 201 and valid_asset.json()["width"] == 8
        uploaded_set = [
            client.post("/api/v1/assets/upload", files={"file": (f"uploaded-{index}.png", encoded.tobytes(), "image/png")})
            for index in range(2)
        ]
        assert all(item.status_code == 201 for item in uploaded_set)
        assert len({item.json()["assetId"] for item in uploaded_set}) == 2
        exported = client.get(f"/api/v1/schemes/{scheme_id}/export")
        assert exported.status_code == 200 and len(exported.headers["x-scheme-sha256"]) == 64

        with client.websocket_connect(f"/ws/v1/schemes/{scheme_id}", headers={"origin": "http://localhost:8188"}) as socket:
            assert socket.receive_json()["type"] == "welcome"
            socket.send_json({"type": "subscribe", "topics": ["engine", "frames", "queues", "statistics"]})
            trigger = client.post(f"/api/v1/schemes/{scheme_id}/flows/all/trigger", json={"scope": "all", "variant": "ok"})
            assert trigger.status_code == 202
            assert trigger.json()["state"] == "Ok"
            frame_id = trigger.json()["results"][0]["frameId"]
            frame = client.get(f"/api/v1/frames/{frame_id}")
            assert frame.status_code == 200 and frame.headers["content-type"] == "image/jpeg"
            assert frame.headers["x-frame-id"] == frame_id
            ws_events = []
            for _ in range(40):
                ws_events.append(socket.receive_json())
                types_seen = {event["type"] for event in ws_events}
                if "engine.state" in types_seen and "frame.updated" in types_seen:
                    break
            event_types = {event["type"] for event in ws_events}
            assert "engine.state" in event_types
            assert "frame.updated" in event_types
            sequence_numbers = [event["seq"] for event in ws_events]
            assert sequence_numbers == sorted(set(sequence_numbers))

        variables = client.get("/api/v1/variables").json()["variables"]
        assert variables == {"ProductTotal": 1, "ProductOK": 1}
        assert all(item["depth"] == 0 for item in client.get("/api/v1/queues").json()["queues"].values())

        ng = client.post(f"/api/v1/schemes/{scheme_id}/flows/all/trigger", json={"scope": "all", "variant": "ng"})
        assert ng.status_code == 202
        station_results = ng.json()["results"]
        assert [item["outputs"]["region_count"] for item in station_results] == [1, 1, 1]
        assert [item["outputs"]["ok_ng"] for item in station_results] == [False, False, False]
        assert client.get("/api/v1/variables").json()["variables"] == {"ProductTotal": 2, "ProductOK": 1}

        large_png = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + struct.pack(">II", 4097, 4097) + b"\x08\x02\x00\x00\x00"
        large_jpeg = b"\xff\xd8\xff\xc0\x00\x11\x08" + struct.pack(">HH", 4097, 4097) + bytes(10)
        large_webp_vp8x = b"RIFF" + bytes(4) + b"WEBPVP8X" + bytes(8) + (4096).to_bytes(3, "little") + (4096).to_bytes(3, "little")
        large_webp_vp8l = b"RIFF" + bytes(4) + b"WEBPVP8L" + bytes(4) + b"\x2f" + (4096 | (4096 << 14)).to_bytes(4, "little")
        large_webp_vp8 = b"RIFF" + bytes(4) + b"WEBPVP8 " + bytes(7) + b"\x9d\x01\x2a" + struct.pack("<HH", 4097, 4097)
        large_bmp = b"BM" + bytes(16) + struct.pack("<ii", 4097, 4097)
        tiff_entries = b"".join(struct.pack("<HHI", tag, 4, 1) + struct.pack("<I", size) for tag, size in ((256, 4097), (257, 4097)))
        large_tiff = b"II*\x00" + struct.pack("<I", 8) + struct.pack("<H", 2) + tiff_entries + bytes(4)
        for filename, image in (("large.png", large_png), ("large.jpg", large_jpeg), ("large-vp8.webp", large_webp_vp8), ("large-vp8l.webp", large_webp_vp8l), ("large-vp8x.webp", large_webp_vp8x), ("large.bmp", large_bmp), ("large.tiff", large_tiff)):
            too_large = client.post(f"/api/v1/schemes/{scheme_id}/assets", files={"file": (filename, image, "application/octet-stream")})
            assert too_large.status_code == 422
            assert too_large.json()["error"]["requestId"]
            assert too_large.headers["x-request-id"] == too_large.json()["error"]["requestId"]
        truncated = client.post(f"/api/v1/schemes/{scheme_id}/assets", files={"file": ("broken.png", b"\x89PNG\r\n\x1a\n" + bytes(25), "image/png")})
        assert truncated.status_code == 422
        assert client.post(f"/api/v1/schemes/{scheme_id}/stats/clear", json={"expectedStatsEpoch": 0}).json()["statsEpoch"] == 1

        try:
            with client.websocket_connect(f"/ws/v1/schemes/{scheme_id}", headers={"origin": "http://evil.example.com"}):
                raise AssertionError("cross-origin websocket was accepted")
        except WebSocketDisconnect:
            pass


def test_reimport_same_scheme_keeps_frame_sequence_monotonic_and_ws_live() -> None:
    with TestClient(app) as client:
        imported = client.post("/api/v1/schemes/import", files={"file": ("sample.improject", SAMPLE.read_bytes())})
        scheme_id = imported.json()["schemeId"]
        trigger = f"/api/v1/schemes/{scheme_id}/flows/all/trigger"
        with client.websocket_connect(f"/ws/v1/schemes/{scheme_id}", headers={"origin": "http://localhost:8188"}) as socket:
            socket.receive_json()
            socket.send_json({"type": "subscribe", "topics": ["frames"]})
            first_run = client.post(trigger, json={"scope": "all", "variant": "ok"})
            assert first_run.status_code == 202
            first_run_ids = {result["runId"] for result in first_run.json()["results"]}
            first_frame = None
            for _ in range(32):
                event = socket.receive_json()
                if event.get("type") == "frame.updated" and event.get("runId") in first_run_ids:
                    first_frame = event
                    if first_frame["frameSeq"] >= 3:
                        break
            assert first_frame is not None and first_frame["frameSeq"] >= 3
            previous_seq = first_frame["frameSeq"]

            repeated = client.post("/api/v1/schemes/import", files={"file": ("sample.improject", SAMPLE.read_bytes())})
            assert repeated.status_code == 201 and repeated.json()["schemeId"] == scheme_id
            ng_run = client.post(trigger, json={"scope": "all", "variant": "ng"})
            assert ng_run.status_code == 202
            ng_run_ids = {result["runId"] for result in ng_run.json()["results"]}
            ng_frame = None
            for _ in range(32):
                event = socket.receive_json()
                if event.get("type") == "frame.updated" and event.get("runId") in ng_run_ids:
                    model = event["dataModel"]
                    if model["okNg"] is False:
                        ng_frame = event
                        break
            assert ng_frame is not None
            assert ng_frame["frameSeq"] > previous_seq
            assert ng_frame["dataModel"]["overlays"]
            assert ng_frame["dataModel"]["regionCount"] == 1


def test_tcp_four_triggers_use_runtime_and_return_origin_payload(monkeypatch) -> None:
    monkeypatch.setenv("UIAGENT_START_TCP", "1")
    monkeypatch.setenv("UIAGENT_TCP_BIND_HOST", "127.0.0.1")
    monkeypatch.setenv("UIAGENT_TCP_BIND_PORT", "0")
    with TestClient(app) as client:
        imported = client.post("/api/v1/schemes/import", files={"file": ("sample.improject", SAMPLE.read_bytes(), "application/octet-stream")})
        assert imported.status_code == 201
        from uiagent import app as app_module

        port = app_module.tcp_server.server.sockets[0].getsockname()[1]

        async def send(payload: bytes) -> list[bytes]:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(payload)
            await writer.drain()
            results: list[bytes] = []
            try:
                while True:
                    try:
                        result = await asyncio.wait_for(reader.readline(), 0.5)
                    except TimeoutError:
                        break
                    if not result:
                        break
                    results.append(result)
            finally:
                writer.close()
                await writer.wait_closed()
            return results

        for payload in (b"weld_surface,trigger\n", b"crown_surface,trigger\n", b"outer_surface,trigger\n", b"all,trigger\n"):
            received = client.portal.call(send, payload)
            assert received and all(item.endswith(b"\r\n") for item in received)
            if payload.startswith(b"all,"):
                assert any("产品总计:".encode() in item for item in received)
            else:
                assert any("结果:".encode() in item for item in received)


def _exercise_real_tcp_aggregate_origins(mixed: bool) -> tuple[bytes, bytes | None, list[dict[str, object]]]:
    with TestClient(app) as client:
        imported = client.post("/api/v1/schemes/import", files={"file": ("sample.improject", SAMPLE.read_bytes(), "application/octet-stream")})
        assert imported.status_code == 201
        from uiagent import app as app_module

        assert app_module.tcp_server is not None and app_module.tcp_server.server is not None
        port = app_module.tcp_server.server.sockets[0].getsockname()[1]

        async def scenario() -> tuple[bytes, bytes | None]:
            reader_a, writer_a = await asyncio.open_connection("127.0.0.1", port)
            reader_b, writer_b = await asyncio.open_connection("127.0.0.1", port)

            async def send_station(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, payload: bytes) -> bytes:
                writer.write(payload)
                await writer.drain()
                response = await asyncio.wait_for(reader.readline(), 2.0)
                assert response.endswith(b"\r\n") and "结果:".encode() in response
                return response

            try:
                station_messages = (
                    b"weld_surface,trigger\n",
                    b"crown_surface,trigger\n",
                    b"outer_surface,trigger\n",
                )
                for index, message in enumerate(station_messages):
                    if mixed and index == 2:
                        await send_station(reader_b, writer_b, message)
                    else:
                        await send_station(reader_a, writer_a, message)
                summary_a = await asyncio.wait_for(reader_a.readline(), 2.0)
                summary_b: bytes | None = None
                if mixed:
                    summary_b = await asyncio.wait_for(reader_b.readline(), 2.0)
                else:
                    try:
                        summary_b = await asyncio.wait_for(reader_b.readline(), 0.15)
                    except TimeoutError:
                        summary_b = None
                return summary_a, summary_b
            finally:
                writer_a.close()
                writer_b.close()
                await asyncio.gather(writer_a.wait_closed(), writer_b.wait_closed())

        summary_a, summary_b = client.portal.call(scenario)
        assert "产品总计:".encode() in summary_a
        current_engine = app_module.engine
        assert current_engine is not None
        mixed_events = [event for event in current_engine.events if event.get("outcome") == "mixed-origin"]
        return summary_a, summary_b, mixed_events


def test_tcp_aggregate_same_origin_is_unicast(monkeypatch) -> None:
    monkeypatch.setenv("UIAGENT_START_TCP", "1")
    monkeypatch.setenv("UIAGENT_TCP_BIND_HOST", "127.0.0.1")
    summary_a, summary_b, mixed_events = _exercise_real_tcp_aggregate_origins(False)
    assert "产品总计:".encode() in summary_a
    assert summary_b is None
    assert mixed_events == []


def test_tcp_aggregate_mixed_origin_broadcasts_and_logs(monkeypatch) -> None:
    monkeypatch.setenv("UIAGENT_START_TCP", "1")
    monkeypatch.setenv("UIAGENT_TCP_BIND_HOST", "127.0.0.1")
    summary_a, summary_b, mixed_events = _exercise_real_tcp_aggregate_origins(True)
    assert "产品总计:".encode() in summary_a
    assert summary_b is not None and "产品总计:".encode() in summary_b
    assert len(mixed_events) == 1
    assert mixed_events[0]["type"] == "communication.event"
    assert mixed_events[0]["sourceClientIds"][0] != mixed_events[0]["sourceClientIds"][2]


def test_tcp_trigger_resolves_target_by_flow_uuid(monkeypatch) -> None:
    with TestClient(app) as client:
        imported = client.post("/api/v1/schemes/import", files={"file": ("sample.improject", SAMPLE.read_bytes(), "application/octet-stream")})
        assert imported.status_code == 201
        from uiagent import app as app_module

        current_scheme = app_module.scheme
        assert current_scheme is not None
        flow_id = str(current_scheme.flows[0]["id"])
        event_id = str(current_scheme.project["communicationReceiveEvents"][0]["id"])
        called: list[str] = []

        captured: list[dict[str, object]] = []

        async def record(flow: str, **kwargs: object) -> dict[str, str]:
            called.append(flow)
            captured.append(kwargs)
            return {"state": "Ok"}

        assert app_module.engine is not None
        monkeypatch.setattr(app_module.engine, "trigger", record)
        client.portal.call(
            app_module._tcp_trigger,
            {"eventId": event_id, "targetId": flow_id, "_clientId": "test-client"},
            "trigger\n",
        )
        assert called == [flow_id]
        assert captured[0]["payload"]["path_mapper"] is app_module.path_mapper


def test_path_mapper_rejects_roots_outside_server_allowlist(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("UIAGENT_ALLOWED_IMAGE_ROOTS", str(tmp_path))
    with TestClient(app) as client:
        imported = client.post("/api/v1/schemes/import", files={"file": ("sample.improject", SAMPLE.read_bytes(), "application/octet-stream")})
        assert imported.status_code == 201
        scheme_id = imported.json()["schemeId"]
        for root in ("/", "/etc"):
            response = client.put(f"/api/v1/schemes/{scheme_id}/path-mapper", json={"roots": [root]})
            assert response.status_code == 422
            assert response.json()["error"]["code"] == "INVALID_PATH_MAPPER"


def test_queue_status_exposes_read_only_failed_batch_ids() -> None:
    with TestClient(app) as client:
        imported = client.post("/api/v1/schemes/import", files={"file": ("sample.improject", SAMPLE.read_bytes(), "application/octet-stream")})
        assert imported.status_code == 201
        from uiagent import app as app_module

        assert app_module.engine is not None and app_module.engine.coordinator is not None
        app_module.engine.coordinator.failed_batches.add("failed-test-batch")
        status = client.get("/api/v1/queues").json()
        assert status["failedBatches"] == [{"batchId": "failed-test-batch"}]


def test_unknown_root_flow_and_connection_fields_round_trip_losslessly() -> None:
    payload = json.loads(SAMPLE.read_text())
    payload["futureRootField"] = {"preserve": [1, "x"]}
    flow = payload["project"]["flows"][0]
    flow["futureFlowField"] = "keep-me"
    flow["executionConnections"][0]["futureConnectionField"] = {"enabled": True}
    with TestClient(app) as client:
        imported = client.post("/api/v1/schemes/import", files={"file": ("future.improject", json.dumps(payload).encode(), "application/octet-stream")})
        assert imported.status_code == 201
        exported = client.get(f"/api/v1/schemes/{imported.json()['schemeId']}/export")
        assert exported.status_code == 200
        assert json.loads(exported.content) == payload


def test_legal_sixteen_mpx_rgb_png_upload_returns_created(monkeypatch: pytest.MonkeyPatch) -> None:
    from uiagent import app as app_module
    from uiagent.engine.frames import FrameStore

    success, encoded = cv2.imencode(".png", np.zeros((4000, 4000, 3), dtype=np.uint8), [cv2.IMWRITE_PNG_COMPRESSION, 1])
    assert success
    monkeypatch.setattr(app_module, "frame_store", FrameStore())
    with TestClient(app) as client:
        response = client.post("/api/v1/assets/upload", files={"file": ("sixteen-mpx.png", encoded.tobytes(), "image/png")})
        assert response.status_code == 201
        assert response.json()["width"] == 4000
        assert response.json()["height"] == 4000
        assert response.json()["channels"] == 3


def test_opencv_image_pixel_limit_is_explicit() -> None:
    assert os.environ.get("OPENCV_IO_MAX_IMAGE_PIXELS") == "16777216"


def test_unknown_operator_imports_with_diagnostic_and_blocks_runtime() -> None:
    project = json.loads(SAMPLE.read_text())
    project["project"]["flows"][0]["nodes"][0]["operator"]["id"] = "vendor.unknown-op"
    payload = json.dumps(project, ensure_ascii=False).encode()
    with TestClient(app) as client:
        imported = client.post("/api/v1/schemes/import", files={"file": ("unknown.improject", payload, "application/octet-stream")})
        assert imported.status_code == 201
        assert any(item["code"] == "UNKNOWN_OPERATOR" for item in imported.json()["diagnostics"])
        flow_id = project["project"]["flows"][0]["id"]
        blocked = client.post(f"/api/v1/schemes/{imported.json()['schemeId']}/flows/{flow_id}/trigger")
        assert blocked.status_code == 422
        assert blocked.json()["error"]["code"] == "UNKNOWN_OPERATOR"


def test_websocket_origin_requires_an_exact_loopback_host() -> None:
    from uiagent.app import _origin_allowed

    assert _origin_allowed("http://localhost:8188")
    assert _origin_allowed("https://127.0.0.1:8443")
    assert not _origin_allowed("http://localhost.evil.example.com")
    assert not _origin_allowed("http://127.0.0.1.evil.example.com")
    assert not _origin_allowed("http://evil.example.com@localhost")
    assert not _origin_allowed("http://[")


def test_websocket_closes_with_not_found_for_unknown_scheme() -> None:
    with TestClient(app) as client:
        with (
            client.websocket_connect("/ws/v1/schemes/00000000-0000-4000-8000-000000000000", headers={"origin": "http://localhost"}) as socket,
            pytest.raises(WebSocketDisconnect) as disconnected,
        ):
            socket.receive_text()
        assert disconnected.value.code == 4404


def test_runtime_drains_more_than_32_ready_aggregate_batches() -> None:
    with TestClient(app) as client:
        imported = client.post("/api/v1/schemes/import", files={"file": ("sample.improject", SAMPLE.read_bytes(), "application/octet-stream")})
        assert imported.status_code == 201
        from uiagent import app as app_module

        async def seed_and_drain() -> tuple[int, dict[str, object], list[int]]:
            current_engine = app_module.engine
            assert current_engine is not None and current_engine.coordinator is not None
            rows = {
                "dq-weld": "焊接面结果:true,缺陷区域个数:0\r\n",
                "dq-crown": "皇冠面结果:true,缺陷区域个数:0\r\n",
                "dq-outer": "外圆面结果:true,缺陷区域个数:0\r\n",
            }
            for index in range(35):
                for queue_uuid in current_engine.coordinator.required:
                    source_id = current_engine.queue_source_ids[queue_uuid]
                    await current_engine.queues[queue_uuid].put(rows[source_id], f"multi-{index}")
            await app_module._maybe_aggregate()
            return current_engine.coordinator.consumed_batches, await app_module.variables.snapshot(), [queue.depth() for queue in current_engine.queues.values()]

        consumed, variables, depths = client.portal.call(seed_and_drain)
        assert consumed == 35
        assert variables == {"ProductTotal": 35, "ProductOK": 35}
        assert depths == [0, 0, 0]


def test_one_hundred_out_of_order_three_queue_groups_count_once() -> None:
    with TestClient(app) as client:
        imported = client.post("/api/v1/schemes/import", files={"file": ("sample.improject", SAMPLE.read_bytes(), "application/octet-stream")})
        assert imported.status_code == 201
        from uiagent import app as app_module

        async def seed_out_of_order() -> tuple[int, dict[str, object], list[int]]:
            current_engine = app_module.engine
            assert current_engine is not None and current_engine.coordinator is not None
            sources = {current_engine.queue_source_ids[queue_id]: queue_id for queue_id in current_engine.coordinator.required}
            rows = {
                "dq-weld": "焊接面结果:true,缺陷区域个数:0\r\n",
                "dq-crown": "皇冠面结果:true,缺陷区域个数:0\r\n",
                "dq-outer": "外圆面结果:true,缺陷区域个数:0\r\n",
            }
            for index in range(100):
                order = ("dq-weld", "dq-crown", "dq-outer") if index % 2 == 0 else ("dq-outer", "dq-weld", "dq-crown")
                for source_id in order:
                    await current_engine.queues[sources[source_id]].put(f"{rows[source_id]}-{index}", f"out-of-order-{index}")
            await app_module._maybe_aggregate()
            return current_engine.coordinator.consumed_batches, await app_module.variables.snapshot(), [queue.depth() for queue in current_engine.queues.values()]

        consumed, variables, depths = client.portal.call(seed_out_of_order)
        assert consumed == 100
        assert variables == {"ProductTotal": 100, "ProductOK": 100}
        assert depths == [0, 0, 0]

