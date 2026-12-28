"""浏览器上传图片集：文件名净化、图像可解码校验、落盘到 input-sets。"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from .browse import IMAGE_EXTENSIONS

_UNSAFE = re.compile(r"[^A-Za-z0-9._\-一-鿿]")


def sanitize_filename(name: str) -> str:
    """净化上传文件名：去掉目录成分与穿越序列，只保留安全字符。"""
    base = name.replace("\\", "/").split("/")[-1]
    base = base.strip().lstrip(".") or "image"
    base = _UNSAFE.sub("_", base)
    if base in ("", ".", ".."):
        base = "image"
    suffix = Path(base).suffix.lower()
    stem = Path(base).stem[:120] or "image"
    if suffix not in IMAGE_EXTENSIONS:
        suffix = ".png"
    return f"{stem}{suffix}"


def save_input_set(
    files: Iterable[tuple[str, bytes]],
    dest_root: Path,
    *,
    max_file_bytes: int,
    max_files: int,
) -> dict[str, Any]:
    """把上传的图片落盘为一个新的输入集。

    返回 ``{id, path, saved, rejected, ok}``。全部失败时不创建目录。
    """
    items = list(files)
    if not items:
        return {
            "ok": False,
            "id": None,
            "path": None,
            "saved": [],
            "rejected": [{"name": "", "reason": "没有上传文件"}],
        }
    if len(items) > max_files:
        return {
            "ok": False,
            "id": None,
            "path": None,
            "saved": [],
            "rejected": [{"name": "", "reason": f"文件数量 {len(items)} 超过上限 {max_files}"}],
        }

    set_id = uuid.uuid4().hex[:12]
    target = dest_root / set_id
    saved: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    pending: list[tuple[str, bytes]] = []

    for raw_name, data in items:
        if len(data) > max_file_bytes:
            rejected.append({"name": raw_name, "reason": f"文件大小 {len(data)} 超过上限 {max_file_bytes}"})
            continue
        safe_name = sanitize_filename(raw_name)
        buffer = np.frombuffer(data, dtype=np.uint8)
        image = cv2.imdecode(buffer, cv2.IMREAD_UNCHANGED)
        if image is None or image.size == 0:
            rejected.append({"name": raw_name, "reason": "不是可解码的图像文件"})
            continue
        pending.append((safe_name, data))

    if not pending:
        return {"ok": False, "id": None, "path": None, "saved": [], "rejected": rejected}

    target.mkdir(parents=True, exist_ok=True)
    used: set[str] = set()
    for safe_name, data in pending:
        name = safe_name
        counter = 1
        while name in used:
            stem = Path(safe_name).stem
            suffix = Path(safe_name).suffix
            name = f"{stem}_{counter}{suffix}"
            counter += 1
        used.add(name)
        path = target / name
        path.write_bytes(data)
        saved.append({"name": name, "path": str(path), "bytes": len(data)})

    return {"ok": True, "id": set_id, "path": str(target), "saved": saved, "rejected": rejected}
