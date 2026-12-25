"""M4 full end-to-end business workflow test (import -> default UI -> edit/save/rollback -> export/import -> preview -> trigger -> aggregate -> clear)."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from uiagent import app as app_module

SAMPLE_PATH = Path(__file__).resolve().parents[2] / "examples" / "02_定子_全局触发_TCP_算法示例版.improject"


def test_m4_full_e2e_business_workflow(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    admin_sess = app_module.sessions.create("operator")
    headers = {"X-CSRF-Token": admin_sess.csrf_token}

    with TestClient(app_module.app) as client:
        client.cookies.set("uiagent_session", admin_sess.cookie_token)

        # 1. Health check (liveness)
        health_res = client.get("/api/v1/health")
        assert health_res.status_code == 200
        health_body = health_res.json()
        assert health_body["status"] == "ok"
        assert "UIAGENT_LLM_API_KEY" not in health_res.text

        # 2. Import .improject
        import_res = client.post(
            "/api/v1/schemes/import",
            files={"file": (SAMPLE_PATH.name, SAMPLE_PATH.read_bytes(), "application/json")},
            headers=headers,
        )
        assert import_res.status_code in {200, 201}, import_res.text
        imported = import_res.json()
        scheme_id = imported["schemeId"]
        assert imported["counts"]["flows"] == 4
        assert imported["counts"]["nodes"] == 51

        # 3. Readiness check
        ready_res = client.get("/api/v1/ready")
        assert ready_res.status_code == 200, ready_res.text
        ready_body = ready_res.json()
        assert ready_body["status"] == "ready"
        assert ready_body["operators"] == 14
        assert ready_body["checks"]["sqliteReadWrite"] is True
        assert ready_body["checks"]["dataDirWritable"] is True
        assert ready_body["checks"]["operatorRegistry"] is True
        assert "UIAGENT_LLM_API_KEY" not in ready_res.text

        # 4. Rule-based default page generation
        default_res = client.post(
            f"/api/v1/schemes/{scheme_id}/documents/default",
            headers=headers,
        )
        assert default_res.status_code in {200, 201}, default_res.text
        saved_default = default_res.json()
        doc_id = saved_default["documentId"]
        rev1 = saved_default["revision"]
        doc1 = saved_default["document"]
        assert doc1["schemeId"] == scheme_id

        # 5. Offline UIAgent chat fallback (no LLM key configured)
        chat_res = client.post(
            "/api/v1/agent/chat",
            json={"schemeId": scheme_id, "message": "生成三工位默认产线监控界面", "documentRevision": 0, "mode": "generate"},
            headers=headers,
        )
        assert chat_res.status_code == 200, chat_res.text
        assert chat_res.json()["generator"] == "rules"

        # 6. Edit document (simulate canvas drag/resize/property edit) -> save rev2 -> rollback to rev1
        initial_doc = client.get(f"/api/v1/documents/{doc_id}").json()
        rev1 = initial_doc["revision"]
        edited_doc = copy.deepcopy(initial_doc)
        edited_doc["name"] = "M4 E2E Edited Page"
        for k in ("documentId", "documentRevision", "revision"):
            edited_doc.pop(k, None)
        save2 = client.put(
            f"/api/v1/documents/{doc_id}",
            json=edited_doc,
            headers={**headers, "If-Match": f'"{rev1}"'},
        )
        assert save2.status_code == 200, save2.text
        rev2 = save2.json()["revision"]
        assert rev2 == rev1 + 1

        # Export & re-import .imui.json template round-trip
        export_res = client.get(f"/api/v1/templates/{doc_id}/export")
        assert export_res.status_code == 200, export_res.text
        export_res.json()
        assert "M4 E2E Edited Page" in export_res.text

        reimport_res = client.post(
            "/api/v1/templates/import",
            files={"file": ("exported.imui.json", export_res.content, "application/json")},
            headers=headers,
        )
        assert reimport_res.status_code in {200, 201}, reimport_res.text

        # Rollback to rev1
        current_rev = client.get(f"/api/v1/documents/{doc_id}").json()["revision"]
        rb_res = client.post(
            f"/api/v1/documents/{doc_id}/rollback",
            json={"targetRevision": rev1, "expectedRevision": current_rev},
            headers=headers,
        )
        assert rb_res.status_code == 200, rb_res.text
        rolled_doc = client.get(f"/api/v1/documents/{doc_id}").json()
        assert rolled_doc["name"] == initial_doc["name"]

        # 7. Clear statistics first to start clean
        epoch0 = client.get(f"/api/v1/schemes/{scheme_id}/manifest").json()["statsEpoch"]
        clear0 = client.post(
            f"/api/v1/schemes/{scheme_id}/stats/clear",
            json={"expectedStatsEpoch": epoch0},
            headers={**headers, "Idempotency-Key": "m4-e2e-clear-0"},
        )
        assert clear0.status_code == 200, clear0.text

        # 8. Parameter preview (isolated, must NOT increment production statistics)
        manifest = client.get(f"/api/v1/schemes/{scheme_id}/manifest").json()
        station_flows = [f for f in manifest["flows"] if f["role"] == "station"]
        assert len(station_flows) == 3

        preview_res = client.post(
            f"/api/v1/schemes/{scheme_id}/flows/{station_flows[0]['uuid']}/preview",
            json={"sessionId": admin_sess.session_id},
            headers=headers,
        )
        assert preview_res.status_code in {200, 202}, preview_res.text
        stats_after_preview = client.get("/api/v1/variables").json()
        assert stats_after_preview["variables"].get("ProductTotal", 0) == 0

        # 9. Trigger all 3 stations -> aggregate queue completes -> statistics incremented
        for idx, flow in enumerate(station_flows):
            trig = client.post(
                f"/api/v1/schemes/{scheme_id}/flows/{flow['uuid']}/trigger",
                json={"scope": "station", "variant": "ok"},
                headers={**headers, "Idempotency-Key": f"m4-e2e-trig-{idx}"},
            )
            assert trig.status_code in {200, 202}, trig.text

        stats_after = client.get("/api/v1/variables").json()
        assert stats_after["variables"].get("ProductTotal", 0) >= 1

        # 10. Clear statistics
        epoch1 = client.get(f"/api/v1/schemes/{scheme_id}/manifest").json()["statsEpoch"]
        clear1 = client.post(
            f"/api/v1/schemes/{scheme_id}/stats/clear",
            json={"expectedStatsEpoch": epoch1},
            headers={**headers, "Idempotency-Key": "m4-e2e-clear-1"},
        )
        assert clear1.status_code == 200, clear1.text
        stats_cleared = client.get("/api/v1/variables").json()
        assert stats_cleared["variables"].get("ProductTotal", 0) == 0
