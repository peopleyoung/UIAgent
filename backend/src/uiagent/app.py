"""FastAPI 应用装配：生命周期、路由、统一错误与 CORS。

用 ``uvicorn uiagent.app:create_app --factory`` 启动，避免导入期产生副作用。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from . import __version__
from .a2ui.board import BoardService
from .api import routes_ai, routes_assets, routes_board, routes_comm, routes_runtime, routes_system, ws
from .api.errors import error_body, register_error_handlers
from .api.origin import MUTATING_METHODS, origin_allowed, request_hosts
from .config import Settings, get_settings
from .engine.runtime import Runtime
from .llm.orchestrator import BoardOrchestrator


class SameOriginMiddleware:
    """写操作（POST/PUT/DELETE/PATCH）强制同源或白名单 Origin。"""

    def __init__(self, app: ASGIApp, allowed_origins: tuple[str, ...]) -> None:
        self.app = app
        self.allowed_origins = allowed_origins

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] in MUTATING_METHODS:
            headers = Headers(scope=scope)
            origin = headers.get("origin")
            if origin is not None and not origin_allowed(origin, request_hosts(headers), self.allowed_origins):
                response = JSONResponse(
                    status_code=403,
                    content=error_body("ORIGIN_FORBIDDEN", "跨源写操作被拒绝", {"origin": origin}),
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def create_app(settings: Settings | None = None, runtime: Runtime | None = None) -> FastAPI:
    resolved = settings or get_settings()
    engine = runtime or Runtime(resolved)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await engine.startup()
        try:
            yield
        finally:
            await engine.shutdown()

    app = FastAPI(title="UIAgent Backend", version=__version__, lifespan=lifespan)
    app.state.settings = resolved
    app.state.runtime = engine
    app.state.board = BoardService(
        engine.storage,
        resolved,
        manifest_provider=engine.manifest,
        emit=engine.publish,
    )
    app.state.orchestrator = BoardOrchestrator(resolved)

    register_error_handlers(app)
    app.add_middleware(SameOriginMiddleware, allowed_origins=resolved.allowed_origins)
    if resolved.allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(resolved.allowed_origins),
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    for router in (
        routes_system.router,
        routes_runtime.router,
        routes_assets.router,
        routes_board.router,
        routes_ai.router,
        routes_comm.router,
        ws.router,
    ):
        app.include_router(router)
    return app
