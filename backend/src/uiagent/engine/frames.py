from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from uuid import uuid4

import cv2
import numpy as np

from ..values import ImageValue


@dataclass(frozen=True, slots=True)
class Frame:
    frame_id: str
    image: np.ndarray
    preview: bool = False
    source: str = "synthetic"
    flow_id: str | None = None

    @property
    def bytes_size(self) -> int:
        return int(self.image.nbytes)


class FrameStore:
    MAX_FRAME_BYTES = 64 * 1024 * 1024
    MAX_TOTAL_BYTES = 256 * 1024 * 1024

    def __init__(self, image_rows: int = 10) -> None:
        self.capacity = max(image_rows + 2, 12)
        self._frames: deque[Frame] = deque()
        self._source: dict[str, Frame] = {}
        self._step_frames: dict[str, Frame] = {}
        self._refs: dict[str, int] = {}
        self._retained_frames: dict[str, Frame] = {}
        self._evicted: set[str] = set()
        self._total_bytes = 0

    def _check(self, image: np.ndarray) -> None:
        if int(image.nbytes) > self.MAX_FRAME_BYTES:
            raise ValueError("frame exceeds 64 MiB")

    def pin_source(self, image: np.ndarray | ImageValue, flow_id: str = "default", source: str = "synthetic") -> Frame:
        if isinstance(image, ImageValue):
            source = image.source
            image = image.image
        self._check(image)
        old = self._source.get(flow_id)
        frame = Frame(str(uuid4()), image.copy(), False, source, flow_id)
        old_bytes_to_release = 0
        if old is not None and not self._refs.get(old.frame_id, 0):
            old_bytes_to_release = old.bytes_size
        needed = max(0, self._total_bytes - old_bytes_to_release + frame.bytes_size - self.MAX_TOTAL_BYTES)
        evictions = self._select_evictions(needed, 0)
        if self._evictable_bytes(evictions) < needed:
            raise ValueError("frame store capacity is full")
        self._apply_evictions(evictions)
        if old is not None:
            if self._refs.get(old.frame_id, 0):
                self._retained_frames[old.frame_id] = old
            else:
                self._total_bytes -= old.bytes_size
                self._mark_evicted(old.frame_id)
        self._source[flow_id] = frame
        self._total_bytes += frame.bytes_size
        return frame

    def pinned_source(self, flow_id: str) -> Frame | None:
        return self._source.get(flow_id)

    def add(self, image: np.ndarray | ImageValue, preview: bool = False, source: str = "synthetic", flow_id: str | None = None) -> Frame:
        if isinstance(image, ImageValue):
            source = image.source
            image = image.image
        self._check(image)
        frame = Frame(str(uuid4()), image.copy(), preview, source, flow_id)
        needed_bytes = max(0, self._total_bytes + frame.bytes_size - self.MAX_TOTAL_BYTES)
        needed_frames = max(0, len(self._frames) + 1 - self.capacity)
        evictions = self._select_evictions(needed_bytes, needed_frames)
        if self._evictable_bytes(evictions) < needed_bytes:
            raise ValueError("frame store capacity is full")
        if len(self._frames) - len(evictions) >= self.capacity:
            raise ValueError("frame store capacity is full")
        self._apply_evictions(evictions)
        self._frames.append(frame)
        self._total_bytes += frame.bytes_size
        return frame

    def add_step(self, image: np.ndarray | ImageValue, source: str = "synthetic", flow_id: str | None = None) -> Frame:
        """Short-lived intermediate operator frame for SingleStep mode only."""
        if isinstance(image, ImageValue):
            source = image.source
            image = image.image
        self._check(image)
        frame = Frame(str(uuid4()), image.copy(), False, source, flow_id)
        needed_bytes = max(0, self._total_bytes + frame.bytes_size - self.MAX_TOTAL_BYTES)
        evictions = self._select_evictions(needed_bytes, 0)
        if self._evictable_bytes(evictions) < needed_bytes:
            raise ValueError("frame store capacity is full")
        self._apply_evictions(evictions)
        self._step_frames[frame.frame_id] = frame
        self._total_bytes += frame.bytes_size
        return frame

    def release_step(self, frame_id: str) -> None:
        frame = self._step_frames.pop(frame_id, None)
        if frame is not None:
            self._total_bytes = max(0, self._total_bytes - frame.bytes_size)
            self._mark_evicted(frame_id)

    def remove(self, frame_id: str) -> bool:
        """Remove an unreferenced frame, returning false when it is retained."""
        if self._refs.get(frame_id, 0):
            return False
        for frame in tuple(self._frames):
            if frame.frame_id == frame_id:
                self._frames.remove(frame)
                self._total_bytes = max(0, self._total_bytes - frame.bytes_size)
                self._mark_evicted(frame_id)
                return True
        return False

    def retain(self, frame_id: str) -> None:
        self._refs[frame_id] = self._refs.get(frame_id, 0) + 1

    def release(self, frame_id: str) -> None:
        if frame_id in self._refs:
            self._refs[frame_id] = max(0, self._refs[frame_id] - 1)
            if self._refs[frame_id] == 0:
                self._refs.pop(frame_id)
                retained = self._retained_frames.pop(frame_id, None)
                if retained is not None:
                    self._total_bytes = max(0, self._total_bytes - retained.bytes_size)
                    self._mark_evicted(frame_id)
        if frame_id in self._step_frames and not self._refs.get(frame_id, 0):
            self.release_step(frame_id)

    def _select_evictions(self, required_bytes: int, required_frames: int) -> list[Frame]:
        if required_bytes <= 0 and required_frames <= 0:
            return []
        selected: list[Frame] = []
        selected_bytes = 0
        for candidate in self._frames:
            if self._refs.get(candidate.frame_id, 0):
                continue
            selected.append(candidate)
            selected_bytes += candidate.bytes_size
            if selected_bytes >= required_bytes and len(selected) >= required_frames:
                break
        if selected_bytes < required_bytes or len(selected) < required_frames:
            return []
        return selected

    @staticmethod
    def _evictable_bytes(frames: list[Frame]) -> int:
        return sum(frame.bytes_size for frame in frames)

    def _apply_evictions(self, frames: list[Frame]) -> None:
        for candidate in frames:
            self._frames.remove(candidate)
            self._total_bytes = max(0, self._total_bytes - candidate.bytes_size)
            self._mark_evicted(candidate.frame_id)

    def _mark_evicted(self, frame_id: str) -> None:
        self._evicted.add(frame_id)
        if len(self._evicted) > 4096:
            self._evicted.pop()

    def has(self, frame_id: str) -> bool:
        if frame_id in self._step_frames or frame_id in self._retained_frames:
            return True
        if any(frame.frame_id == frame_id for frame in self._source.values()):
            return True
        return any(frame.frame_id == frame_id for frame in self._frames)

    def get(self, frame_id: str, flow_id: str | None = None) -> Frame:
        if flow_id and self._source.get(flow_id) and self._source[flow_id].frame_id == frame_id:
            return self._source[flow_id]
        for frame in self._source.values():
            if frame.frame_id == frame_id:
                return frame
        step_frame = self._step_frames.get(frame_id)
        if step_frame is not None:
            return step_frame
        retained = self._retained_frames.get(frame_id)
        if retained is not None:
            return retained
        for frame in self._frames:
            if frame.frame_id == frame_id:
                return frame
        if frame_id in self._evicted:
            raise KeyError("FRAME_EVICTED")
        raise KeyError(frame_id)

    def encode(self, frame_id: str, extension: str = ".jpg") -> bytes:
        frame = self.get(frame_id)
        ok, encoded = cv2.imencode(extension, frame.image)
        if not ok:
            raise ValueError("frame encoding failed")
        return encoded.tobytes()

    @property
    def display_count(self) -> int:
        return len(self._frames)

    @property
    def step_count(self) -> int:
        return len(self._step_frames)

    def __len__(self) -> int:
        return len(self._frames) + len(self._source) + len(self._step_frames)
