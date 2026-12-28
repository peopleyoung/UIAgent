"""持久化测试：SQLite 存储层与“重启后恢复方案、覆盖、看板、全局变量与运行记录”。"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from conftest import EXAMPLE_NAME, build_settings, import_example, manifest_of
from uiagent.app import create_app
from uiagent.storage.db import Storage

API = "/api/v1"
QUIET = {"queue_trigger_debounce_ms": 600_000}


def node_of(flow: dict[str, Any], op_id: str) -> dict[str, Any]:
    return next(node for node in flow["nodes"] if node["opId"] == op_id)


def raw_scheme() -> dict[str, Any]:
    return {"schemaVersion": 6, "project": {"id": "p1", "flows": []}}


# --------------------------------------------------------------------------- 存储层


def test_scheme_roundtrip_and_active_flag(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "db" / "uiagent.db")
    storage.save_scheme(
        scheme_id="s1",
        name="方案一",
        source_name="a.improject",
        imported_at=1.0,
        size_bytes=10,
        raw=raw_scheme(),
        diagnostics=[],
    )
    storage.save_scheme(
        scheme_id="s2",
        name="方案二",
        source_name="b.improject",
        imported_at=2.0,
        size_bytes=20,
        raw=raw_scheme(),
        diagnostics=[{"code": "X", "severity": "warning"}],
    )
    assert [item["id"] for item in storage.list_schemes()] == ["s2", "s1"]
    assert storage.load_active_scheme()["id"] == "s2"
    assert storage.load_scheme("s1")["raw"]["schemaVersion"] == 6
    assert storage.load_scheme("ghost") is None

    storage.set_active_scheme("s1")
    assert storage.load_active_scheme()["id"] == "s1"
    assert [item["active"] for item in storage.list_schemes()] == [False, True]
    storage.close()


def test_param_and_source_overrides(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "uiagent.db")
    storage.set_param_overrides("s1", "n1", {"invert": True, "threshold": 128})
    storage.set_param_overrides("s1", "n2", {"min_area": 10})
    assert storage.get_param_overrides("s1") == {"n1": {"invert": True, "threshold": 128}, "n2": {"min_area": 10}}

    assert storage.delete_param_overrides("s1", "n1", ["threshold"]) == 1
    assert storage.get_param_overrides("s1")["n1"] == {"invert": True}
    assert storage.delete_param_overrides("s1", "n1") == 1
    assert "n1" not in storage.get_param_overrides("s1")

    storage.set_source_override("s1", "n1", "/data/images/a")
    storage.set_source_override("s1", "n1", "/data/images/b")
    assert storage.get_source_overrides("s1") == {"n1": "/data/images/b"}
    storage.delete_source_override("s1", "n1")
    assert storage.get_source_overrides("s1") == {}

    storage.set_param_overrides("s1", "n3", {"x": 1})
    storage.set_source_override("s1", "n3", "/data/images/c")
    storage.clear_param_overrides("s1")
    storage.clear_source_overrides("s1")
    assert storage.get_param_overrides("s1") == {}
    assert storage.get_source_overrides("s1") == {}
    storage.close()


def test_board_draft_publish_and_version_keep(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "uiagent.db")
    assert storage.get_board("s1") == {
        "draft": None,
        "published": None,
        "updatedAt": None,
        "draftRevision": 0,
    }

    assert storage.save_board_draft("s1", {"components": [{"id": "root"}]}) == 1
    assert storage.get_board("s1")["draft"] == {"components": [{"id": "root"}]}
    assert storage.get_board("s1")["draftRevision"] == 1
    assert storage.save_board_draft("s1", {"components": [{"id": "root"}]}) == 2
    assert storage.published_version("s1") == 0

    versions = [
        storage.publish_board("s1", {"components": [{"id": f"root-{index}"}]}, note=f"v{index}", keep=2)
        for index in range(3)
    ]
    assert versions == [1, 2, 3]
    listed = storage.list_board_versions("s1")
    assert [item["version"] for item in listed] == [3, 2]
    assert listed[0]["note"] == "v2"
    assert storage.get_board_version("s1", 1) is None
    assert storage.get_board_version("s1", 2)["payload"]["components"][0]["id"] == "root-1"
    assert storage.get_board("s1")["published"]["components"][0]["id"] == "root-2"
    assert storage.get_board("s1")["draft"] == {"components": [{"id": "root"}]}
    storage.close()


def test_globals_runs_and_node_results(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "uiagent.db")
    storage.set_global("s1", "ProductTotal", 3)
    storage.set_global("s1", "ProductOK", 2)
    assert storage.get_globals("s1") == {"ProductTotal": 3, "ProductOK": 2}

    for index in range(3):
        storage.save_run(
            run_id=f"run-{index}",
            scheme_id="s1",
            flow_id="f1",
            status="ok",
            trigger={"kind": "manual"},
            started_at=float(index),
            finished_at=float(index) + 0.5,
            summary={"total": 10, "ok": 10},
        )
    runs = storage.recent_runs("s1", limit=2)
    assert [item["runId"] for item in runs] == ["run-2", "run-1"]
    assert runs[0]["trigger"] == {"kind": "manual"}
    assert runs[0]["summary"]["ok"] == 10

    storage.save_node_result("s1", "n1", "run-1", {"status": "ok", "nodeId": "n1"})
    storage.save_node_result("s1", "n1", "run-2", {"status": "ng", "nodeId": "n1"})
    assert storage.latest_node_results("s1") == {"n1": {"status": "ng", "nodeId": "n1"}}

    storage.clear_node_results("s1")
    storage.clear_globals("s1")
    assert storage.latest_node_results("s1") == {}
    assert storage.get_globals("s1") == {}
    storage.close()


def test_storage_survives_reopen(tmp_path: Path) -> None:
    path = tmp_path / "uiagent.db"
    first = Storage(path)
    first.save_scheme(
        scheme_id="s1",
        name="方案",
        source_name="a.improject",
        imported_at=time.time(),
        size_bytes=1,
        raw=raw_scheme(),
        diagnostics=[],
    )
    first.set_param_overrides("s1", "n1", {"invert": True})
    first.close()

    second = Storage(path)
    assert second.load_active_scheme()["name"] == "方案"
    assert second.get_param_overrides("s1") == {"n1": {"invert": True}}
    second.close()


# --------------------------------------------------------------------------- 重启恢复


def test_restart_restores_scheme_overrides_and_results(tmp_path: Path, sample_dirs: dict[str, Path]) -> None:
    settings = build_settings(
        tmp_path,
        roots=(str(sample_dirs["ok"]), str(tmp_path / "data" / "assets")),
        **QUIET,
    )

    with TestClient(create_app(settings)) as client:
        imported = import_example(client)
        manifest = manifest_of(client)
        flow = manifest["flows"][0]
        binarization = node_of(flow, "indusmind.binarization")
        load = node_of(flow, "indusmind.image-load")
        source = str(sample_dirs["ok"] / "crown_surface_soft_data_input")

        client.put(f"{API}/nodes/{binarization['id']}/params", json={"values": {"invert": True}})
        client.put(f"{API}/nodes/{load['id']}/source", json={"path": source})
        record = client.post(f"{API}/runs", json={"flowId": flow["id"]}).json()
        client.get(f"{API}/board")
        client.post(f"{API}/board/publish", json={"note": "重启前发布"})
        client.app.state.runtime.set_global("ProductTotal", 7)

    with TestClient(create_app(settings)) as client:
        health = client.get(f"{API}/health").json()
        assert health["schemeLoaded"] is True
        assert health["schemeId"] == imported["schemeId"]
        assert health["schemeName"] == EXAMPLE_NAME

        params = client.get(f"{API}/nodes/{binarization['id']}/params").json()
        assert params["overrides"] == {"invert": True}
        assert client.get(f"{API}/nodes/{load['id']}/params").json()["recipeParams"]["source_path"]["value"]

        manifest = manifest_of(client)
        entry = next(
            item
            for item in node_of(manifest["flows"][0], "indusmind.binarization")["params"]
            if item["key"] == "invert"
        )
        assert entry["overridden"] is True
        assert node_of(manifest["flows"][0], "indusmind.image-load")["sourceOverride"] == str(Path(source).resolve())

        result = client.get(f"{API}/nodes/{load['id']}/result").json()
        assert result["status"] == "ok"
        assert result["intermediates"]["source_info"]["origin"] == "override"

        runs = client.get(f"{API}/runs/recent").json()["runs"]
        assert [item["runId"] for item in runs] == [record["runId"]]
        assert runs[0]["summary"]["total"] == 10

        board = client.get(f"{API}/board").json()
        assert board["published"] is not None
        assert [item["note"] for item in board["versions"]] == ["重启前发布"]

        assert client.get(f"{API}/state").json()["live"]["globals"]["ProductTotal"] == 7


def test_restore_clears_online_state(tmp_path: Path, sample_dirs: dict[str, Path]) -> None:
    settings = build_settings(
        tmp_path,
        roots=(str(sample_dirs["ok"]), str(tmp_path / "data" / "assets")),
        **QUIET,
    )
    with TestClient(create_app(settings)) as client:
        import_example(client)
        flow = manifest_of(client)["flows"][0]
        node = node_of(flow, "indusmind.binarization")
        client.put(f"{API}/nodes/{node['id']}/params", json={"values": {"invert": True}})
        client.post(f"{API}/runs", json={"flowId": flow["id"]})
        client.app.state.runtime.set_global("ProductTotal", 5)

        restored = client.post(f"{API}/schemes/restore").json()
        assert restored["restored"] is True
        assert client.get(f"{API}/nodes/{node['id']}/params").json()["overrides"] == {}
        assert client.get(f"{API}/nodes/{node['id']}/result").status_code == 404
        assert client.get(f"{API}/state").json()["live"]["globals"]["ProductTotal"] == 0
        assert client.get(f"{API}/stats").json()["runsTotal"] == 0

    with TestClient(create_app(settings)) as client:
        assert client.get(f"{API}/health").json()["schemeLoaded"] is True
        assert client.get(f"{API}/nodes/{node['id']}/params").json()["overrides"] == {}
        assert client.get(f"{API}/nodes/{node['id']}/result").status_code == 404
        assert client.get(f"{API}/state").json()["live"]["globals"]["ProductTotal"] == 0
        assert client.get(f"{API}/stats").json()["runsTotal"] == 0
        assert len(client.get(f"{API}/runs/recent").json()["runs"]) == 1


def test_runs_retention_keeps_latest(tmp_path: Path) -> None:
    """L3：runs 表按保留条数裁剪，只留最近若干条。"""
    assert Storage.RUNS_KEEP_DEFAULT == 10_000
    storage = Storage(tmp_path / "uiagent.db", runs_keep=3)
    for index in range(6):
        storage.save_run(
            run_id=f"run-{index}",
            scheme_id="s1",
            flow_id="f1",
            status="ok",
            trigger={"kind": "manual"},
            started_at=float(index),
            finished_at=float(index) + 0.5,
            summary={"total": 1, "ok": 1},
        )
    assert storage.prune_runs() == 3
    assert [item["runId"] for item in storage.recent_runs("s1", limit=10)] == ["run-5", "run-4", "run-3"]
    storage.close()
