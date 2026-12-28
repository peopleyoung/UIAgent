"""视觉类算子：image-load / to-gray / binarization / connected-components / select-shape / region-display。

全部基于真实 OpenCV + NumPy 实现；错误一律抛 :class:`OperatorError` 并带错误码，
绝不静默返回假 OK。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import cv2
import numpy as np

from ..assets import synthetic
from ..assets.browse import IMAGE_EXTENSIONS
from .base import (
    OperatorContext,
    OperatorError,
    OperatorResult,
    ParamSpec,
    PortSpec,
    ValueType,
    register_operator,
)

MAX_IMAGE_FILE_BYTES = 64 * 1024 * 1024
MAX_IMAGE_PIXELS = 8192 * 8192
MAX_CONTOUR_REGIONS = 500
MAX_POLYGON_POINTS = 64


# --------------------------------------------------------------------------- 工具


def read_image_file(path: Path) -> np.ndarray:
    """用 ``cv2.imdecode`` 读图（支持中文路径），带文件大小与像素上限保护。"""
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise OperatorError("IMAGE_READ_FAILED", f"无法读取图像文件：{exc}", {"path": str(path)}) from exc
    if size > MAX_IMAGE_FILE_BYTES:
        raise OperatorError(
            "IMAGE_TOO_LARGE",
            f"图像文件 {size} 字节超过上限 {MAX_IMAGE_FILE_BYTES}",
            {"path": str(path), "bytes": size},
        )
    try:
        buffer = np.fromfile(str(path), dtype=np.uint8)
    except OSError as exc:
        raise OperatorError("IMAGE_READ_FAILED", f"读取图像失败：{exc}", {"path": str(path)}) from exc
    image = cv2.imdecode(buffer, cv2.IMREAD_UNCHANGED)
    if image is None or image.size == 0:
        raise OperatorError("IMAGE_DECODE_FAILED", "图像无法解码", {"path": str(path)})
    if image.shape[0] * image.shape[1] > MAX_IMAGE_PIXELS:
        raise OperatorError(
            "IMAGE_TOO_LARGE",
            f"图像像素数 {image.shape[0]}x{image.shape[1]} 超过上限",
            {"path": str(path), "shape": list(image.shape)},
        )
    return normalize_image(image)


def normalize_image(image: np.ndarray) -> np.ndarray:
    """统一为 uint8 的 BGR 三通道或单通道灰度。"""
    if image.dtype != np.uint8:
        image = np.clip(image, 0, 255).astype(np.uint8)
    if image.ndim == 2:
        return image
    if image.ndim == 3 and image.shape[2] == 4:
        return cv2.cvtColor(image, cv2.COLOR_BGRA2BGR)
    if image.ndim == 3 and image.shape[2] == 1:
        return image[:, :, 0]
    if image.ndim == 3 and image.shape[2] == 3:
        return image
    raise OperatorError("IMAGE_FORMAT_UNSUPPORTED", f"不支持的图像形状 {image.shape}")


def to_bgr(image: np.ndarray) -> np.ndarray:
    if image.ndim == 2:
        return cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    return image


def to_gray_array(image: np.ndarray) -> np.ndarray:
    if image.ndim == 2:
        return image
    return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)


def require_image(inputs: dict[str, Any], port: str = "image") -> np.ndarray:
    value = inputs.get(port)
    if value is None:
        raise OperatorError("INPUT_MISSING", f"缺少输入端口 {port}", {"port": port})
    if not isinstance(value, np.ndarray):
        raise OperatorError(
            "INPUT_TYPE_INVALID", f"输入端口 {port} 不是图像", {"port": port, "type": type(value).__name__}
        )
    return value


def require_regions(inputs: dict[str, Any], port: str = "regions") -> list[dict[str, Any]]:
    value = inputs.get(port)
    if value is None:
        raise OperatorError("INPUT_MISSING", f"缺少输入端口 {port}", {"port": port})
    if not isinstance(value, list):
        raise OperatorError(
            "INPUT_TYPE_INVALID", f"输入端口 {port} 不是区域列表", {"port": port, "type": type(value).__name__}
        )
    return value


def resolve_threshold_8bit(threshold: int) -> int:
    """把配方阈值换算为 8 位灰度阈值。

    配方中阈值取值跨度很大（128 与 32440/32767 并存）。约定：``<= 255`` 直接按
    8 位灰度使用；``> 255`` 视为 0–32767 定点数，按 ``*255/32767`` 换算。
    """
    if threshold <= 255:
        return int(threshold)
    return int(round(threshold * 255 / 32767))


def _binarize_foreground(image: np.ndarray) -> np.ndarray:
    """把输入规整为 0/255 二值图：非二值输入按 >127 视为前景。"""
    gray = to_gray_array(image)
    unique = np.unique(gray)
    if unique.size <= 2 and set(int(v) for v in unique) <= {0, 255}:
        return gray
    return np.where(gray > 127, 255, 0).astype(np.uint8)


def _region_from_component(
    index: int,
    labels: np.ndarray,
    stats: np.ndarray,
    centroids: np.ndarray,
    with_contour: bool,
) -> dict[str, Any]:
    x = int(stats[index, cv2.CC_STAT_LEFT])
    y = int(stats[index, cv2.CC_STAT_TOP])
    w = int(stats[index, cv2.CC_STAT_WIDTH])
    h = int(stats[index, cv2.CC_STAT_HEIGHT])
    area = int(stats[index, cv2.CC_STAT_AREA])
    cx = float(centroids[index][0])
    cy = float(centroids[index][1])
    region: dict[str, Any] = {
        "id": int(index),
        "area": area,
        "bbox": [x, y, w, h],
        "centroid": [round(cx, 2), round(cy, 2)],
    }
    if with_contour:
        roi = (labels[y : y + h, x : x + w] == index).astype(np.uint8)
        contours, _ = cv2.findContours(roi, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if contours:
            contour = max(contours, key=cv2.contourArea)
            contour = contour + np.array([[x, y]], dtype=contour.dtype)
            rect = cv2.minAreaRect(contour)
            (rcx, rcy), (rw, rh), angle = rect
            region["rect"] = {
                "cx": round(float(rcx), 2),
                "cy": round(float(rcy), 2),
                "w": round(float(rw), 2),
                "h": round(float(rh), 2),
                "angle": round(float(angle), 2),
            }
            epsilon = 0.01 * cv2.arcLength(contour, True)
            approx = cv2.approxPolyDP(contour, epsilon, True)
            points = [[int(p[0][0]), int(p[0][1])] for p in approx[:MAX_POLYGON_POINTS]]
            region["polygon"] = points
    return region


def _annotate(image: np.ndarray, regions: list[dict[str, Any]]) -> np.ndarray:
    canvas = to_bgr(image).copy()
    for i, region in enumerate(regions):
        color = _palette(i)
        x, y, w, h = region["bbox"]
        cv2.rectangle(canvas, (x, y), (x + w, y + h), color, 2)
        cx, cy = region["centroid"]
        cv2.circle(canvas, (int(cx), int(cy)), 4, color, -1)
    return canvas


_PALETTE = [
    (0, 200, 255),
    (60, 220, 60),
    (255, 120, 40),
    (200, 60, 200),
    (40, 200, 200),
    (120, 120, 255),
]


def _palette(index: int) -> tuple[int, int, int]:
    return _PALETTE[index % len(_PALETTE)]


def _parse_color(text: str, default: tuple[int, int, int]) -> tuple[int, int, int]:
    parts = [p.strip() for p in str(text).split(",") if p.strip()]
    if len(parts) != 3:
        return default
    try:
        values = [max(0, min(255, int(float(p)))) for p in parts]
    except ValueError:
        return default
    return (values[0], values[1], values[2])


def build_overlays(regions: list[dict[str, Any]], *, with_polygon: bool = True) -> list[dict[str, Any]]:
    """把区域列表转换为前端可用的叠加图元。"""
    overlays: list[dict[str, Any]] = []
    for region in regions:
        x, y, w, h = region["bbox"]
        overlays.append({"kind": "rect", "x": x, "y": y, "w": w, "h": h, "tone": "info"})
        cx, cy = region["centroid"]
        overlays.append({"kind": "point", "x": cx, "y": cy, "tone": "ok"})
        if with_polygon and region.get("polygon"):
            overlays.append({"kind": "polygon", "points": region["polygon"], "tone": "info"})
        overlays.append(
            {
                "kind": "label",
                "x": cx,
                "y": cy,
                "text": f"#{region['id']} {region['area']}",
                "tone": "info",
            }
        )
    return overlays


# --------------------------------------------------------------------------- image-load

_IMAGE_LOAD_PARAMS = (
    ParamSpec(
        "source_mode",
        "图像来源模式",
        "enum",
        "image_folder",
        enum_values=("image_folder", "synthetic"),
        description="image_folder 读取目录图片；synthetic 运行时合成样本（明确标注 synthetic）。",
    ),
    ParamSpec(
        "source_path",
        "图像目录",
        "string",
        "",
        description="容器内路径、/data/images 下相对路径或 Windows 路径（经映射表）。",
    ),
    ParamSpec("source_loop", "循环读取", "boolean", True, description="读到最后一张后是否回到第一张。"),
    ParamSpec(
        "synthetic_sample",
        "合成样本类型",
        "enum",
        "ok",
        enum_values=("ok", "ng"),
        description="synthetic 模式下注入缺陷与否。",
    ),
    ParamSpec(
        "synthetic_kind",
        "合成样本工位",
        "enum",
        "weld",
        enum_values=("weld", "crown", "outer"),
        description="synthetic 模式下的样本工位。",
    ),
)


@register_operator(
    op_id="indusmind.image-load",
    contract_version=3,
    display_name="图像加载",
    description="从目录按文件名排序循环读取图像，或运行时合成样本图像。",
    params_schema=_IMAGE_LOAD_PARAMS,
    input_ports=(),
    output_ports=(PortSpec("image", "图像", ValueType.IMAGE, "读取到的图像"),),
    intermediate_ports=(PortSpec("source_info", "来源信息", ValueType.JSON, "本次读取的路径、来源类型与文件名"),),
)
def image_load(ctx: OperatorContext, inputs: dict[str, Any], params: dict[str, Any]) -> OperatorResult:
    mode = params.get("source_mode", "image_folder")
    if mode == "synthetic":
        kind = params.get("synthetic_kind", "weld")
        ng = params.get("synthetic_sample", "ok") == "ng"
        seed = ctx.services.cursors.next_index(f"synthetic:{ctx.node_id}", 1 << 30, True)
        image = synthetic.synthesize_runtime_image(kind, ng=ng, seed=seed)
        return OperatorResult(
            outputs={"image": normalize_image(image)},
            intermediates={
                "source_info": {
                    "origin": "synthetic",
                    "kind": kind,
                    "sample": "ng" if ng else "ok",
                    "seed": seed,
                    "note": "运行时合成图像，非真实采集",
                }
            },
        )

    recipe_path = str(params.get("source_path", ""))
    resolved = ctx.services.sources.resolve(ctx.node_id, recipe_path)
    path = resolved.get("path")
    origin = resolved.get("origin", "unresolved")
    note = resolved.get("note", "")
    if path is None:
        raise OperatorError("SOURCE_PATH_INVALID", f"无法解析图像目录：{note}", {"recipePath": recipe_path})
    directory = Path(path)
    if not directory.is_dir():
        raise OperatorError(
            "SOURCE_PATH_INVALID",
            f"图像目录不存在：{directory}",
            {"recipePath": recipe_path, "resolvedPath": str(directory), "origin": origin, "note": note},
        )

    files = sorted(
        (p for p in directory.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS),
        key=lambda p: p.name,
    )
    if not files:
        raise OperatorError(
            "SOURCE_EMPTY",
            f"目录中没有图像文件：{directory}",
            {"resolvedPath": str(directory), "extensions": list(IMAGE_EXTENSIONS)},
        )

    loop = bool(params.get("source_loop", True))
    cursor_key = f"source:{ctx.node_id}:{directory}"
    try:
        index = ctx.services.cursors.next_index(cursor_key, len(files), loop)
    except IndexError as exc:
        raise OperatorError(
            "SOURCE_EXHAUSTED",
            f"目录已读完且未开启循环：{directory}",
            {"resolvedPath": str(directory), "total": len(files)},
        ) from exc

    image = read_image_file(files[index])
    warnings: list[str] = []
    if origin in ("basename-fallback", "builtin-sample"):
        warnings.append(f"源路径已回退：{note}")
    return OperatorResult(
        outputs={"image": image},
        intermediates={
            "source_info": {
                "origin": origin,
                "resolvedPath": str(directory),
                "fileName": files[index].name,
                "index": index,
                "total": len(files),
                "recipePath": recipe_path,
                "note": note,
            }
        },
        warnings=warnings,
    )


# --------------------------------------------------------------------------- to-gray


@register_operator(
    op_id="indusmind.to-gray",
    contract_version=1,
    display_name="转灰度",
    description="BGR 转单通道灰度；已是单通道则透传并复制。",
    input_ports=(PortSpec("image", "图像", ValueType.IMAGE, "输入图像"),),
    output_ports=(PortSpec("image", "灰度图", ValueType.GRAY_IMAGE, "单通道灰度图"),),
    intermediate_ports=(PortSpec("channels", "通道数", ValueType.INTEGER, "输出图像通道数"),),
)
def to_gray(ctx: OperatorContext, inputs: dict[str, Any], params: dict[str, Any]) -> OperatorResult:
    image = require_image(inputs)
    if image.ndim == 2:
        out = image.copy()
    else:
        out = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    return OperatorResult(outputs={"image": out}, intermediates={"channels": 1})


# --------------------------------------------------------------------------- binarization

_BINARIZATION_PARAMS = (
    ParamSpec(
        "method",
        "二值化方法",
        "enum",
        "otsu",
        enum_values=("otsu", "adaptive", "manual"),
        description="otsu 自动阈值；adaptive 自适应均值；manual 使用 threshold 参数。",
    ),
    ParamSpec(
        "threshold",
        "阈值",
        "integer",
        32767,
        min=0,
        max=32767,
        description="manual 模式使用。<=255 按 8 位灰度；>255 按 0–32767 定点数换算为 8 位。",
    ),
    ParamSpec(
        "block_size",
        "自适应窗口",
        "integer",
        11,
        min=3,
        max=999,
        description="adaptive 模式的窗口大小，必须是 >=3 的奇数。",
    ),
    ParamSpec("offset", "自适应偏移", "float", 2.0, min=-255, max=255, description="adaptive 模式的常数偏移。"),
    ParamSpec("invert", "反相", "boolean", False, description="是否反转前景/背景。"),
)


@register_operator(
    op_id="indusmind.binarization",
    contract_version=2,
    display_name="二值化",
    description="灰度图二值化，支持 otsu / adaptive / manual 三种方法。",
    params_schema=_BINARIZATION_PARAMS,
    input_ports=(PortSpec("image", "图像", ValueType.GRAY_IMAGE, "输入灰度图或彩色图"),),
    output_ports=(PortSpec("image", "二值图", ValueType.IMAGE, "0/255 二值图"),),
    intermediate_ports=(
        PortSpec("threshold_8bit", "生效阈值", ValueType.NUMBER, "本次实际使用的 8 位阈值"),
        PortSpec("mask", "前景掩膜", ValueType.IMAGE, "与输出一致的掩膜图"),
    ),
)
def binarization(ctx: OperatorContext, inputs: dict[str, Any], params: dict[str, Any]) -> OperatorResult:
    image = require_image(inputs)
    gray = to_gray_array(image)
    method = params.get("method", "otsu")
    invert = bool(params.get("invert", False))
    flag = cv2.THRESH_BINARY_INV if invert else cv2.THRESH_BINARY

    if method == "otsu":
        used, binary = cv2.threshold(gray, 0, 255, flag | cv2.THRESH_OTSU)
        threshold_8bit = float(used)
    elif method == "adaptive":
        block_size = int(params.get("block_size", 11))
        if block_size < 3 or block_size % 2 == 0:
            raise OperatorError(
                "PARAM_INVALID",
                f"block_size 必须是 >=3 的奇数，当前为 {block_size}",
                {"param": "block_size", "value": block_size},
            )
        offset = float(params.get("offset", 2.0))
        binary = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, flag, block_size, offset)
        threshold_8bit = float("nan")
    elif method == "manual":
        threshold_8bit = float(resolve_threshold_8bit(int(params.get("threshold", 128))))
        _, binary = cv2.threshold(gray, threshold_8bit, 255, flag)
    else:  # pragma: no cover - enum 已约束
        raise OperatorError("PARAM_INVALID", f"未知的二值化方法：{method}", {"param": "method", "value": method})

    if not np.isfinite(threshold_8bit):
        threshold_8bit = -1.0
    return OperatorResult(
        outputs={"image": binary},
        intermediates={"threshold_8bit": threshold_8bit, "mask": binary},
    )


# --------------------------------------------------------------------------- connected-components

_CC_PARAMS = (
    ParamSpec("connectivity", "连通性", "enum", "8", enum_values=("4", "8"), description="4 或 8 连通。"),
    ParamSpec(
        "keep",
        "保留策略",
        "enum",
        "all",
        enum_values=("all", "largest"),
        description="all 保留全部通过面积过滤的区域；largest 只保留面积最大的一个。",
    ),
    ParamSpec("min_area", "最小面积", "integer", 0, min=0, max=4294967295, description="面积下限（含）。"),
    ParamSpec("max_area", "最大面积", "integer", 4294967295, min=0, max=4294967295, description="面积上限（含）。"),
)


@register_operator(
    op_id="indusmind.connected-components",
    contract_version=2,
    display_name="连通域分析",
    description="对二值图做连通域标记，按面积过滤并输出结构化区域列表与标注图。",
    params_schema=_CC_PARAMS,
    input_ports=(PortSpec("image", "二值图", ValueType.IMAGE, "二值化输出"),),
    output_ports=(
        PortSpec("image", "标注图", ValueType.IMAGE, "带区域框与质心的标注图"),
        PortSpec("regions", "区域列表", ValueType.REGIONS, "通过过滤的区域结构化列表"),
        PortSpec("region_count", "区域个数", ValueType.INTEGER, "通过过滤的区域个数"),
    ),
    intermediate_ports=(PortSpec("stats", "统计", ValueType.JSON, "原始连通域数量、被过滤数量与面积统计"),),
)
def connected_components(ctx: OperatorContext, inputs: dict[str, Any], params: dict[str, Any]) -> OperatorResult:
    image = require_image(inputs)
    binary = _binarize_foreground(image)
    connectivity = 8 if str(params.get("connectivity", "8")) == "8" else 4
    min_area = int(params.get("min_area", 0))
    max_area = int(params.get("max_area", 4294967295))
    keep = params.get("keep", "all")

    count, labels, stats, centroids = cv2.connectedComponentsWithStats(binary, connectivity=connectivity)
    candidates: list[int] = []
    dropped = 0
    for index in range(1, count):
        area = int(stats[index, cv2.CC_STAT_AREA])
        if min_area <= area <= max_area:
            candidates.append(index)
        else:
            dropped += 1

    if keep == "largest" and candidates:
        candidates = [max(candidates, key=lambda i: int(stats[i, cv2.CC_STAT_AREA]))]

    regions = [
        _region_from_component(index, labels, stats, centroids, with_contour=len(candidates) <= MAX_CONTOUR_REGIONS)
        for index in candidates
    ]
    annotated = _annotate(image, regions)
    return OperatorResult(
        outputs={"image": annotated, "regions": regions, "region_count": len(regions)},
        intermediates={
            "stats": {
                "totalComponents": max(count - 1, 0),
                "kept": len(regions),
                "dropped": dropped,
                "connectivity": connectivity,
                "minArea": min_area,
                "maxArea": max_area,
                "keep": keep,
            }
        },
    )


# --------------------------------------------------------------------------- select-shape

_SELECT_PARAMS = (
    ParamSpec(
        "feature",
        "筛选特征",
        "enum",
        "area",
        enum_values=("area", "width", "height", "bbox_area"),
        description="按哪个特征筛选。",
    ),
    ParamSpec("min", "下限", "float", 0.0, description="特征下限（含）。"),
    ParamSpec("max", "上限", "float", 1e12, description="特征上限（含）。"),
    ParamSpec("connectivity", "连通性", "string", "8", description="保留字段，与上游连通域一致。"),
    ParamSpec("color_seed", "颜色种子", "integer", 0, min=0, max=255, description="保留字段，用于标注配色。"),
)


def _feature_value(region: dict[str, Any], feature: str) -> float:
    if feature == "area":
        return float(region.get("area", 0))
    x, y, w, h = region.get("bbox", [0, 0, 0, 0])
    if feature == "width":
        return float(w)
    if feature == "height":
        return float(h)
    if feature == "bbox_area":
        return float(w) * float(h)
    raise OperatorError("PARAM_INVALID", f"未知筛选特征：{feature}", {"param": "feature", "value": feature})


@register_operator(
    op_id="indusmind.select-shape",
    contract_version=2,
    display_name="形状筛选",
    description="按特征上下限过滤输入区域列表。",
    params_schema=_SELECT_PARAMS,
    input_ports=(PortSpec("regions", "区域列表", ValueType.REGIONS, "上游区域列表"),),
    output_ports=(PortSpec("selected_regions", "筛选结果", ValueType.REGIONS, "通过筛选的区域列表"),),
    intermediate_ports=(
        PortSpec("selected_count", "选中个数", ValueType.INTEGER, "通过筛选的区域个数"),
        PortSpec("rejected_count", "剔除个数", ValueType.INTEGER, "被剔除的区域个数"),
    ),
)
def select_shape(ctx: OperatorContext, inputs: dict[str, Any], params: dict[str, Any]) -> OperatorResult:
    regions = require_regions(inputs)
    feature = params.get("feature", "area")
    low = float(params.get("min", 0.0))
    high = float(params.get("max", 1e12))
    selected: list[dict[str, Any]] = []
    for region in regions:
        value = _feature_value(region, feature)
        if low <= value <= high:
            selected.append(region)
    return OperatorResult(
        outputs={"selected_regions": selected},
        intermediates={"selected_count": len(selected), "rejected_count": len(regions) - len(selected)},
    )


# --------------------------------------------------------------------------- region-display

_DISPLAY_PARAMS = (
    ParamSpec("draw_contour", "绘制轮廓", "boolean", False),
    ParamSpec("draw_bounding_rect", "绘制外接矩形", "boolean", False),
    ParamSpec("draw_rotated_rect", "绘制最小外接矩形", "boolean", True),
    ParamSpec("draw_centroid", "绘制质心", "boolean", True),
    ParamSpec("draw_convex_hull", "绘制凸包", "boolean", False),
    ParamSpec("draw_fit_ellipse", "绘制拟合椭圆", "boolean", False),
    ParamSpec("draw_min_circle", "绘制最小外接圆", "boolean", False),
    ParamSpec("feature", "标签特征", "enum", "area", enum_values=("area", "id", "none")),
    ParamSpec("font_size", "字号", "float", 80.0, min=1, max=1000),
    ParamSpec("opacity", "不透明度", "float", 1.0, min=0, max=1),
    ParamSpec("text_anchor", "标签锚点", "enum", "centroid", enum_values=("centroid", "bbox", "none")),
    ParamSpec("text_color", "标签颜色", "string", "0,255,0", description="B,G,R 逗号分隔。"),
    ParamSpec("text_x", "标签偏移 X", "float", 0.0),
    ParamSpec("text_y", "标签偏移 Y", "float", 0.0),
)


@register_operator(
    op_id="indusmind.region-display",
    contract_version=1,
    display_name="区域显示",
    description="在输入图像上按参数绘制区域轮廓/矩形/质心/标签，输出叠加图与区域个数。",
    params_schema=_DISPLAY_PARAMS,
    input_ports=(
        PortSpec("image", "底图", ValueType.IMAGE, "叠加用的底图"),
        PortSpec("regions", "区域列表", ValueType.REGIONS, "要绘制的区域"),
    ),
    output_ports=(
        PortSpec("image", "叠加图", ValueType.IMAGE, "绘制后的图像"),
        PortSpec("region_count", "区域个数", ValueType.INTEGER, "绘制的区域个数"),
        PortSpec("regions", "区域列表", ValueType.REGIONS, "透传的区域列表，供表格卡片绑定"),
    ),
    intermediate_ports=(PortSpec("overlays", "叠加图元", ValueType.JSON, "供前端叠加显示的图元数组"),),
)
def region_display(ctx: OperatorContext, inputs: dict[str, Any], params: dict[str, Any]) -> OperatorResult:
    image = require_image(inputs, "image")
    regions = inputs.get("regions") or []
    if not isinstance(regions, list):
        raise OperatorError("INPUT_TYPE_INVALID", "输入端口 regions 不是区域列表", {"port": "regions"})

    canvas = to_bgr(image).copy()
    text_color = _parse_color(params.get("text_color", "0,255,0"), (0, 255, 0))
    font_scale = max(0.4, min(3.0, float(params.get("font_size", 80.0)) / 40.0))
    thickness = max(1, int(round(font_scale * 1.5)))
    anchor = params.get("text_anchor", "centroid")
    feature = params.get("feature", "area")
    offset_x = float(params.get("text_x", 0.0))
    offset_y = float(params.get("text_y", 0.0))

    for i, region in enumerate(regions):
        color = _palette(i)
        x, y, w, h = region["bbox"]
        if params.get("draw_bounding_rect"):
            cv2.rectangle(canvas, (x, y), (x + w, y + h), color, thickness)
        if params.get("draw_rotated_rect") and region.get("rect"):
            rect = region["rect"]
            box = cv2.boxPoints(((rect["cx"], rect["cy"]), (rect["w"], rect["h"]), rect["angle"]))
            cv2.polylines(canvas, [box.astype(np.int32)], True, color, thickness)
        if params.get("draw_contour") and region.get("polygon"):
            points = np.array(region["polygon"], dtype=np.int32)
            cv2.polylines(canvas, [points], True, color, thickness)
        if params.get("draw_convex_hull") and region.get("polygon"):
            points = np.array(region["polygon"], dtype=np.int32)
            hull = cv2.convexHull(points)
            cv2.polylines(canvas, [hull], True, color, thickness)
        if params.get("draw_fit_ellipse") and region.get("polygon") and len(region["polygon"]) >= 5:
            points = np.array(region["polygon"], dtype=np.int32)
            try:
                cv2.ellipse(canvas, cv2.fitEllipse(points), color, thickness)
            except cv2.error:  # pragma: no cover - 退化轮廓
                pass
        if params.get("draw_min_circle") and region.get("polygon"):
            points = np.array(region["polygon"], dtype=np.int32)
            (mcx, mcy), radius = cv2.minEnclosingCircle(points)
            cv2.circle(canvas, (int(mcx), int(mcy)), int(radius), color, thickness)
        if params.get("draw_centroid"):
            cx, cy = region["centroid"]
            cv2.circle(canvas, (int(cx), int(cy)), max(3, thickness + 2), color, -1)

        if anchor != "none" and feature != "none":
            label = f"#{region['id']}" if feature == "id" else f"{region['area']}"
            if anchor == "centroid":
                tx, ty = region["centroid"]
            else:
                tx, ty = float(x), float(y)
            cv2.putText(
                canvas,
                label,
                (int(tx + offset_x), int(ty + offset_y)),
                cv2.FONT_HERSHEY_SIMPLEX,
                font_scale,
                text_color,
                thickness,
                cv2.LINE_AA,
            )

    return OperatorResult(
        outputs={"image": canvas, "region_count": len(regions), "regions": regions},
        intermediates={"overlays": build_overlays(regions)},
    )
