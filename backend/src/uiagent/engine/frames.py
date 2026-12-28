"""节点输出图像的 LRU 帧缓存：按张数与字节数双上限淘汰，供 HTTP 与看板按 imageId 取图。"""

from __future__ import annotations

import threading
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np


@dataclass
class Frame:
    image_id: str
    array: np.ndarray
    width: int
    height: int
    channels: int
    nbytes: int
    created_at: float


class FrameStore:
    def __init__(self, max_count: int, max_bytes: int) -> None:
        self._max_count = max(1, int(max_count))
        self._max_bytes = max(1, int(max_bytes))
        self._frames: OrderedDict[str, Frame] = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()
        self._evicted = 0

    def put(self, image: np.ndarray, *, now: float) -> str:
        if not isinstance(image, np.ndarray) or image.size == 0:
            raise ValueError("只能缓存非空 numpy 图像")
        height, width = image.shape[0], image.shape[1]
        channels = 1 if image.ndim == 2 else int(image.shape[2])
        frame = Frame(
            image_id=f"frm_{uuid.uuid4().hex[:16]}",
            array=image,
            width=int(width),
            height=int(height),
            channels=channels,
            nbytes=int(image.nbytes),
            created_at=now,
        )
        with self._lock:
            self._frames[frame.image_id] = frame
            self._bytes += frame.nbytes
            self._evict_locked()
        return frame.image_id

    def _evict_locked(self) -> None:
        while self._frames and (len(self._frames) > self._max_count or self._bytes > self._max_bytes):
            _, frame = self._frames.popitem(last=False)
            self._bytes -= frame.nbytes
            self._evicted += 1

    def get(self, image_id: str) -> Frame | None:
        with self._lock:
            frame = self._frames.get(image_id)
            if frame is not None:
                self._frames.move_to_end(image_id)
            return frame

    def meta(self, image_id: str) -> dict[str, Any] | None:
        frame = self.get(image_id)
        if frame is None:
            return None
        return {
            "imageId": frame.image_id,
            "width": frame.width,
            "height": frame.height,
            "channels": frame.channels,
            "bytes": frame.nbytes,
            "createdAt": frame.created_at,
        }

    def encode_png(self, image_id: str) -> bytes | None:
        frame = self.get(image_id)
        if frame is None:
            return None
        ok, buffer = cv2.imencode(".png", frame.array)
        if not ok:  # pragma: no cover - OpenCV 编码失败
            return None
        return buffer.tobytes()

    def clear(self) -> None:
        with self._lock:
            self._frames.clear()
            self._bytes = 0

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "count": len(self._frames),
                "bytes": self._bytes,
                "maxCount": self._max_count,
                "maxBytes": self._max_bytes,
                "evicted": self._evicted,
            }
