"""通信接口：TCP 服务端状态、发送、模拟接收与数据队列快照。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from .deps import runtime_of

router = APIRouter(prefix="/api/v1/communication", tags=["communication"])


class SendBody(BaseModel):
    text: str = Field(min_length=1)


@router.get("/status")
def status(request: Request) -> dict[str, Any]:
    runtime = runtime_of(request)
    tcp = runtime.tcp.status()
    tcp["hostPort"] = runtime.settings.tcp_host_port
    bind_error = runtime.tcp_bind_error or runtime.tcp.bind_error
    tcp["bindError"] = bind_error
    return {"tcp": tcp, "bindError": bind_error, "queues": runtime.queues.snapshot()}


@router.get("/queues")
def queues(request: Request) -> dict[str, Any]:
    return {"queues": runtime_of(request).queues.snapshot()}


@router.post("/send")
def send(request: Request, body: SendBody) -> dict[str, Any]:
    recipients = runtime_of(request).tcp.broadcast(body.text)
    return {"sent": True, "recipients": recipients, "bytes": len(body.text.encode("utf-8"))}


@router.post("/simulate-receive")
async def simulate_receive(request: Request, body: SendBody) -> dict[str, Any]:
    await runtime_of(request).tcp.simulate_receive(body.text)
    return {"accepted": True, "text": body.text}
