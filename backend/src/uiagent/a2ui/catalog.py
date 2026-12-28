"""官方 A2UI Catalog 加载、提示词生成、响应解析与官方校验。

只依赖官方包：``a2ui-core``（``a2ui.core``）与 ``a2ui-agent-sdk``（``a2ui.agent``）。
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from a2ui.agent import DirectJsonFormat, DirectJsonParser, RawA2uiPart, to_message_dicts
from a2ui.core import Catalog
from a2ui.utils import validate_payload

CATALOG_PATH = Path(__file__).parent / "catalog" / "vision_catalog.json"
PROTOCOL_VERSION = "1.0"
CATALOG_ID = "https://uiagent.local/catalogs/vision/v1"

_FENCE = re.compile(r"```(?:json)?\s*(.+?)```", re.DOTALL | re.IGNORECASE)


class A2uiError(Exception):
    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


@lru_cache(maxsize=1)
def load_catalog_schema() -> dict[str, Any]:
    return json.loads(CATALOG_PATH.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def get_catalog() -> Any:
    return Catalog.from_json(load_catalog_schema())


def catalog_id() -> str:
    return str(get_catalog().id or CATALOG_ID)


def validate_messages(messages: list[dict[str, Any]]) -> None:
    """用官方校验器按渲染端视角校验一批消息；失败抛 A2uiError。"""
    try:
        validate_payload([get_catalog()], messages)
    except Exception as exc:  # 官方异常类型较多，统一包装
        raise A2uiError("A2UI_VALIDATION_FAILED", f"官方校验失败：{exc}", {"messages": len(messages)}) from exc


def prompt_sections() -> dict[str, str]:
    """官方提示词片段：基础规则 + 本 catalog 的组件说明。"""
    fmt = DirectJsonFormat([get_catalog()])
    generator = fmt.prompt_generator
    return {
        "baseRules": generator.generate_base_rules(),
        "catalogInstructions": generator.generate_catalog_instructions(),
    }


def _compile(parser: Any, text: str) -> list[Any]:
    compiled: list[Any] = []
    for part in parser.unwrap(text):
        inner = getattr(part, "part", None)
        if not isinstance(inner, RawA2uiPart) or not getattr(part, "is_final", True):
            continue
        compiled.extend(parser.compile(inner.a2ui_raw, is_final=True))
    return compiled


def _json_candidates(text: str) -> list[str]:
    """收集模型输出里所有可能的 JSON 片段（按出现顺序去重），逐个交给官方解析器尝试。

    先取全部 ``` 围栏块（块内首行可能是一句说明，所以整块之外再扫一遍块内的括号起点），
    再扫正文里每一处 ``[`` / ``{`` 位置起的平衡 JSON 片段。散文里的花括号（``{不是 JSON}``）
    用 ``json.JSONDecoder.raw_decode`` 配对失败就自然跳过，绝不会被整段吞掉。
    """
    decoder = json.JSONDecoder()
    seen: set[str] = set()
    candidates: list[str] = []

    def push(candidate: str) -> None:
        candidate = candidate.strip()
        if candidate and candidate not in seen:
            seen.add(candidate)
            candidates.append(candidate)

    def scan(body: str) -> None:
        for index, char in enumerate(body):
            if char not in "[{":
                continue
            try:
                _, end = decoder.raw_decode(body, index)
            except ValueError:
                continue
            push(body[index:end])

    for match in _FENCE.finditer(text):
        body = match.group(1)
        push(body)
        scan(body)
    scan(text)
    return candidates


def parse_response_text(text: str) -> list[dict[str, Any]]:
    """用官方 DirectJsonParser 从模型输出中提取并编译 A2UI 消息。

    先按官方约定解析已闭合的 ``<a2ui-json>`` 块；官方解析失败或一条都没编译出来时，
    回落到逐个尝试候选 JSON 片段，再交给同一个官方解析器编译，
    保证最终产物仍然过官方校验。官方异常统一包装成 A2uiError，便于上层带反馈重试。
    """
    parser = DirectJsonParser([get_catalog()])
    compiled: list[Any] = []
    failure: Exception | None = None
    try:
        compiled = _compile(parser, text)
    except Exception as exc:  # 官方解析/校验异常类型较多，统一包装
        failure = exc
    if not compiled:
        candidates = _json_candidates(text)
        for candidate in candidates:
            try:
                compiled = _compile(parser, f"<a2ui-json>\n{candidate}\n</a2ui-json>")
            except Exception as exc:
                failure = exc
                continue
            if compiled:
                break
        if not compiled and candidates:
            raise A2uiError(
                "A2UI_PARSE_FAILED",
                f"官方解析失败：{failure}" if failure is not None else "候选 JSON 片段都没有编译出 A2UI 消息",
                {"text": text[:400], "candidates": len(candidates)},
            )
    if not compiled:
        if failure is not None:
            raise A2uiError("A2UI_PARSE_FAILED", f"官方解析失败：{failure}", {"text": text[:400]}) from failure
        raise A2uiError("A2UI_PARSE_EMPTY", "模型输出中没有可编译的 <a2ui-json> 消息", {"text": text[:400]})
    return to_message_dicts(compiled)


def components_from_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """从消息里取出组件列表（createSurface 或 updateComponents）。"""
    for message in messages:
        for key in ("createSurface", "updateComponents"):
            payload = message.get(key)
            if isinstance(payload, dict) and isinstance(payload.get("components"), list):
                return [dict(item) for item in payload["components"]]
    raise A2uiError("A2UI_NO_COMPONENTS", "消息中没有组件列表", {"messages": len(messages)})
