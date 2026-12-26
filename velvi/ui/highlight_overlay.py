"""Transparent click-through overlay painting glowing word/sentence highlights directly over the real page."""

from __future__ import annotations

import ctypes
import sys

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

if sys.platform == "win32":
    _user32 = ctypes.windll.user32
    _GWL_EXSTYLE = -20
    _WS_EX_LAYERED = 0x00080000
    _WS_EX_TRANSPARENT = 0x00000020
    _WS_EX_NOACTIVATE = 0x08000000
    _WS_EX_TOOLWINDOW = 0x00000080
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        _get_window_long = _user32.GetWindowLongPtrW
        _set_window_long = _user32.SetWindowLongPtrW
        _get_window_long.restype = ctypes.c_longlong
        _set_window_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_longlong]
    else:
        _get_window_long = _user32.GetWindowLongW
        _set_window_long = _user32.SetWindowLongW
        _get_window_long.restype = ctypes.c_long
        _set_window_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long]


def _merge_line_rects(rects: list[QRectF]) -> list[QRectF]:
    """Merge word rectangles sharing the same visual line into continuous sentence bars."""
    if not rects:
        return []
    ordered = sorted(rects, key=lambda r: (round(r.center().y() / 6.0), r.left()))
    lines: list[list[QRectF]] = []
    for r in ordered:
        placed = False
        for line in lines:
            ref = line[0]
            tol = max(ref.height(), r.height()) * 0.65
            if abs(r.center().y() - ref.center().y()) <= tol:
                line.append(r)
                placed = True
                break
        if not placed:
            lines.append([r])

    merged: list[QRectF] = []
    for line in lines:
        u = QRectF(line[0])
        for r in line[1:]:
            # Only merge horizontally adjacent words on the same line (small/medium gap)
            if r.left() - u.right() <= max(ref_h := u.height(), r.height()) * 2.4:
                u = u.united(r)
            else:
                merged.append(u)
                u = QRectF(r)
        merged.append(u)
    return merged


