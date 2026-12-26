"""Shared soft-edged blue tint for spoken and hovered words."""

from functools import lru_cache

import numpy as np
from PySide6.QtCore import QRectF
from PySide6.QtGui import QImage, QPainter


@lru_cache(maxsize=128)
def _tint(width: int, height: int, hover: bool) -> QImage:
    # Distance from a rounded rectangle's edge. Fade inward with smoothstep
    # so even a long word has an even center and feathered corners.
    radius = min(width * 0.5, height * 0.31)
    feather = min(radius, height * 0.18)
    x = np.abs(np.arange(width, dtype=np.float32) + 0.5 - width / 2) - width / 2 + radius
    y = np.abs(np.arange(height, dtype=np.float32) + 0.5 - height / 2) - height / 2 + radius
    distance = np.hypot(np.maximum(x, 0), np.maximum(y[:, None], 0))
    t = np.clip((radius - distance) / feather, 0, 1)
    rgba = np.empty((height, width, 4), dtype=np.uint8)
    rgba[:, :, :3] = (28, 148, 255)
    rgba[:, :, 3] = (54 if hover else 92) * t * t * (3 - 2 * t)
    return QImage(rgba.data, width, height, QImage.Format.Format_RGBA8888).copy()


def paint_word_tint(painter: QPainter, word: QRectF, *, hover: bool = False) -> None:
    if word.isEmpty():
        return
    # Leave the feather outside the letters, including ascenders and descenders.
    # Padding is paint-only so adjacent words keep their original click targets.
    pad_y = max(4.0, min(7.0, word.height() * 0.28))
    pad_x = pad_y + 1.5
    rect = word.adjusted(-pad_x, -pad_y, pad_x, pad_y)
    scale = painter.deviceTransform().m11()
    width = max(1, round(rect.width() * scale))
    height = max(1, round(rect.height() * scale))
    painter.drawImage(rect, _tint(width, height, hover))
