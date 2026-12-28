"""统一错误响应：所有异常都转成 ``{code, message, details}``。"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from ..a2ui.catalog import A2uiError
from ..assets.browse import PathSecurityError
from ..llm.gateway import LlmError
from ..operators.base import OperatorError
from ..recipe.parser import RecipeParseError


def error_body(code: str, message: str, details: Any = None) -> dict[str, Any]:
    return {"code": code, "message": message, "details": details if details is not None else {}}


# A2UI 错误码到 HTTP 状态的映射：解析/校验/生成失败 422，网关失败 502，未发布 404，其余沿用 400。
A2UI_STATUS: dict[str, int] = {
    "A2UI_PARSE_EMPTY": 422,
    "A2UI_PARSE_FAILED": 422,
    "A2UI_NO_COMPONENTS": 422,
    "A2UI_VALIDATION_FAILED": 422,
    "BOARD_GENERATION_FAILED": 422,
    "BOARD_NOT_PUBLISHED": 404,
    "LLM_CALL_FAILED": 502,
}


def a2ui_status(code: str) -> int:
    return A2UI_STATUS.get(code, 400)


def _response(status: int, code: str, message: str, details: Any = None) -> JSONResponse:
    return JSONResponse(status_code=status, content=error_body(code, message, details))


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(RecipeParseError)
    async def _recipe(_: Request, exc: RecipeParseError) -> JSONResponse:
        return _response(
            422,
            "RECIPE_INVALID",
            exc.message,
            {"diagnostics": [item.model_dump() for item in exc.diagnostics]},
        )

    @app.exception_handler(A2uiError)
    async def _a2ui(_: Request, exc: A2uiError) -> JSONResponse:
        return _response(a2ui_status(exc.code), exc.code, exc.message, exc.details)

    @app.exception_handler(OperatorError)
    async def _operator(_: Request, exc: OperatorError) -> JSONResponse:
        return _response(400, exc.code, exc.message, exc.details)

    @app.exception_handler(PathSecurityError)
    async def _path(_: Request, exc: PathSecurityError) -> JSONResponse:
        return _response(400, getattr(exc, "code", "PATH_FORBIDDEN"), exc.message, {})

    @app.exception_handler(LlmError)
    async def _llm(_: Request, exc: LlmError) -> JSONResponse:
        return _response(502, exc.code, exc.message, exc.details)

    @app.exception_handler(KeyError)
    async def _key(_: Request, exc: KeyError) -> JSONResponse:
        return _response(404, "NOT_FOUND", str(exc.args[0] if exc.args else exc), {})

    @app.exception_handler(FileNotFoundError)
    async def _file(_: Request, exc: FileNotFoundError) -> JSONResponse:
        return _response(404, "NOT_FOUND", str(exc), {})

    @app.exception_handler(ValueError)
    async def _value(_: Request, exc: ValueError) -> JSONResponse:
        return _response(400, "BAD_REQUEST", str(exc), {})
