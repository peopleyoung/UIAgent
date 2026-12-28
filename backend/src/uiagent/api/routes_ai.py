"""AI 编排接口：官方提示词片段、看板生成（校验通过才落库）与网关连通性探测。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from ..a2ui.catalog import prompt_sections
from ..llm.rules import apply_rules
from .deps import board_of, orchestrator_of, runtime_of

router = APIRouter(prefix="/api/v1/ai", tags=["ai"])


class HistoryTurn(BaseModel):
    role: str
    content: str


class GenerateBody(BaseModel):
    instruction: str = Field(min_length=1)
    currentBoard: dict[str, Any] | None = None
    save: bool = False
    history: list[HistoryTurn] | None = None


class ChatBody(BaseModel):
    """``POST /ai/chat`` 请求体：``message`` 等价于 ``/ai/board`` 的 ``instruction``。"""

    message: str = Field(min_length=1)
    currentBoard: dict[str, Any] | None = None
    save: bool = False
    history: list[HistoryTurn] | None = None


class PingBody(BaseModel):
    prompt: str = "只回复 OK 两个字符，不要解释。"


@router.get("/prompt")
def prompt(request: Request) -> dict[str, Any]:
    sections = prompt_sections()
    return {
        "baseRules": sections["baseRules"],
        "catalogInstructions": sections["catalogInstructions"],
        "systemPrompt": orchestrator_of(request).system_prompt(),
    }


def _origin(request: Request) -> str | None:
    """回声抑制用的来源标识：优先 ``X-Client-Id`` 头，其次 ``clientId`` 查询参数。"""
    return request.headers.get("x-client-id") or request.query_params.get("clientId") or None


def _generate(
    request: Request,
    *,
    instruction: str,
    current_board: dict[str, Any] | None,
    save: bool,
    history: list[HistoryTurn] | None,
) -> dict[str, Any]:
    runtime = runtime_of(request)
    service = board_of(request)
    manifest = runtime.manifest()
    current = current_board
    if current is None and runtime.scheme_id:
        stored = service.get(runtime.scheme_id)
        current = stored["draft"] or stored["published"]
    turns = [turn.model_dump() for turn in history] if history else None

    rule = apply_rules(instruction, manifest, current)
    if rule is not None:
        result: dict[str, Any] = {
            "board": rule["board"],
            "validation": rule["validation"],
            "attempts": 0,
            "llm": None,
            "source": "rule",
            "reply": rule["reply"],
            "appliedCount": rule["appliedCount"],
            "diff": rule["diff"],
            "unchanged": False,
        }
    else:
        result = orchestrator_of(request).generate(instruction, manifest, current_board=current, history=turns)
        result["source"] = "llm"

    if save and runtime.scheme_id:
        if result.get("unchanged"):
            result["saved"] = {"draft": False, "unchanged": True}
        else:
            saved = service.save_draft(runtime.scheme_id, result["board"], record_history=True, origin=_origin(request))
            result["saved"] = {"draft": True, "validation": saved["validation"]}
    return result


@router.post("/board")
def generate_board(request: Request, body: GenerateBody) -> dict[str, Any]:
    return _generate(
        request,
        instruction=body.instruction,
        current_board=body.currentBoard,
        save=body.save,
        history=body.history,
    )


@router.post("/chat")
def chat(request: Request, body: ChatBody) -> dict[str, Any]:
    """``/ai/board`` 的别名：``message`` 映射到 ``instruction``，可带最近几轮 ``history``。"""
    return _generate(
        request,
        instruction=body.message,
        current_board=body.currentBoard,
        save=body.save,
        history=body.history,
    )


@router.post("/ping")
def ping(request: Request, body: PingBody) -> dict[str, Any]:
    response = orchestrator_of(request).gateway.chat(
        [{"role": "user", "content": body.prompt}],
        temperature=0.0,
        max_tokens=64,
    )
    return {"llm": response.to_public_dict(), "content": response.content[:200]}
