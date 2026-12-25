from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from uiagent import app as app_module
from uiagent.a2ui.generator import generate
from uiagent.documents.store import DocumentStore
from uiagent.schemes import import_scheme
from uiagent.schemes.store import SchemeRegistryStore

SAMPLE = Path(__file__).parents[2] / "examples/02_定子_全局触发_TCP_算法示例版.improject"

pytestmark = pytest.mark.usefixtures("legacy_authenticated_client")


def test_scheme_registration_restores_after_lifespan_restart(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("UIAGENT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("UIAGENT_START_TCP", "0")

    with TestClient(app_module.app) as client:
        imported = client.post(
            "/api/v1/schemes/import",
            files={"file": (SAMPLE.name, SAMPLE.read_bytes(), "application/octet-stream")},
        )
        assert imported.status_code == 201, imported.text
        scheme_id = imported.json()["schemeId"]
        created = client.post(f"/api/v1/schemes/{scheme_id}/documents/default")
        assert created.status_code == 201, created.text
        document_id = created.json()["documentId"]
        original_flow_ids = {flow["uuid"] for flow in imported.json()["manifest"]["flows"]}

    with TestClient(app_module.app) as client:
        listed = client.get("/api/v1/schemes")
        assert listed.status_code == 200
        assert listed.json()["schemes"][0]["schemeId"] == scheme_id
        manifest = client.get(f"/api/v1/schemes/{scheme_id}/manifest")
        assert manifest.status_code == 200
        assert {flow["uuid"] for flow in manifest.json()["flows"]} == original_flow_ids
        documents = client.get(f"/api/v1/documents?schemeId={scheme_id}")
        assert documents.status_code == 200
        assert any(row["documentId"] == document_id for row in documents.json()["items"])
        restored_document = client.get(f"/api/v1/documents/{document_id}")
        assert restored_document.status_code == 200
        assert restored_document.json()["schemeId"] == scheme_id
        triggered = client.post(
            f"/api/v1/schemes/{scheme_id}/flows/all/trigger",
            json={"scope": "all", "variant": "ok"},
        )
        assert triggered.status_code == 202, triggered.text
        assert triggered.json()["state"] == "Ok"
        registration = SchemeRegistryStore(tmp_path / "schemes.sqlite3").active()
        assert registration is not None
        assert registration["documentId"] == document_id
        assert registration["sourceFilename"] == SAMPLE.name


def test_legacy_documents_without_registry_are_recovered_from_matching_example(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("UIAGENT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    source_scheme = import_scheme(SAMPLE)
    legacy_document = generate(source_scheme.manifest())
    stored = DocumentStore(tmp_path / "documents.sqlite3").save(
        legacy_document, operator="upgrade", summary="legacy fixture"
    )

    with TestClient(app_module.app) as client:
        response = client.get("/api/v1/schemes")
        assert response.status_code == 200
        assert response.json()["schemes"][0]["schemeId"] == source_scheme.scheme_id
        manifest = client.get(f"/api/v1/schemes/{source_scheme.scheme_id}/manifest")
        assert manifest.status_code == 200
        assert len(manifest.json()["flows"]) == len(source_scheme.flows)
        assert client.get(f"/api/v1/documents/{stored['documentId']}").status_code == 200


def test_deleted_bound_document_drops_orphan_registration_without_startup_failure(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("UIAGENT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("UIAGENT_START_TCP", "0")

    with TestClient(app_module.app) as client:
        imported = client.post(
            "/api/v1/schemes/import",
            files={"file": (SAMPLE.name, SAMPLE.read_bytes(), "application/octet-stream")},
        )
        assert imported.status_code == 201, imported.text
        scheme_id = imported.json()["schemeId"]
        created = client.post(f"/api/v1/schemes/{scheme_id}/documents/default")
        assert created.status_code == 201, created.text
        document_id = created.json()["documentId"]

    with DocumentStore(tmp_path / "documents.sqlite3").connection(immediate=True) as connection:
        connection.execute("DELETE FROM versions WHERE document_id=?", (document_id,))
        connection.execute("DELETE FROM documents WHERE id=?", (document_id,))

    with TestClient(app_module.app) as client:
        assert client.get("/api/v1/health").status_code == 200
        assert client.get("/api/v1/schemes").json()["schemes"] == []


def test_scheme_registry_keeps_operator_only_rbac(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("UIAGENT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    with TestClient(app_module.app) as client:
        session = app_module.sessions.create("admin")
        client.cookies.set(app_module.SESSION_COOKIE, session.cookie_token)
        response = client.get("/api/v1/schemes")
        assert response.status_code == 403
