from __future__ import annotations

import hashlib
import math
from collections.abc import Callable, Mapping
from time import perf_counter

import numpy as np
from pydantic import BaseModel, ConfigDict

from ...state import OperatorResult, RunContext
from ...values import ImageValue, PortValue


def _raw(value: object) -> object:
    if isinstance(value, PortValue):
        return _raw(value.value)
    if isinstance(value, ImageValue):
        return value.image
    return value


def _as_image(value: object) -> np.ndarray:
    image = _raw(value)
    if not isinstance(image, np.ndarray) or image.ndim not in (2, 3):
        raise TypeError("image required")
    if image.dtype not in (np.uint8, np.uint16):
        raise TypeError("image dtype must be uint8 or uint16")
    if image.ndim == 3 and image.shape[2] not in (1, 3, 4):
        raise ValueError("unsupported image channels")
    return image


def _finite(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise TypeError(f"{name} must be numeric")
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be numeric") from exc
    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite")
    return result


def _integer(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise TypeError(f"{name} must be an integer")
    if isinstance(value, str) and not value.strip().lstrip("+-").isdigit():
        raise ValueError(f"{name} must be an integer")
    return int(value)


def _round_half_up(value: float) -> int:
    return math.floor(value + 0.5)


def _bool_param(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"{name} must be boolean")
    return value


class OperatorParameters(BaseModel):
    model_config = ConfigDict(extra="allow")


class BaseOperator:
    operator_id = ""
    contract_version = 1

    def execute(self, inputs: Mapping[str, PortValue], parameters: BaseModel, ctx: RunContext) -> OperatorResult:
        params = parameters.model_dump()
        result = self.run(inputs, params, ctx)
        result.outputs = {key: PortValue.of(value) for key, value in result.outputs.items()}
        if not result.frames:
            result.frames = tuple(
                value.value
                for value in result.outputs.values()
                if isinstance(value, PortValue) and isinstance(value.value, ImageValue)
            )
        overlay_output = result.outputs.get("overlays")
        if not result.overlays and isinstance(overlay_output, PortValue) and isinstance(overlay_output.value, (list, tuple)):
            result.overlays = tuple(item for item in overlay_output.value if isinstance(item, Mapping))
        if not result.metrics:
            result.metrics = {
                key: float(value.value)
                for key, value in result.outputs.items()
                if isinstance(value, PortValue)
                and isinstance(value.value, (int, float))
                and not isinstance(value.value, bool)
            }
        return result

    def run(self, inputs: Mapping[str, PortValue], params: Mapping[str, object], context: RunContext) -> OperatorResult:
        raise NotImplementedError

    def _call(self, fn: Callable[[], tuple[dict[str, object], tuple[dict[str, object], ...], tuple[dict[str, object], ...]] | dict[str, object]]) -> OperatorResult:
        started = perf_counter()
        try:
            value = fn()
            if isinstance(value, tuple):
                outputs, effects, diagnostics = value
            else:
                outputs, effects, diagnostics = value, (), ()
            result = OperatorResult.ok(outputs, effects, diagnostics=diagnostics)
        except Exception as exc:
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            result = OperatorResult.fail(str(exc), code=getattr(exc, "code", None))
        result.elapsed_ms = (perf_counter() - started) * 1000
        return result


def synthetic_image(mode: str = "ok", seed: object = 20261223, sample_index: int = 0, variant: str | None = None) -> np.ndarray:
    """Generate the deterministic 1024x1024 fixtures used by the M1 chain."""
    text = f"{mode} {seed} {sample_index} {variant or ''}".lower()
    image = np.full((1024, 1024), 32, dtype=np.uint8)
    if any(token in text for token in ("ng", "defect", "bad")):
        if "crown" in text or "皇冠" in text:
            size = 450
        elif "outer" in text or "cylindrical" in text or "外圆" in text:
            size = 100
        else:
            size = 220
        # Stable, station-specific placement, away from every image boundary.
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        margin = 64
        x = margin + int.from_bytes(digest[:2], "big") % (1024 - size - 2 * margin)
        y = margin + int.from_bytes(digest[2:4], "big") % (1024 - size - 2 * margin)
        image[y : y + size, x : x + size] = 240
    return image


