"""Windows 配方路径到容器内路径的映射。

配方里的 ``source_path`` 常是产线工控机路径（如 ``H:/SES_Line_8_soft/weld_surface_soft_data_input``），
在容器内不存在。这里提供显式映射表（``UIAGENT_PATH_MAP``），未命中时退化为
"取末段目录名挂到图片根目录下"，并在返回里写明映射过程，便于诊断。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .browse import PathSecurityError

_WINDOWS_PATH = re.compile(r"^[A-Za-z]:[\\/]")


@dataclass(frozen=True)
class PathMapping:
    pairs: tuple[tuple[str, Path], ...]

    @classmethod
    def from_env(cls, raw: str | None = None) -> PathMapping:
        raw = raw if raw is not None else os.environ.get("UIAGENT_PATH_MAP", "")
        pairs: list[tuple[str, Path]] = []
        for chunk in raw.split(";"):
            chunk = chunk.strip()
            if not chunk or "=" not in chunk:
                continue
            src, dst = chunk.split("=", 1)
            pairs.append((_normalize(src.strip()), Path(dst.strip())))
        pairs.sort(key=lambda item: len(item[0]), reverse=True)
        return cls(tuple(pairs))


def _normalize(text: str) -> str:
    return text.replace("\\", "/").rstrip("/").lower()


def is_windows_path(raw: str) -> bool:
    return bool(_WINDOWS_PATH.match(raw)) or "\\" in raw


def resolve_source_path(raw: str, allowed_roots: tuple[Path, ...], mapping: PathMapping) -> dict[str, Any]:
    """把配方路径解析为容器内路径，返回 ``{path, origin, note}``。

    ``origin`` 取值：``recipe-path``（原样可用）、``mapped``（命中映射表）、
    ``basename-fallback``（取末段挂到图片根目录）、``relative``（相对路径拼接）。
    解析不出可用路径时 ``path`` 为 None。

    无论走哪条分支，返回前都会强制 ``resolve()`` 规范化并校验结果落在
    ``allowed_roots`` 之内；越界（``/etc/passwd``、``../..`` 逃逸等）一律抛
    ``PathSecurityError``（``code="PATH_FORBIDDEN"``），绝不交给调用方去读。
    """
    text = (raw or "").strip()
    if not text:
        return {"path": None, "origin": "empty", "note": "source_path 为空"}

    if not is_windows_path(text):
        candidate = Path(text)
        if candidate.is_absolute():
            return _validated(candidate, "recipe-path", "容器内绝对路径", allowed_roots, text)
        if allowed_roots:
            joined = allowed_roots[0] / text
            return _validated(joined, "relative", f"相对路径拼接到 {allowed_roots[0]}", allowed_roots, text)
        return {"path": None, "origin": "unresolved", "note": "没有可用的图片根目录"}

    normalized = _normalize(text)
    original = text.replace("\\", "/").rstrip("/")
    for src, dst in mapping.pairs:
        if normalized.startswith(src):
            remainder = original[len(src) :].lstrip("/")
            return _validated(
                dst / remainder if remainder else dst,
                "mapped",
                f"Windows 路径 {text} 经映射表 {src} -> {dst}",
                allowed_roots,
                text,
            )

    last = original.rsplit("/", 1)[-1]
    if allowed_roots and last:
        return _validated(
            allowed_roots[0] / last,
            "basename-fallback",
            (
                f"Windows 路径 {text} 未命中映射表，退化为图片根目录下的同名子目录 {last}"
                "；可用 UIAGENT_PATH_MAP 配置精确映射"
            ),
            allowed_roots,
            text,
        )
    return {"path": None, "origin": "unresolved", "note": f"无法解析 Windows 路径 {text}"}


def _validated(candidate: Path, origin: str, note: str, allowed_roots: tuple[Path, ...], raw: str) -> dict[str, Any]:
    """规范化并校验候选路径必须落在白名单根目录内，否则拒绝读取。"""
    try:
        resolved = candidate.resolve()
    except OSError as exc:
        raise PathSecurityError(f"配方路径无法解析：{exc}", code="PATH_FORBIDDEN") from exc
    allowed: list[Path] = []
    for root in allowed_roots:
        try:
            allowed.append(Path(root).resolve())
        except OSError:  # pragma: no cover - 非法根目录
            continue
    if not allowed:
        raise PathSecurityError("没有配置任何可用的图片根目录", code="PATH_FORBIDDEN")
    for root in allowed:
        if resolved == root or root in resolved.parents:
            return {"path": resolved, "origin": origin, "note": note}
    raise PathSecurityError(
        f"配方路径 {raw} 解析结果 {resolved} 不在允许的图片根目录内：{[str(item) for item in allowed]}",
        code="PATH_FORBIDDEN",
    )
