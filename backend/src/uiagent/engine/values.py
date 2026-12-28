"""端口值到 JSON 数据模型的转换：图像转帧引用，区域列表截断，标量原样输出。"""

from __future__ import annotations

from typing import Any

import numpy as np

from .frames import FrameStore

IMAGE = "image"
REGIONS = "regions"
INTEGER = "integer"
NUMBER = "number"
BOOLEAN = "boolean"
STRING = "string"
JSON = "json"


def is_regions(value: Any) -> bool:
    return bool(
        isinstance(value, list)
        and value
        and all(isinstance(item, dict) and "bbox" in item and "area" in item for item in value[:8])
    )


def value_type_of(value: Any) -> str:
    if isinstance(value, np.ndarray):
        return IMAGE
    if isinstance(value, bool):
        return BOOLEAN
    if isinstance(value, (int, np.integer)):
        return INTEGER
    if isinstance(value, (float, np.floating)):
        return NUMBER
    if isinstance(value, str):
        return STRING
    if is_regions(value):
        return REGIONS
    return JSON


def to_json(
    value: Any,
    *,
    frames: FrameStore,
    now: float,
    max_regions: int,
    overlays: list[dict[str, Any]] | None = None,
) -> Any:
    """把端口值转换为可 JSON 序列化的结构；图像写入帧缓存并返回引用。"""
    if isinstance(value, np.ndarray):
        image_id = frames.put(value, now=now)
        ref: dict[str, Any] = {
            "kind": "image",
            "imageId": image_id,
            "imageUrl": f"/api/v1/frames/{image_id}",
            "width": int(value.shape[1]),
            "height": int(value.shape[0]),
            "channels": 1 if value.ndim == 2 else int(value.shape[2]),
        }
        if overlays:
            ref["overlays"] = overlays[:max_regions]
        return ref
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.floating):
        return float(value)
    if isinstance(value, (int, float, str)) or value is None:
        return value
    if is_regions(value):
        items = [_plain(item) for item in value[:max_regions]]
        return {
            "kind": "regions",
            "count": len(value),
            "truncated": len(value) > max_regions,
            "items": items,
        }
    return _plain(value)


def _plain(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.floating):
        return float(value)
    return value


def summarize(value: Any) -> str:
    """给日志与事件用的单行摘要。"""
    if isinstance(value, np.ndarray):
        return f"image {value.shape[1]}x{value.shape[0]}x{1 if value.ndim == 2 else value.shape[2]}"
    if is_regions(value):
        return f"regions[{len(value)}]"
    text = repr(value)
    return text if len(text) <= 120 else text[:117] + "..."