class InPlaceHighlightOverlay(QWidget):
    """100% transparent, click-through overlay that highlights real on-screen words directly in the host app."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self._host_rect = QRectF(0, 0, 100, 100)
        self._word_rects: dict[tuple[int, int], QRectF] = {}
        self._seg_rects: dict[int, list[QRectF]] = {}
        self._mode: str = "word"
        self._active_seg: int = -1
        self._active_word: int = -1
        self._hovered_key: tuple[int, int] | None = None

        # Smoothly animated active word pill rect (in overlay-local coordinates)
        self._anim_rect: QRectF | None = None
        self._target_rect: QRectF | None = None

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._apply_win32_clickthrough()

    def _apply_win32_clickthrough(self) -> None:
        if sys.platform != "win32":
            return
        try:
            hwnd = int(self.winId())
            ex = _get_window_long(hwnd, _GWL_EXSTYLE)
            ex |= _WS_EX_LAYERED | _WS_EX_TRANSPARENT | _WS_EX_NOACTIVATE | _WS_EX_TOOLWINDOW
            _set_window_long(hwnd, _GWL_EXSTYLE, ex)
        except Exception:
            pass

    def set_word_rects(self, word_rects: dict[tuple[int, int], QRectF], host_rect: QRectF) -> None:
        self._host_rect = QRectF(host_rect)
        self.setGeometry(host_rect.toAlignedRect())
        self._word_rects = dict(word_rects)

        seg_groups: dict[int, list[QRectF]] = {}
        for (si, _wi), r in word_rects.items():
            seg_groups.setdefault(si, []).append(r)
        self._seg_rects = {si: _merge_line_rects(rs) for si, rs in seg_groups.items()}

        self._sync_target_rect(snap=True)
        self.update()

    def clear_rects(self) -> None:
        if not self._word_rects and self._hovered_key is None:
            return
        self._word_rects.clear()
        self._seg_rects.clear()
        self._hovered_key = None
        self._anim_rect = None
        self._target_rect = None
        self.update()

    def set_active(self, mode: str, seg_idx: int, word_idx: int) -> None:
        changed = (mode != self._mode) or (seg_idx != self._active_seg) or (word_idx != self._active_word)
        self._mode = mode
        self._active_seg = seg_idx
        self._active_word = word_idx
        if changed:
            self._sync_target_rect(snap=False)
            self.update()

    def set_hovered(self, key: tuple[int, int] | None) -> None:
        if key != self._hovered_key:
            self._hovered_key = key
            self.update()

    def _to_local(self, global_rect: QRectF) -> QRectF:
        g = self.geometry()
        return QRectF(
            global_rect.x() - g.x(),
            global_rect.y() - g.y(),
            global_rect.width(),
            global_rect.height(),
        )

    def _sync_target_rect(self, snap: bool = False) -> None:
        raw = self._word_rects.get((self._active_seg, self._active_word))
        if raw is None:
            self._target_rect = None
            if snap:
                self._anim_rect = None
            return
        loc = self._to_local(raw).adjusted(-4.0, -2.5, 4.0, 2.5)
        self._target_rect = loc
        if snap or self._anim_rect is None:
            self._anim_rect = QRectF(loc)
        else:
            # If jumping to a completely different line, snap cleanly instead of flying across the screen
            if abs(loc.center().y() - self._anim_rect.center().y()) > loc.height() * 1.4:
                self._anim_rect = QRectF(loc)

    def tick(self, dt: float = 0.016) -> None:
        if self._mode != "word" or self._target_rect is None or self._anim_rect is None:
            return
        ease = min(1.0, dt * 20.0)
        cur = self._anim_rect
        tgt = self._target_rect
        nx = cur.x() + (tgt.x() - cur.x()) * ease
        ny = cur.y() + (tgt.y() - cur.y()) * ease
        nw = cur.width() + (tgt.width() - cur.width()) * ease
        nh = cur.height() + (tgt.height() - cur.height()) * ease
        new_r = QRectF(nx, ny, nw, nh)
        if (
            abs(new_r.x() - cur.x()) > 0.15
            or abs(new_r.y() - cur.y()) > 0.15
            or abs(new_r.width() - cur.width()) > 0.15
            or abs(new_r.height() - cur.height()) > 0.15
        ):
            self._anim_rect = new_r
            self.update()

    def paintEvent(self, _event) -> None:
        if self._mode == "off" or not self._word_rects:
            return

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # 1. Sentence highlight bars (when mode == 'sentence')
        if self._mode == "sentence":
            bars = self._seg_rects.get(self._active_seg)
            if bars:
                for br in bars:
                    loc = self._to_local(br).adjusted(-4.0, -2.5, 4.0, 2.5)
                    p.setPen(QPen(QColor(82, 184, 255, 165), 1.2))
                    p.setBrush(QColor(28, 148, 255, 58))
                    p.drawRoundedRect(loc, 5.5, 5.5)

        # 2. Hover-to-seek confirmation outline (directly over real on-screen word)
        if self._hovered_key is not None and self._hovered_key in self._word_rects:
            hr = self._to_local(self._word_rects[self._hovered_key]).adjusted(-4.5, -3.0, 4.5, 3.0)
            p.setPen(QPen(QColor(135, 212, 255, 225), 1.6))
            p.setBrush(QColor(56, 165, 245, 52))
            p.drawRoundedRect(hr, 5.5, 5.5)

        # 3. Active word glowing pill (smoothly glides across words)
        if self._mode == "word" and self._anim_rect is not None:
            r = self._anim_rect
            # Soft outer halo
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(24, 144, 255, 42))
            p.drawRoundedRect(r.adjusted(-3.0, -2.0, 3.0, 2.0), 7.5, 7.5)
            # Crisp main pill
            p.setPen(QPen(QColor(92, 192, 255, 232), 1.6))
            p.setBrush(QColor(28, 148, 255, 92))
            p.drawRoundedRect(r, 5.5, 5.5)

        p.end()
