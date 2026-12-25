import re
from collections.abc import Mapping
from pathlib import Path

import cv2
import numpy as np

from ...assets.security import PathMapper
from ...assets.uploads import decode_upload
from ...state import OperatorResult, RunContext
from ...values import ImageValue, PortValue
from ._base import (
    BaseOperator,
    _as_image,
    _bool_param,
    _finite,
    _integer,
    _round_half_up,
    synthetic_image,
)


class SourceExhaustedError(RuntimeError):
    code = "SOURCE_EXHAUSTED"


class PreviewAssetRequiredError(RuntimeError):
    code = "PREVIEW_ASSET_REQUIRED"


class ImageLoadOperator(BaseOperator):
    operator_id, contract_version = "indusmind.image-load", 3

    def run(self, inputs: Mapping[str, PortValue], params: Mapping[str, object], context: RunContext) -> OperatorResult:
        def work() -> dict[str, object]:
            if context.preview:
                preview_source = context.payload.get("preview_source_image")
                if preview_source is not None:
                    if isinstance(preview_source, ImageValue):
                        return {"image": ImageValue(preview_source.image.copy(), source=preview_source.source), "source": preview_source.source, "sourceFrameId": str(context.run_id)}
                    return {"image": _as_image(preview_source).copy(), "source": "provided", "sourceFrameId": str(context.run_id)}
            source = inputs.get("image", inputs.get("source"))
            if source is not None:
                image = _as_image(source).copy()
                return {"image": image, "source": "provided", "sourceFrameId": str(context.run_id)}
            path_text = str(params.get("source_path", ""))
            source_mode = str(params.get("source_mode", "image_folder"))
            if source_mode not in {"image_folder", "image_file", "synthetic", "synthetic-only"}:
                raise ValueError("unsupported source_mode")
            fallback = str(params.get("fallback", "when-missing"))
            if fallback not in {"off", "when-missing"}:
                raise ValueError("unsupported image fallback")
            mapper = context.payload.get("path_mapper")
            if source_mode in {"image_folder", "image_file"} and path_text and not isinstance(mapper, PathMapper) and fallback == "off":
                if context.preview:
                    raise PreviewAssetRequiredError("preview asset is required when fallback is off")
                raise ValueError("PATH_MAPPER_REQUIRED")
            if source_mode in {"image_folder", "image_file"} and path_text and isinstance(mapper, PathMapper):
                path = mapper.resolve(path_text)
                candidates = path.iterdir() if source_mode == "image_folder" and path.is_dir() else [path]
                files: list[Path] = []
                for item in candidates:
                    if item.suffix.lower() not in {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"}:
                        continue
                    resolved_item = mapper.resolve(item)
                    if resolved_item.is_file():
                        files.append(resolved_item)
                files.sort(
                    key=lambda item: tuple((0, int(part)) if part.isdigit() else (1, part.casefold()) for part in re.split(r"(\d+)", item.name)),
                )
                if files:
                    if context.preview:
                        cursor = 0
                        data = files[cursor].read_bytes()
                        image = decode_upload(data)
                        return {"image": image, "source": "mount", "sourceFrameId": str(context.run_id), "filename": files[cursor].name}
                    cursor_state = context.payload.get("image_cursor_state")
                    cursor_default = context.payload.get("image_cursor", 0)
                    cursor_value = cursor_state.get("value", cursor_default) if isinstance(cursor_state, dict) else cursor_default
                    cursor = _integer(cursor_value, "image_cursor")
                    source_loop = _bool_param(params.get("source_loop", True), "source_loop")
                    if cursor < 0:
                        raise ValueError("image_cursor must be non-negative")
                    if cursor >= len(files):
                        if not source_loop:
                            raise SourceExhaustedError("image source is exhausted")
                        cursor = 0
                    data = files[cursor].read_bytes()
                    image = decode_upload(data)
                    if isinstance(cursor_state, dict):
                        cursor_state["value"] = cursor + 1 if not source_loop else (cursor + 1) % len(files)
                    return {"image": image, "source": "mount", "sourceFrameId": str(context.run_id), "filename": files[cursor].name}
                if fallback == "off":
                    if context.preview:
                        raise PreviewAssetRequiredError("preview asset is required when image source is empty")
                    raise SourceExhaustedError("image source is empty")
            mode = f"{context.payload.get('flow_name', '')} {params.get('variant', params.get('source_mode', 'ok'))}"
            image = synthetic_image(mode, f"20261223:{context.flow_id}", _integer(context.payload.get("sample_index", 0), "sample_index"), str(context.payload.get("variant", "")))
            return {"image": image, "source": "synthetic", "sourceFrameId": str(context.run_id)}

        return self._call(work)


class ToGrayOperator(BaseOperator):
    operator_id, contract_version = "indusmind.to-gray", 1

    def run(self, inputs: Mapping[str, PortValue], params: Mapping[str, object], context: RunContext) -> OperatorResult:
        def work() -> dict[str, object]:
            image = _as_image(inputs.get("image"))
            if image.ndim == 2 or image.shape[2] == 1:
                return {"image": image.copy()}
            code = cv2.COLOR_BGR2GRAY if image.shape[2] == 3 else cv2.COLOR_BGRA2GRAY
            return {"image": cv2.cvtColor(image, code)}

        return self._call(work)


class BinarizationOperator(BaseOperator):
    operator_id, contract_version = "indusmind.binarization", 2

    def run(self, inputs: Mapping[str, PortValue], params: Mapping[str, object], context: RunContext) -> OperatorResult:
        def work() -> dict[str, object]:
            image = _as_image(inputs.get("image"))
            if image.ndim != 2:
                raise ValueError("binarization requires a single-channel image")
            method = str(params.get("method", "otsu"))
            if method not in {"fixed", "otsu", "adaptive_mean", "adaptive_gaussian"}:
                raise ValueError("unknown binarization method")
            threshold = _finite(params.get("threshold", 128), "threshold")
            if not 0 <= threshold <= 65535:
                raise ValueError("threshold out of range")
            invert = _bool_param(params.get("invert", False), "invert")
            threshold_scale = "uint16" if image.dtype == np.uint16 else "uint8"
            used: float = threshold
            if method == "fixed":
                if image.dtype == np.uint8:
                    actual = _round_half_up(threshold * 255 / 65535) if threshold > 255 else _round_half_up(threshold)
                    actual = min(255, max(0, actual))
                else:
                    actual = _round_half_up(threshold * 65535 / 255) if threshold <= 255 else _round_half_up(threshold)
                    actual = min(65535, max(0, actual))
                _, output = cv2.threshold(image, actual, 255, cv2.THRESH_BINARY)
                used = actual
            elif method == "otsu":
                if int(image.min()) == int(image.max()):
                    used = int(image.flat[0])
                    output = np.zeros(image.shape, dtype=np.uint8)
                else:
                    used, output = cv2.threshold(image, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
                    output = output.astype(np.uint8, copy=False)
            else:
                block_size = _integer(params.get("block_size", 11), "block_size")
                offset = _finite(params.get("offset", 2), "offset")
                if block_size < 3 or block_size > 255 or block_size % 2 == 0:
                    raise ValueError("block_size must be odd and in 3..255")
                if not -255 <= offset <= 255:
                    raise ValueError("offset out of range")
                source = image if image.dtype == np.uint8 else ((image.astype(np.float64) * 255 / 65535).round()).astype(np.uint8)
                adaptive = cv2.ADAPTIVE_THRESH_MEAN_C if method == "adaptive_mean" else cv2.ADAPTIVE_THRESH_GAUSSIAN_C
                output = cv2.adaptiveThreshold(source, 255, adaptive, cv2.THRESH_BINARY, block_size, offset)
                used = threshold
                threshold_scale = "uint8"
            if invert:
                output = cv2.bitwise_not(output)
            return {"image": output.astype(np.uint8, copy=False), "threshold_used": float(used), "threshold_scale": threshold_scale}

        return self._call(work)


