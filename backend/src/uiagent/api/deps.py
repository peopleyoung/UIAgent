"""请求依赖：从 app.state 取出运行时与各服务。"""

from __future__ import annotations

from fastapi import Request

from ..a2ui.board import BoardService
from ..config import Settings
from ..engine.runtime import Runtime
from ..llm.orchestrator import BoardOrchestrator


def settings_of(request: Request) -> Settings:
    return request.app.state.settings


def runtime_of(request: Request) -> Runtime:
    return request.app.state.runtime


def board_of(request: Request) -> BoardService:
    return request.app.state.board


def orchestrator_of(request: Request) -> BoardOrchestrator:
    return request.app.state.orchestrator
