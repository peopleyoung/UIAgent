"""输入源目录浏览：只允许白名单根目录及其子目录，防止路径穿越与软链接逃逸。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff")


class PathSecurityError(Exception):
    def __init__(self, message: str, code: str = "PATH_FORBIDDEN") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


def _resolved_roots(roots: tuple[str, ...] | list[str]) -> list[Path]:
    out: list[Path] = []
    for root in roots:
        try:
            out.append(Path(root).resolve())
        except OSError:  # pragma: no cover - 非法路径
            continue
    return out


def resolve_within_roots(path_str: str, roots: tuple[str, ...] | list[str]) -> Path:
    """把用户给出的路径限制在白名单根目录内，越界即拒绝。"""
    allowed = _resolved_roots(roots)
    if not allowed:
        raise PathSecurityError("没有配置任何可浏览的图片根目录")
    if not path_str:
        raise PathSecurityError("path 不能为空")
    candidate = Path(path_str)
    try:
        resolved = candidate.resolve()
    except OSError as exc:
        raise PathSecurityError(f"路径无法解析：{exc}") from exc

    for root in allowed:
        if resolved == root or root in resolved.parents:
            return resolved
    raise PathSecurityError(f"路径 {path_str} 不在允许的根目录内：{[str(r) for r in allowed]}")


def _count_images(directory: Path) -> int:
    count = 0
    try:
        for entry in directory.iterdir():
            if entry.is_file() and entry.suffix.lower() in IMAGE_EXTENSIONS:
                count += 1
    except OSError:  # pragma: no cover - 权限异常
        return 0
    return count


def list_roots(roots: tuple[str, ...] | list[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for root in _resolved_roots(roots):
        out.append(
            {
                "path": str(root),
                "exists": root.is_dir(),
                "imageCount": _count_images(root) if root.is_dir() else 0,
                "subdirCount": sum(1 for e in root.iterdir() if e.is_dir()) if root.is_dir() else 0,
            }
        )
    return out


def browse(path_str: str, roots: tuple[str, ...] | list[str]) -> dict[str, Any]:
    resolved = resolve_within_roots(path_str, roots)
    if not resolved.is_dir():
        raise PathSecurityError(f"目录不存在：{resolved}")
    directories: list[dict[str, Any]] = []
    images = 0
    for entry in sorted(resolved.iterdir(), key=lambda p: p.name.lower()):
        if entry.is_symlink():
            continue
        if entry.is_dir():
            directories.append(
                {
                    "name": entry.name,
                    "path": str(entry),
                    "imageCount": _count_images(entry),
                }
            )
        elif entry.is_file() and entry.suffix.lower() in IMAGE_EXTENSIONS:
            images += 1
    return {
        "path": str(resolved),
        "directories": directories,
        "imageCount": images,
        "allowedRoots": [str(r) for r in _resolved_roots(roots)],
    }
