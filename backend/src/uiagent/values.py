from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal
from uuid import uuid4

import numpy as np

ValueTag = Literal["integer", "number", "boolean", "string", "image", "regions", "overlay", "object", "array", "null"]


@dataclass(frozen=True, slots=True)
class Region:
    label: int
    area: int
    bbox: tuple[int, int, int, int]
    centroid: tuple[float, float]
    contour: tuple[tuple[int, int], ...] = ()

    @property
    def label_id(self) -> int:
        return self.label


@dataclass(frozen=True, slots=True)
class RegionSet:
    regions: tuple[Region, ...]
    shape: tuple[int, int]
    connectivity: int = 8

    def __len__(self) -> int:
        return len(self.regions)


@dataclass(frozen=True, slots=True)
class ImageValue:
    image: np.ndarray
    frame_id: str = field(default_factory=lambda: str(uuid4()))
    source: str = "synthetic"
    regions: RegionSet | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.image, np.ndarray) or self.image.ndim not in (2, 3):
            raise TypeError("image must be a 2-D or 3-D ndarray")
        if self.image.dtype not in (np.uint8, np.uint16):
            raise TypeError("image dtype must be uint8 or uint16")
        channels = 1 if self.image.ndim == 2 else int(self.image.shape[2])
        if channels not in (1, 3, 4):
            raise ValueError("image channels must be 1, 3 or 4")

    @property
    def width(self) -> int:
        return int(self.image.shape[1])

    @property
    def height(self) -> int:
        return int(self.image.shape[0])

    @property
    def channels(self) -> int:
        return 1 if self.image.ndim == 2 else int(self.image.shape[2])

    @property
    def color_space(self) -> str:
        return {1: "GRAY", 3: "BGR", 4: "BGRA"}[self.channels]

    def descriptor(self) -> dict[str, object]:
        return {"frameId": self.frame_id, "width": self.width, "height": self.height, "channels": self.channels, "dtype": str(self.image.dtype), "colorSpace": self.color_space, "source": self.source}


PortPayload = bool | int | float | str | ImageValue | RegionSet | np.ndarray | dict[str, object] | list[object] | tuple[object, ...] | None


@dataclass(frozen=True, slots=True)
class PortValue:
    tag: ValueTag
    value: PortPayload

    @classmethod
    def of(cls, value: object) -> PortValue:
        if isinstance(value, PortValue):
            return value
        if isinstance(value, bool):
            return cls("boolean", value)
        if isinstance(value, int):
            return cls("integer", value)
        if isinstance(value, float):
            return cls("number", value)
        if isinstance(value, str):
            return cls("string", value)
        if isinstance(value, RegionSet):
            return cls("regions", value)
        if isinstance(value, ImageValue):
            return cls("image", value)
        if isinstance(value, np.ndarray):
            return cls("image", ImageValue(value))
        if value is None:
            return cls("null", None)
        if isinstance(value, (list, tuple)):
            return cls("array", value)
        if isinstance(value, Mapping):
            normalized = dict(value)
            return cls("overlay" if normalized.get("kind") else "object", normalized)
        raise TypeError(f"unsupported port value {type(value).__name__}")

    def require(self, *tags: ValueTag) -> PortPayload:
        if self.tag not in tags:
            raise TypeError(f"expected {tags}, got {self.tag}")
        return self.value
