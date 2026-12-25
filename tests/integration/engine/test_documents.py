from __future__ import annotations

import hashlib
import json
from pathlib import Path
from uuid import uuid4

import numpy as np
import pytest
from fastapi.testclient import TestClient
from uiagent.app import app
from uiagent.engine.frames import FrameStore

ROOT = Path(__file__).parents[3]
SAMPLE = ROOT / "examples/02_定子_全局触发_TCP_算法示例版.improject"

pytestmark = pytest.mark.usefixtures("legacy_authenticated_client")


@pytest.fixture(autouse=True)
def isolate_store(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    monkeypatch.setenv("UIAGENT_DATA_DIR", str(tmp_path))


def test_default_document_crud_versions_pagination_rollback_and_template_roundtrip() -> None:
    with TestClient(app) as client:
        imported = client.post("/api/v1/schemes/import", files={"file": ("sample.improject", SAMPLE.read_bytes(), "application/octet-stream")})
        scheme_id = imported.json()["schemeId"]
        created = client.post(f"/api/v1/schemes/{scheme_id}/documents/default", headers={"X-Operator": "alice"})
        assert created.status_code == 201, created.text
        document_id = created.json()["documentId"]
        initial = client.get(f"/api/v1/documents/{document_id}").json()
        assert initial["a2uiDocument"]["version"] == "1.0"
        assert len(initial["a2uiDocument"]["createSurface"]["components"]) > 20
        assert "placements" not in initial["a2uiDocument"]["createSurface"]["components"][0]

        changed = json.loads(json.dumps(initial))
        changed["name"] = "Adjusted"
        changed.pop("documentId")
        changed.pop("documentRevision")
        changed.pop("revision")
        saved = client.put(f"/api/v1/documents/{document_id}", json=changed, headers={"If-Match": '"1"', "X-Operator": "bob"})
        assert saved.status_code == 200, saved.text
        assert saved.json()["revision"] == 2

        conflict = client.put(f"/api/v1/documents/{document_id}", json=changed, headers={"If-Match": '"1"'})
        assert conflict.status_code == 409
        assert "conflict" in conflict.json()["error"]["message"].lower()

        rolled = client.post(f"/api/v1/documents/{document_id}/rollback", json={"targetRevision": 1, "expectedRevision": 2})
        assert rolled.status_code == 200 and rolled.json()["revision"] == 3

        # Versions pagination & operator/summary metadata
        page1 = client.get(f"/api/v1/documents/{document_id}/versions?limit=2").json()
        assert len(page1["items"]) == 2
        assert page1["items"][0]["revision"] == 3
        assert "rollback" in page1["items"][0]["summary"]
        assert page1["items"][1]["operator"] == "bob"
        assert page1["nextCursor"] == "2"
        page2 = client.get(f"/api/v1/documents/{document_id}/versions?limit=2&cursor={page1['nextCursor']}").json()
        assert len(page2["items"]) == 1 and page2["items"][0]["revision"] == 1 and page2["nextCursor"] is None

        # Document list pagination
        docs_page = client.get(f"/api/v1/documents?schemeId={scheme_id}&limit=1").json()
        assert len(docs_page["items"]) == 1 and docs_page["items"][0]["documentId"] == document_id

        # Export UUID validation prevents header injection
        bad_export = client.get("/api/v1/templates/not-a-uuid/export")
        assert bad_export.status_code == 422 and bad_export.json()["error"]["code"] == "INVALID_TEMPLATE_ID"

        exported = client.get(f"/api/v1/templates/{document_id}/export")
        assert exported.status_code == 200 and exported.headers["x-template-sha256"]
        template = exported.content
        assert exported.headers["x-template-sha256"] == hashlib.sha256(template).hexdigest()

        restored = client.post("/api/v1/templates/import", files={"file": (f"{document_id}.imui.json", template, "application/json")})
        assert restored.status_code == 201, restored.text
        assert json.dumps(restored.json()["document"]["a2uiDocument"], sort_keys=True) == json.dumps(initial["a2uiDocument"], sort_keys=True)
        assert restored.json()["document"]["bindingSpec"] == initial["bindingSpec"]


def test_pre_dual_role_designer_fixture_migrates_on_import_put_export_and_rollback() -> None:
    fixture_path = Path(__file__).parents[2] / "fixtures/pre_dual_role_designer_template.imui.json"
    legacy_template = json.loads(fixture_path.read_text(encoding="utf-8"))
    legacy_document = legacy_template["document"]
    assert any(action.get("scope", {}).get("role") == "designer" for action in legacy_document["bindingSpec"]["actions"])
    assert any(binding.get("role") == "designer" for binding in legacy_document["bindingSpec"]["paramBindings"])

    with TestClient(app) as client:
        imported_scheme = client.post(
            "/api/v1/schemes/import",
            files={"file": ("sample.improject", SAMPLE.read_bytes(), "application/octet-stream")},
        )
        assert imported_scheme.status_code == 201, imported_scheme.text
        restored = client.post(
            "/api/v1/templates/import",
            files={("file"): ("pre_dual_role.imui.json", fixture_path.read_bytes(), "application/json")},
        )
        assert restored.status_code == 201, restored.text
        document_id = restored.json()["documentId"]
        migrated = restored.json()["document"]["bindingSpec"]
        assert all(action.get("scope", {}).get("role") == "operator" for action in migrated["actions"] if "role" in action.get("scope", {}))
        assert all(binding["role"] == "operator" for binding in migrated["paramBindings"])

        legacy_put = {key: value for key, value in legacy_document.items() if key not in {"documentId", "documentRevision", "revision"}}
        legacy_put["expectedSchemeRevision"] = imported_scheme.json()["manifest"]["schemeRevision"]
        saved = client.put(
            f"/api/v1/documents/{document_id}",
            headers={"If-Match": "1", "X-Operator": "upgrade-test"},
            json=legacy_put,
        )
        assert saved.status_code == 200, saved.text
        saved_doc = client.get(f"/api/v1/documents/{document_id}").json()
        assert all(binding["role"] == "operator" for binding in saved_doc["bindingSpec"]["paramBindings"])

        # Recreate the state of an upgraded database whose current and historic
        # version payloads still contain the retired role literal.
        old_payload = json.dumps(legacy_document, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        from uiagent.documents.routes import store as document_store

        with document_store().connection(immediate=True) as connection:
            for revision in (1, 2):
                connection.execute(
                    "UPDATE versions SET payload = ?, bytes = ? WHERE document_id = ? AND revision = ?",
                    (old_payload, len(old_payload.encode("utf-8")), document_id, revision),
                )

        exported = client.get(f"/api/v1/templates/{document_id}/export")
        assert exported.status_code == 200, exported.text
        exported_doc = json.loads(exported.content)["document"]
        assert all(action.get("scope", {}).get("role") == "operator" for action in exported_doc["bindingSpec"]["actions"] if "role" in action.get("scope", {}))
        assert all(binding["role"] == "operator" for binding in exported_doc["bindingSpec"]["paramBindings"])

        rolled = client.post(
            f"/api/v1/documents/{document_id}/rollback",
            headers={"X-Operator": "upgrade-test"},
            json={"targetRevision": 1, "expectedRevision": 2},
        )
        assert rolled.status_code == 200, rolled.text
        assert rolled.json()["revision"] == 3
        rolled_doc = client.get(f"/api/v1/documents/{document_id}").json()
        assert all(action.get("scope", {}).get("role") == "operator" for action in rolled_doc["bindingSpec"]["actions"] if "role" in action.get("scope", {}))
        assert all(binding["role"] == "operator" for binding in rolled_doc["bindingSpec"]["paramBindings"])


def test_trigger_execute_engine_stop_ws_contract_and_zero_410_evictions() -> None:
    with TestClient(app) as client:
        imported = client.post("/api/v1/schemes/import", files={"file": ("sample.improject", SAMPLE.read_bytes(), "application/octet-stream")})
        assert imported.status_code == 201
        body = imported.json()
        scheme_id = body["schemeId"]
        triggers = body["manifest"]["triggers"]
        global_trigger = next(t for t in triggers if len(t["targetFlowIds"]) == 3)

        # Unknown trigger returns 404
        assert client.post(f"/api/v1/schemes/{scheme_id}/triggers/{uuid4()}/execute").status_code == 404

        with client.websocket_connect(f"/ws/v1/schemes/{scheme_id}", headers={"origin": "http://localhost:5188"}) as ws:
            welcome = ws.receive_json()
            assert welcome["type"] == "welcome"
            ws.send_json({"type": "subscribe", "topics": ["engine", "frames", "queues", "statistics", "communication"]})

            # Run 3 global cycles (9 station runs -> 9 display frames <= 12 capacity)
            for _ in range(3):
                executed = client.post(f"/api/v1/schemes/{scheme_id}/triggers/{global_trigger['uuid']}/execute")
                assert executed.status_code == 202, executed.text
                assert executed.json()["triggerId"] == global_trigger["uuid"]

            # Drain events emitted during the 3 cycles
            collected: list[dict[str, object]] = []
            while True:
                # Receive until we see the latest statistics.updated with total == 3
                ev = ws.receive_json()
                collected.append(ev)
                if ev.get("type") == "statistics.updated" and ev.get("total") == 3:
                    break

        assert not any(ev.get("type") == "stats.updated" for ev in collected)
        frame_events = [ev for ev in collected if ev.get("type") == "frame.updated"]
        assert len(frame_events) == 9  # Exactly 1 frame.updated per station run (3 cycles x 3 stations)
        seqs = [int(str(ev["frameSeq"])) for ev in frame_events]
        assert seqs == sorted(seqs) and len(set(seqs)) == 9
        for ev in frame_events:
            dm = ev["dataModel"]
            assert isinstance(dm, dict)
            assert dm["imageUrl"] == f"/api/v1/frames/{ev['frameId']}"
            assert dm["width"] > 0 and dm["height"] > 0
            assert dm["unknown"] is False
            assert isinstance(dm["overlays"], list)
            resp = client.get(str(dm["imageUrl"]))
            assert resp.status_code == 200

        queue_events = [ev for ev in collected if ev.get("type") == "queue.updated"]
        assert queue_events and all("capacity" in ev and "oldestWaitMs" in ev for ev in queue_events)

        stats_events = [ev for ev in collected if ev.get("type") == "statistics.updated"]
        assert stats_events[-1]["total"] == 3
        assert stats_events[-1]["ok"] == 3
        assert stats_events[-1]["rate"] == 100.0
        assert isinstance(stats_events[-1]["series"], list) and len(stats_events[-1]["series"]) == 1
        assert isinstance(stats_events[-1]["rows"], list) and len(stats_events[-1]["rows"]) > 0

        # Engine stop route returns 200
        stopped = client.post(f"/api/v1/schemes/{scheme_id}/engine/stop")
        assert stopped.status_code == 200 and stopped.json()["state"] == "Idle"

        # Reconnect WS and verify replayed frame.updated events have zero 410s
        with client.websocket_connect(f"/ws/v1/schemes/{scheme_id}", headers={"origin": "http://localhost:5188"}) as ws2:
            assert ws2.receive_json()["type"] == "welcome"
            ws2.send_json({"type": "subscribe", "topics": ["frames", "statistics"]})
            replayed_frames: list[dict[str, object]] = []
            for _ in range(100):
                ev = ws2.receive_json()
                if ev.get("type") == "frame.updated":
                    replayed_frames.append(ev)
                if ev.get("type") == "statistics.updated" and ev.get("total") == 3:
                    break
            assert len(replayed_frames) == 3  # Only latest valid frame per station
            for ev in replayed_frames:
                assert client.get(f"/api/v1/frames/{ev['frameId']}").status_code == 200


def test_frame_store_layered_pin_display_and_step_release() -> None:
    store = FrameStore(image_rows=10)
    assert store.capacity == 12
    pinned = store.pin_source(np.zeros((16, 16), np.uint8), flow_id="station-1", source="synthetic")
    display_ids = [store.add(np.ones((16, 16), np.uint8), flow_id="station-1").frame_id for _ in range(15)]
    # Pinned source is NEVER evicted by display pool LRU
    assert store.get(pinned.frame_id, "station-1") is pinned
    assert store.display_count == 12
    assert not store.has(display_ids[0])
    assert store.has(display_ids[-1])
    with pytest.raises(KeyError, match="FRAME_EVICTED"):
        store.get(display_ids[0])
    # SingleStep frames are isolated and cleanly released
    step = store.add_step(np.full((16, 16), 128, np.uint8), flow_id="station-1")
    store.retain(step.frame_id)
    assert store.step_count == 1 and store.has(step.frame_id)
    store.release(step.frame_id)
    assert store.step_count == 0 and not store.has(step.frame_id)
