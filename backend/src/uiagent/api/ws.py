"""WebSocket：Origin 校验、初始数据模型快照、聚合事件流（单调 seq）与 ping/pong。

seq 在**发送时**现取：同一连接上 hello < snapshot < batch 严格单调递增，
前端 ``seq <= seqRef.current`` 的去重逻辑无需改动。
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from .origin import origin_allowed, request_hosts

router = APIRouter()


def _dump(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def _hello(app: Any, runtime: Any) -> dict[str, Any]:
    draft_revision = 0
    published_version = 0
    board = getattr(app.state, "board", None)
    if board is not None and runtime.scheme_id:
        info = board.get(runtime.scheme_id)
        draft_revision = int(info.get("draftRevision") or 0)
        published_version = int(info.get("publishedVersion") or 0)
    return {
        "type": "hello",
        "seq": runtime.next_seq(),
        "at": time.time(),
        "schemeId": runtime.scheme_id,
        "running": runtime.continuous_running,
        "continuous": {"running": runtime.continuous_running, "flows": list(runtime.continuous_flows)},
        "draftRevision": draft_revision,
        "publishedVersion": published_version,
    }


@router.websocket("/api/v1/ws")
async def board_socket(websocket: WebSocket, snapshot: bool = True) -> None:
    app = websocket.app
    settings = app.state.settings
    runtime = app.state.runtime
    origin = websocket.headers.get("origin")
    if not origin_allowed(origin, request_hosts(websocket.headers), settings.allowed_origins):
        await websocket.close(code=4403)
        return

    await websocket.accept()
    events = runtime.subscribe()
    await websocket.send_text(_dump(_hello(app, runtime)))
    if snapshot:
        await websocket.send_text(
            _dump({"type": "snapshot", "seq": runtime.next_seq(), "dataModel": runtime.state()["live"]})
        )

    async def reader() -> None:
        try:
            while True:
                raw = await websocket.receive_text()
                try:
                    message = json.loads(raw)
                except json.JSONDecodeError:
                    await websocket.send_text(_dump({"type": "error", "message": "非法 JSON"}))
                    continue
                kind = message.get("type") if isinstance(message, dict) else None
                if kind == "ping":
                    await websocket.send_text(_dump({"type": "pong", "seq": runtime.next_seq(), "at": time.time()}))
                elif kind == "snapshot":
                    await websocket.send_text(
                        _dump({"type": "snapshot", "seq": runtime.next_seq(), "dataModel": runtime.state()["live"]})
                    )
                else:
                    await websocket.send_text(_dump({"type": "error", "message": f"不支持的消息类型：{kind!r}"}))
        except (WebSocketDisconnect, RuntimeError):
            return

    reader_task = asyncio.create_task(reader())
    try:
        while True:
            message = await events.get()
            if not isinstance(message, dict):  # pragma: no cover - 订阅队列只放 dict
                continue
            payload = dict(message)
            payload["seq"] = runtime.next_seq()
            await websocket.send_text(_dump(payload))
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        reader_task.cancel()
        runtime.unsubscribe(events)
