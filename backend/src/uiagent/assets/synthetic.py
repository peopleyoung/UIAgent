"""内置样本图像的程序化生成（**合成样本，非真实产线图像**）。

三组样本分别对应配方中的焊接面 / 皇冠面 / 外圆面流程，尺寸与缺陷面积按配方
阈值设计，使真实 OpenCV 流程能跑出可验证的 OK/NG：

* 焊接面：``connected-components`` 只保留面积 45000–50000 的连通域，
  ``select-shape`` 下限 40000，``condition-check`` 要求个数为 0。
  因此 OK 样本只有大面积产品主体与细小噪点，NG 样本额外注入面积约 4.7 万的亮斑。
* 皇冠面：只保留面积 150000–250000 的连通域。OK 样本主体面积大于该区间，
  NG 样本注入面积约 20 万的亮斑。
* 外圆面：``keep=largest`` 且无面积下限，``condition-check`` 要求个数为 0，
  意味着**任何前景都会判 NG**。因此合成 OK 样本是无前景的纯黑暗场帧，
  NG 样本注入一个亮斑。这是配方阈值的真实结果，不是伪造。
"""

from __future__ import annotations

import math
import zlib
from pathlib import Path
from typing import Any

import cv2
import numpy as np

SAMPLE_KINDS = ("weld", "crown", "outer")
IMAGE_SIZE = (1600, 1600)

_DEFECT_RADIUS = {"weld": 122, "crown": 252, "outer": 150}
_BODY_RECT = {
    "weld": (120, 120, 780, 760),
    "crown": (120, 120, 900, 980),
}


def _stable_seed(kind: str, tag: str, index: int) -> int:
    """跨进程稳定的种子（不能用内置 hash，字符串哈希随 PYTHONHASHSEED 变化）。"""
    return zlib.crc32(f"{kind}:{tag}:{index}".encode()) & 0x7FFFFFFF


def _background(rng: np.random.Generator, size: tuple[int, int]) -> np.ndarray:
    base = np.full(size, 20, np.uint8)
    noise = rng.integers(-3, 4, size=size, endpoint=False)
    return np.clip(base.astype(np.int16) + noise, 0, 255).astype(np.uint8)


def render_sample(kind: str, *, defect_count: int, seed: int, size: tuple[int, int] = IMAGE_SIZE) -> np.ndarray:
    """渲染一张合成样本灰度图（单通道 uint8）。"""
    if kind not in SAMPLE_KINDS:
        raise ValueError(f"未知样本类型：{kind}")
    rng = np.random.default_rng(seed)
    height, width = size

    if kind == "outer" and defect_count <= 0:
        # 配方要求 region_count == 0，只能是无前景的暗场帧。
        return np.zeros((height, width), np.uint8)

    image = _background(rng, (height, width))

    if kind in _BODY_RECT:
        x0, y0, x1, y1 = _BODY_RECT[kind]
        body = np.zeros((height, width), np.uint8)
        cv2.rectangle(body, (x0, y0), (x1, y1), 200, -1)
        image = np.where(body > 0, 200, image).astype(np.uint8)

    radius = _DEFECT_RADIUS[kind]
    centers = _defect_centers(kind, defect_count, radius, (height, width))
    for cx, cy in centers:
        cv2.circle(image, (cx, cy), radius, 235, -1)
    return image


def _defect_centers(kind: str, count: int, radius: int, size: tuple[int, int]) -> list[tuple[int, int]]:
    height, width = size
    if count <= 0:
        return []
    if kind == "weld":
        anchors = [(1300, 300), (1300, 760), (1300, 1220)]
    elif kind == "crown":
        anchors = [(1330, 400), (1330, 1000)]
    else:
        anchors = [(800, 800), (400, 400), (1200, 1200)]
    centers: list[tuple[int, int]] = []
    for i in range(count):
        cx, cy = anchors[i % len(anchors)]
        offset = (i // len(anchors)) * (radius * 2 + 40)
        cx = min(max(cx + offset, radius), width - radius - 1)
        cy = min(max(cy, radius), height - radius - 1)
        centers.append((int(cx), int(cy)))
    return centers


def write_sample_set(
    out_dir: Path,
    kind: str,
    *,
    ok_count: int = 20,
    ng_count: int = 10,
    size: tuple[int, int] = IMAGE_SIZE,
    subdir: str | None = None,
) -> list[Path]:
    """生成一组 OK/NG 样本文件，返回写入路径列表。``subdir`` 用于对齐配方源目录名。"""
    target = out_dir / (subdir or kind)
    target.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for index in range(1, ok_count + 1):
        image = render_sample(kind, defect_count=0, seed=_stable_seed(kind, "ok", index), size=size)
        path = target / f"ok_{index:03d}.png"
        cv2.imwrite(str(path), image)
        written.append(path)
    for index in range(1, ng_count + 1):
        defects = 1 + (index % 2)
        image = render_sample(kind, defect_count=defects, seed=_stable_seed(kind, "ng", index), size=size)
        path = target / f"ng_{index:03d}.png"
        cv2.imwrite(str(path), image)
        written.append(path)
    return written


def synthesize_runtime_image(kind: str, *, ng: bool, seed: int, size: tuple[int, int] = IMAGE_SIZE) -> np.ndarray:
    """``image-load`` 的 ``synthetic`` 模式：运行时合成，来源类型固定标注为 synthetic。"""
    return render_sample(kind, defect_count=(1 if ng else 0), seed=seed, size=size)


def sample_metadata(kind: str) -> dict[str, Any]:
    return {
        "kind": kind,
        "origin": "synthetic",
        "size": list(IMAGE_SIZE),
        "defectRadius": _DEFECT_RADIUS[kind],
        "note": "合成样本图像，非真实产线采集；阈值按配方 connected-components/select-shape 参数设计。",
    }


def circle_area(radius: int) -> int:
    return int(math.pi * radius * radius)
