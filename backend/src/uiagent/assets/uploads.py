from __future__ import annotations

import cv2
import numpy as np

from .security import MAX_PIXELS, validate_image_bytes


def decode_upload(data: bytes) -> np.ndarray:
    validate_image_bytes(data)
    array = np.frombuffer(data, dtype=np.uint8)
    try:
        image = cv2.imdecode(array, cv2.IMREAD_UNCHANGED)
    except cv2.error as exc:
        raise ValueError("image decode failed") from exc
    if image is None or image.ndim not in (2, 3):
        raise ValueError("image decode failed")
    channels = 1 if image.ndim == 2 else int(image.shape[2])
    if channels > 4:
        raise ValueError("image has more than four channels")
    if image.shape[0] * image.shape[1] > MAX_PIXELS:
        raise ValueError("image exceeds 16 Mpx limit")
    if image.dtype not in (np.uint8, np.uint16):
        raise ValueError("unsupported image depth")
    return image
