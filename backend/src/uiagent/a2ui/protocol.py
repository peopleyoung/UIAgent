"""A2UI 协议消息构造与看板文档（``.imui.json``）结构。"""

from __future__ import annotations

import time
from typing import Any

from .catalog import PROTOCOL_VERSION, catalog_id

BOARD_FORMAT_VERSION = 1
DEFAULT_SURFACE_ID = "board"
LIVE_ROOT = "/live"


def binding(path: str) -> dict[str, str]:
    return {"@path": path}


def create_surface(
    surface_id: str,
    components: list[dict[str, Any]],
    *,
    catalog: str | None = None,
    data_model: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "surfaceId": surface_id,
        "catalogId": catalog or catalog_id(),
        "components": components,
    }
    if data_model is not None:
        payload["dataModel"] = data_model
    return {"version": PROTOCOL_VERSION, "createSurface": payload}


def update_components(surface_id: str, components: list[dict[str, Any]]) -> dict[str, Any]:
    return {"version": PROTOCOL_VERSION, "updateComponents": {"surfaceId": surface_id, "components": components}}


def update_data_model(surface_id: str, value: Any, *, path: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"surfaceId": surface_id, "value": value}
    if path:
        payload["path"] = path
    return {"version": PROTOCOL_VERSION, "updateDataModel": payload}


def delete_surface(surface_id: str) -> dict[str, Any]:
    return {"version": PROTOCOL_VERSION, "deleteSurface": {"surfaceId": surface_id}}


def board_document(
    components: list[dict[str, Any]],
    *,
    surface_id: str = DEFAULT_SURFACE_ID,
    title: str = "UIAgent 看板",
    note: str = "",
) -> dict[str, Any]:
    now = time.time()
    return {
        "formatVersion": BOARD_FORMAT_VERSION,
        "protocolVersion": PROTOCOL_VERSION,
        "catalogId": catalog_id(),
        "surfaceId": surface_id,
        "title": title,
        "note": note,
        "components": components,
        "createdAt": now,
        "updatedAt": now,
    }


def board_messages(
    board: dict[str, Any],
    data_model: dict[str, Any] | None = None,
    *,
    surface_id: str | None = None,
) -> list[dict[str, Any]]:
    """把看板文档装配成官方 A2UI v1.0 消息。

    实时数据模型写在 ``/live`` 路径下，与看板绑定 ``{"@path": "/live/..."}`` 一致，
    前端可以直接喂给官方 ``MessageProcessor``，不会产生 ``/live/live`` 双层嵌套。
    """
    resolved_surface = surface_id or str(board.get("surfaceId") or DEFAULT_SURFACE_ID)
    components = list(board.get("components") or [])
    messages = [create_surface(resolved_surface, components, catalog=str(board.get("catalogId") or catalog_id()))]
    if data_model is not None:
        messages.append(update_data_model(resolved_surface, data_model, path=LIVE_ROOT))
    return messages
