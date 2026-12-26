"""Shared highlight art for the page, popup reader and Settings preview."""

from functools import lru_cache

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen

from ..config import DEFAULT_TINT


@lru_cache(maxsize=128)
def _tint(width: int, height: int, hover: bool, color: str) -> QImage:
    # Distance from a rounded rectangle's edge. Fade inward with smoothstep
    # so even a long word has an even center and feathered corners.
    radius = min(width * 0.5, height * 0.31)
    feather = min(radius, height * 0.18)
    x = np.abs(np.arange(width, dtype=np.float32) + 0.5 - width / 2) - width / 2 + radius
    y = np.abs(np.arange(height, dtype=np.float32) + 0.5 - height / 2) - height / 2 + radius
    distance = np.hypot(np.maximum(x, 0), np.maximum(y[:, None], 0))
    t = np.clip((radius - distance) / feather, 0, 1)
    rgba = np.empty((height, width, 4), dtype=np.uint8)
    rgba[:, :, :3] = QColor(color).getRgb()[:3]
    rgba[:, :, 3] = (54 if hover else 92) * t * t * (3 - 2 * t)
    return QImage(rgba.data, width, height, QImage.Format.Format_RGBA8888).copy()


def paint_word_tint(painter: QPainter, word: QRectF, *, hover: bool = False,
                    style: str = "soft", color: str = DEFAULT_TINT) -> None:
    if word.isEmpty():
        return
    if style != "soft":
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.translate(word.topLeft())
        _paint_art(painter, word.width(), word.height(), style, QColor(color), hover)
        painter.restore()
        return
    # Leave the feather outside the letters, including ascenders and descenders.
    # Padding is paint-only so adjacent words keep their original click targets.
    pad_y = max(4.0, min(7.0, word.height() * 0.28))
    pad_x = pad_y + 1.5
    rect = word.adjusted(-pad_x, -pad_y, pad_x, pad_y)
    scale = painter.deviceTransform().m11()
    width = max(1, round(rect.width() * scale))
    height = max(1, round(rect.height() * scale))
    painter.drawImage(rect, _tint(width, height, hover, color))


def _paint_art(p, w, h, style, color, hover):
    # Keep offsets small on dense pages. Marks are visual only and never
    # change word bounds, OCR coordinates or click targets.
    u = min(1.5, max(.65, h / 20))
    ink = QColor(color)
    ink.setAlpha(174 if hover else 230)
    color.setAlpha(64 if hover else 104)
    p.setPen(Qt.NoPen)
    if style == "classic":
        # Original on-page pill and hover outline from Velvi 1.2.
        rect = QRectF(0, 0, w, h)
        blue = color.name() == DEFAULT_TINT
        if hover:
            rect.adjust(-4.5, -3, 4.5, 3)
            if blue:
                ink, color = QColor(135, 212, 255), QColor(56, 165, 245)
            ink.setAlpha(225)
            color.setAlpha(52)
        else:
            halo = QColor(24, 144, 255) if blue else QColor(color)
            halo.setAlpha(42)
            p.setBrush(halo)
            p.drawRoundedRect(rect.adjusted(-3, -2, 3, 2), 7.5, 7.5)
            if blue:
                ink = QColor(92, 192, 255)
            ink.setAlpha(232)
            color.setAlpha(92)
        p.setPen(QPen(ink, 1.6))
        p.setBrush(color)
        p.drawRoundedRect(rect, 5.5, 5.5)
    elif style == "brush":
        # A chisel tip with a split end and a thin trailing bristle.
        band = QPainterPath(QPointF(-4*u, h*.43))
        band.quadTo(w*.36, h*.29, w+5*u, h*.22)
        band.lineTo(w+2*u, h*.63)
        band.lineTo(w+4*u, h*.59)
        band.lineTo(w+1*u, h*.94)
        band.quadTo(w*.64, h*.89, -5*u, h*1.06)
        band.lineTo(-2*u, h*.64)
        band.closeSubpath()
        p.fillPath(band, color)
        tail = QPainterPath(QPointF(-3*u, h*1.13))
        tail.quadTo(w*.21, h*1.03, w*.78, h*.98)
        tail.quadTo(w*.42, h*1.08, -3*u, h*1.13)
        p.fillPath(tail, color)
    elif style == "orbit":
        # An open, slightly tilted loop with Velvi's free-floating playhead.
        p.translate(w/2, h/2)
        p.shear(0, -min(.08, 3*u/w))
        rx, ry = w/2 + 4*u, h/2 + 2*u
        r = min(ry, rx)
        x = rx - r
        dot = QPointF(x + .72*r, -.71*ry)
        path = QPainterPath(QPointF(x, -ry))
        path.lineTo(-x, -ry)
        path.arcTo(QRectF(-rx, -ry, 2*r, 2*ry), 90, 180)
        path.lineTo(x, ry)
        path.arcTo(QRectF(x-r, -ry, 2*r, 2*ry), 270, 98)
        p.strokePath(path, QPen(ink, 1.7*u, Qt.SolidLine, Qt.RoundCap))
        p.setBrush(ink)
        p.drawEllipse(dot, 2.35*u, 2.35*u)
    elif style == "wave":
        waves = max(1, round((w + 4*u) / (14*u)))
        half = (w + 4*u) / (2*waves)
        y = h + 2.2*u
        wave = QPainterPath(QPointF(-2*u, y))
        for i in range(waves * 2):
            x = -2*u + i*half
            end = h + (2.2 if i%2 else -1.4)*u
            wave.cubicTo(x+half*.36, y, x+half*.64, end, x+half, end)
            y = end
        p.strokePath(wave, QPen(ink, 2.05*u, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
