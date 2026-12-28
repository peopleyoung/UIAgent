"""M8：PATCH /board/components/{component_id} 确定性局部改单卡。"""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from conftest import import_example, manifest_of

API = "/api/v1"


def default_board(client: TestClient) -> dict[str, Any]:
    response = client.post(f"{API}/board/default")
    assert response.status_code == 200, response.text
    return response.json()["board"]


def cards(board: dict[str, Any]) -> list[dict[str, Any]]:
    return [item for item in board["components"] if item["id"] != "root"]


def card_of(board: dict[str, Any], card_id: str) -> dict[str, Any]:
    return next(item for item in board["components"] if item["id"] == card_id)


def draft_state(client: TestClient) -> dict[str, Any]:
    response = client.get(f"{API}/board/draft")
    assert response.status_code == 200, response.text
    return response.json()


def test_patch_component_renames_title_and_merges_partial_layout(client: TestClient) -> None:
    import_example(client)
    board = default_board(client)
    target = cards(board)[0]
    before = dict(target["layout"])

    response = client.patch(
        f"{API}/board/components/{target['id']}",
        json={"title": "改过的标题", "layout": {"y": 20}},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["validation"]["ok"] is True
    assert payload["revision"] >= 1

    patched = card_of(payload["board"], target["id"])
    assert patched["title"] == "改过的标题"
    assert patched["layout"] == {**before, "y": 20}
    assert card_of(draft_state(client)["draft"], target["id"])["title"] == "改过的标题"


def test_patch_component_rebinds_prop(client: TestClient) -> None:
    import_example(client)
    board = default_board(client)
    manifest = manifest_of(client)
    global_name = manifest["globals"][0]["name"]
    target = next(item for item in cards(board) if item["component"] == "KpiValue")

    response = client.patch(
        f"{API}/board/components/{target['id']}",
        json={"props": {"value": {"@path": f"/live/globals/{global_name}"}}},
    )
    assert response.status_code == 200, response.text
    patched = card_of(response.json()["board"], target["id"])
    assert patched["value"] == {"@path": f"/live/globals/{global_name}"}


def test_patch_component_unknown_id_returns_404(client: TestClient) -> None:
    import_example(client)
    default_board(client)

    response = client.patch(f"{API}/board/components/no_such_card", json={"title": "x"})
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


def test_patch_component_rejects_bad_binding_without_touching_draft(client: TestClient) -> None:
    import_example(client)
    board = default_board(client)
    target = cards(board)[0]
    node_id = manifest_of(client)["flows"][0]["nodes"][0]["id"]

    ok = client.patch(f"{API}/board/components/{target['id']}", json={"title": "第一版"})
    assert ok.status_code == 200, ok.text
    after_ok = draft_state(client)

    bad = client.patch(
        f"{API}/board/components/{target['id']}",
        json={"props": {"value": {"@path": f"/live/nodes/{node_id}/outputs/no_such_port"}}},
    )
    assert bad.status_code == 422, bad.text
    assert bad.json()["code"] == "A2UI_VALIDATION_FAILED"
    assert "BINDING_TARGET_MISSING" in {item["code"] for item in bad.json()["details"]["errors"]}

    after_bad = draft_state(client)
    assert after_bad["revision"] == after_ok["revision"]
    assert after_bad["draft"] == after_ok["draft"]

    # 失败的 PATCH 没有压撤销栈：撤销一次就回到「第一版」之前。
    undo = client.post(f"{API}/board/undo", json={})
    assert undo.status_code == 200, undo.text
    assert undo.json()["remaining"] == 0
    assert card_of(undo.json()["board"], target["id"]).get("title") == card_of(board, target["id"]).get("title")


def test_patch_component_refuses_identity_props(client: TestClient) -> None:
    import_example(client)
    board = default_board(client)
    target = cards(board)[0]

    response = client.patch(f"{API}/board/components/{target['id']}", json={"props": {"id": "hacked"}})
    assert response.status_code == 400
    assert response.json()["code"] == "BAD_REQUEST"
