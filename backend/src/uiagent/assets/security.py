from __future__ import annotations

import re
import struct
from collections.abc import Iterable, Mapping
from pathlib import Path

MAX_PIXELS = 16_777_216
MAX_BYTES = 20 * 1024 * 1024


def _normalise_text(path: str) -> str:
    if "\x00" in path:
        raise PermissionError("NUL is not allowed in a path")
    path = path.replace("\\", "/")
    if path.startswith(("//", "/?/", "\\\\")) or re.match(r"^/[?\\.]?/", path):
        raise PermissionError("UNC and device paths are not allowed")
    parts = path.split("/")
    if any(part == ".." for part in parts):
        raise PermissionError("parent traversal is not allowed")
    return "/".join(parts)


class PathMapper:
    """Resolve only approved roots, with deterministic Windows path handling."""

    def __init__(self, roots: list[str | Path] | Mapping[str | Path, str | Path]) -> None:
        if not roots:
            raise ValueError("at least one approved root is required")
        self._mappings: list[tuple[str, Path]] = []
        items: Iterable[tuple[str | Path, str | Path]]
        if isinstance(roots, Mapping):
            items = roots.items()
        else:
            items = ((str(root), root) for root in roots)
        for source, target in items:
            source_text = _normalise_text(str(source)).rstrip("/").casefold()
            target_path = Path(target).resolve()
            self._mappings.append((source_text, target_path))
        self._mappings.sort(key=lambda item: len(item[0]), reverse=True)

    @property
    def roots(self) -> tuple[Path, ...]:
        return tuple(target for _, target in self._mappings)

    def resolve(self, path: str | Path) -> Path:
        text = _normalise_text(str(path))
        folded = text.casefold()
        for prefix, root in self._mappings:
            if folded == prefix or folded.startswith(prefix + "/"):
                suffix = text[len(prefix) :].lstrip("/") if text.casefold().startswith(prefix) else ""
                candidate = root / suffix
                break
        else:
            candidate = Path(text)
            if not candidate.is_absolute():
                if len(self._mappings) != 1:
                    raise PermissionError("path is not under an approved prefix")
                candidate = self._mappings[0][1] / candidate
        resolved = candidate.resolve()
        if not any(resolved == root or root in resolved.parents for root in self.roots):
            raise PermissionError("path escapes approved root")
        return resolved


def _jpeg_size(data: bytes) -> tuple[int, int]:
    index = 2
    sof = set(range(0xC0, 0xC4)) | set(range(0xC5, 0xC8)) | set(range(0xC9, 0xCC)) | set(range(0xCD, 0xD0))
    while index < len(data):
        while index < len(data) and data[index] != 0xFF:
            index += 1
        while index < len(data) and data[index] == 0xFF:
            index += 1
        if index >= len(data):
            break
        marker = data[index]
        index += 1
        if marker in (0xD8, 0xD9):
            continue
        if index + 2 > len(data):
            raise ValueError("truncated JPEG segment")
        length = int.from_bytes(data[index : index + 2], "big")
        if length < 2 or index + length > len(data):
            raise ValueError("invalid JPEG segment length")
        if marker in sof and length >= 7:
            height = int.from_bytes(data[index + 3 : index + 5], "big")
            width = int.from_bytes(data[index + 5 : index + 7], "big")
            return width, height
        index += length
    raise ValueError("JPEG dimensions not found")


def _webp_size(data: bytes) -> tuple[int, int]:
    if len(data) < 16 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise ValueError("invalid WebP header")
    chunk = data[12:16]
    if chunk == b"VP8X":
        if len(data) < 30:
            raise ValueError("truncated VP8X header")
        return 1 + int.from_bytes(data[24:27], "little"), 1 + int.from_bytes(data[27:30], "little")
    if chunk == b"VP8L":
        if len(data) < 25 or data[20] != 0x2F:
            raise ValueError("truncated VP8L header")
        bits = int.from_bytes(data[21:25], "little")
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    if chunk == b"VP8 ":
        if len(data) < 30 or data[23:26] != b"\x9d\x01\x2a":
            raise ValueError("truncated VP8 header")
        return int.from_bytes(data[26:28], "little") & 0x3FFF, int.from_bytes(data[28:30], "little") & 0x3FFF
    raise ValueError("unsupported WebP chunk")


def inspect_image_header(data: bytes) -> tuple[int, int, str]:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        if len(data) < 24 or data[12:16] != b"IHDR":
            raise ValueError("truncated PNG header")
        return struct.unpack(">II", data[16:24]) + ("PNG",)
    if data.startswith(b"\xff\xd8"):
        width, height = _jpeg_size(data)
        return width, height, "JPEG"
    if data.startswith(b"BM"):
        if len(data) < 26:
            raise ValueError("truncated BMP header")
        width = int.from_bytes(data[18:22], "little", signed=True)
        height = abs(int.from_bytes(data[22:26], "little", signed=True))
        return width, height, "BMP"
    if data.startswith((b"II*\x00", b"MM\x00*")):
        if len(data) < 8:
            raise ValueError("truncated TIFF header")
        endian = "<" if data[:2] == b"II" else ">"
        offset = struct.unpack(endian + "I", data[4:8])[0]
        if offset + 2 > len(data):
            raise ValueError("truncated TIFF IFD")
        count = min(struct.unpack(endian + "H", data[offset : offset + 2])[0], 128)
        width = height = 0
        for index in range(count):
            position = offset + 2 + index * 12
            if position + 12 > len(data):
                raise ValueError("truncated TIFF entry")
            tag, kind, number = struct.unpack(endian + "HHI", data[position : position + 8])
            raw = data[position + 8 : position + 12]
            if number != 1:
                continue
            if kind == 3:
                value = struct.unpack(endian + "H", raw[:2])[0]
            elif kind == 4:
                value = struct.unpack(endian + "I", raw)[0]
            else:
                continue
            if tag == 256:
                width = value
            elif tag == 257:
                height = value
        if width and height:
            return width, height, "TIFF"
        raise ValueError("TIFF dimensions not found")
    if data.startswith(b"RIFF"):
        width, height = _webp_size(data)
        return width, height, "WebP"
    raise ValueError("unsupported or incomplete image header")


def validate_image_bytes(data: bytes) -> tuple[int, int, str]:
    if len(data) > MAX_BYTES:
        raise ValueError("image exceeds 20 MiB byte limit")
    width, height, image_format = inspect_image_header(data)
    if width <= 0 or height <= 0 or width * height > MAX_PIXELS:
        raise ValueError("image exceeds 16 Mpx limit")
    return width, height, image_format
