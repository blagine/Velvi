"""Floating blue blob widget with eye-tracking audio visualizer, peel-and-unroll scrubber, and 5-circle stack."""

from __future__ import annotations

import math
import time

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import QWidget


def format_mmss(seconds: float) -> str:
    s = max(0, int(round(seconds)))
    m, sec = divmod(s, 60)
    return f"{m:02d}:{sec:02d}"


def _format_speed(speed: float) -> str:
    rounded = round(speed, 2)
    if abs(rounded - round(rounded)) < 1e-3:
        return f"{int(round(rounded))}x"
    if abs(rounded * 10 - round(rounded * 10)) < 1e-3:
        return f"{rounded:.1f}x"
    return f"{rounded:.2f}x"


def _ease_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1.0 - (1.0 - t) ** 3


def _ease_out_back(t: float, s: float = 1.45) -> float:
    t = max(0.0, min(1.0, t))
    u = t - 1.0
    return 1.0 + u * u * ((s + 1.0) * u + s)


def _catmull_rom_closed_path(points: list[QPointF]) -> QPainterPath:
    """Build a silky smooth closed cubic Bezier path through points."""
    path = QPainterPath()
    n = len(points)
    if n < 3:
        return path
    path.moveTo(points[0])
    for i in range(n):
        p0 = points[(i - 1) % n]
        p1 = points[i]
        p2 = points[(i + 1) % n]
        p3 = points[(i + 2) % n]
        c1 = QPointF(p1.x() + (p2.x() - p0.x()) / 6.0, p1.y() + (p2.y() - p0.y()) / 6.0)
        c2 = QPointF(p2.x() - (p3.x() - p1.x()) / 6.0, p2.y() - (p3.y() - p1.y()) / 6.0)
        path.cubicTo(c1, c2, p2)
    path.closeSubpath()
    return path


def _hsl_color(h_deg: float, s_pct: float, l_pct: float, alpha: int = 255) -> QColor:
    c = QColor()
    c.setHslF(h_deg / 360.0, max(0.0, min(1.0, s_pct / 100.0)), max(0.0, min(1.0, l_pct / 100.0)), alpha / 255.0)
    return c


class BlobWidget(QWidget):
    """Frameless translucent floating blob expanding into the 5-circle stack and unrolling playhead scrubber."""

    play_pause_clicked = Signal()
    dismiss_clicked = Signal()
    settings_clicked = Signal()
    highlight_cycle_clicked = Signal()
    auto_scroll_toggled = Signal()
    mute_toggled = Signal()
    volume_changed = Signal(float)
    speed_changed = Signal(float)
    seek_requested = Signal(float)
    position_committed = Signal(int, int)

    # Fixed logical canvas (transparent empty pixels are click-through on Windows)
    CANVAS_W = 304
    CANVAS_H = 404
    BLOB_CX = 216.0
    BLOB_CY = 62.0
    BLOB_R = 26.0
    RING_R = 32.0
    DISMISS_CX = 181.0
    DISMISS_CY = 38.0
    DISMISS_R = 10.5
    SETTINGS_CX = 176.0
    SETTINGS_CY = 66.0
    SETTINGS_R = 10.5
    BTN_R = 20.5
    BTN_START_Y = 120.0
    BTN_STEP_Y = 52.0  # 5 buttons: 120, 172, 224, 276, 328
    TRACK_X = 254.0
    TRACK_TOP_Y = 62.0
    TRACK_BOT_Y = 346.0
    SLIDER_W = 118.0
    SLIDER_GAP = 14.0
    SLIDER_H = 10.0

    # Progressively desaturated blue palette down the 5-circle stack
    BTN_COLORS = (
        (201.0, 86.0, 56.0),  # 0: Play / Pause
        (201.0, 69.0, 64.0),  # 1: Highlight Mode (W / S / Off)
        (201.0, 53.0, 72.0),  # 2: Auto-Scroll (right above Volume)
        (201.0, 38.0, 80.0),  # 3: Volume
        (201.0, 23.0, 87.0),  # 4: Playback Speed
    )

    SPEED_PRESETS = (1.0, 1.25, 1.5, 2.0)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setMouseTracking(True)
        self.setFixedSize(self.CANVAS_W, self.CANVAS_H)

        # Morph / animation state
        self._expanded = False
        self._morph_t = 0.0
        self._morph_target = 0.0
        self._morph_raw = 0.0
        self._morph_duration = 0.42
        self._last_tick = time.monotonic()

        # Hover sliders (Volume = index 3, Speed = index 4)
        self._vol_hover_t = 0.0
        self._spd_hover_t = 0.0
        self._vol_hover_deadline = 0.0
        self._spd_hover_deadline = 0.0
        self._hovered_btn: int | None = None
        self._hovered_dismiss = False
        self._hovered_settings = False
        self._hovered_blob = False
        self._read_label = "Mouse 6"
        self._pause_label = "Mouse 5"
        self._scrubber_hover_u: float | None = None

        # Drag / scrub interaction state
        self._press_pos: QPointF | None = None
        self._press_global: QPointF | None = None
        self._win_start_pos: QPointF | None = None
        self._dragging_window = False
        self._scrubbing = False
        self._active_slider: str | None = None  # "volume" | "speed"

        # Audio / timeline state
        self._state = "idle"
        self._elapsed_s = 0.0
        self._total_s = 0.0
        self._is_exact = True
        self._progress = 0.0
        self._buffered_frac = 0.0
        self._volume = 0.9
        self._muted = False
        self._speed = 1.0
        self._highlight_mode = "word"
        self._auto_scroll = True

        # Visualizer creature & eye-tracking state
        self._vis_rms = 0.0
        self._vis_smooth_rms = 0.0
        self._vis_bands = [0.0, 0.0, 0.0, 0.0, 0.0]
        self._eye_offset = QPointF(0.0, 0.0)
        self._phase = 0.0

        # Precompute curve sample count for peel-and-unroll scrubber
        self._curve_samples = 64

    # ---------------- Public state API ----------------

    @property
    def expanded(self) -> bool:
        return self._expanded

    def set_trigger_labels(self, read_label: str, pause_label: str) -> None:
        self._read_label = read_label
        self._pause_label = pause_label

    def set_expanded(self, expanded: bool, instant: bool = False) -> None:
        self._expanded = bool(expanded)
        self._morph_target = 1.0 if self._expanded else 0.0
        if instant:
            self._morph_raw = self._morph_target
            self._morph_t = self._morph_target
        self.update()

    def set_state_snapshot(
        self,
        *,
        state: str,
        elapsed_s: float,
        total_s: float,
        is_exact: bool,
        progress: float,
        buffered_frac: float,
        volume: float,
        muted: bool,
        speed: float,
        highlight_mode: str,
        auto_scroll: bool,
        vis_rms: float,
        vis_bands: tuple[float, ...],
    ) -> None:
        self._state = state
        self._elapsed_s = elapsed_s
        self._total_s = total_s
        self._is_exact = is_exact
        if not self._scrubbing:
            self._progress = max(0.0, min(1.0, progress))
        self._buffered_frac = max(0.0, min(1.0, buffered_frac))
        self._volume = max(0.0, min(1.0, volume))
        self._muted = bool(muted)
        self._speed = max(0.5, min(2.5, speed))
        self._highlight_mode = highlight_mode
        self._auto_scroll = bool(auto_scroll)
        self._vis_rms = max(0.0, min(1.0, vis_rms))
        for i in range(5):
            target = float(vis_bands[i]) if i < len(vis_bands) else 0.0
            self._vis_bands[i] += (target - self._vis_bands[i]) * 0.35

    def force_slider_reveal(self, which: str | None, value: float = 1.0) -> None:
        """Helper used by visual previews/tests to force slider open cleanly."""
        if which == "volume":
            self._vol_hover_t = value
        elif which == "speed":
            self._spd_hover_t = value
        else:
            self._vol_hover_t = 0.0
            self._spd_hover_t = 0.0
        self.update()

    def tick(self, dt: float | None = None, cursor_global: QPointF | None = None) -> None:
        """Advance animations, eye tracking, and hover sliders at ~60 fps."""
        now = time.monotonic()
        if dt is None:
            dt = max(0.001, min(0.05, now - self._last_tick))
        self._last_tick = now
        self._phase += dt

        # Morph animation (expand/collapse)
        if abs(self._morph_raw - self._morph_target) > 1e-4:
            step = dt / self._morph_duration
            if self._morph_raw < self._morph_target:
                self._morph_raw = min(self._morph_target, self._morph_raw + step)
                self._morph_t = _ease_out_cubic(self._morph_raw)
            else:
                self._morph_raw = max(self._morph_target, self._morph_raw - step)
                self._morph_t = 1.0 - _ease_out_cubic(1.0 - self._morph_raw)

        # Smooth RMS for organic visualizer feel
        rms_rate = 16.0 if self._vis_rms > self._vis_smooth_rms else 7.0
        self._vis_smooth_rms += (self._vis_rms - self._vis_smooth_rms) * min(1.0, dt * rms_rate)

        # Eye tracking toward mouse cursor
        if cursor_global is None:
            cursor_global = QPointF(QCursor.pos())
        blob_global = QPointF(self.x() + self.BLOB_CX, self.y() + self.BLOB_CY)
        dx = cursor_global.x() - blob_global.x()
        dy = cursor_global.y() - blob_global.y()
        dist = math.hypot(dx, dy)
        max_offset = 7.5
        if dist > 1e-3:
            reach = min(1.0, dist / 180.0)
            target_ox = (dx / dist) * max_offset * reach
            target_oy = (dy / dist) * max_offset * reach
        else:
            target_ox, target_oy = 0.0, 0.0
        eye_ease = min(1.0, dt * 11.0)
        self._eye_offset = QPointF(
            self._eye_offset.x() + (target_ox - self._eye_offset.x()) * eye_ease,
            self._eye_offset.y() + (target_oy - self._eye_offset.y()) * eye_ease,
        )

        # Update hover slider fade/slide with forgiving grace delay
        if self._expanded and self._morph_t > 0.72:
            vol_open = (self._active_slider == "volume") or (now < self._vol_hover_deadline)
            spd_open = (self._active_slider == "speed") or (now < self._spd_hover_deadline)
        else:
            vol_open = False
            spd_open = False
        sl_rate = min(1.0, dt * 13.0)
        self._vol_hover_t += ((1.0 if vol_open else 0.0) - self._vol_hover_t) * sl_rate
        self._spd_hover_t += ((1.0 if spd_open else 0.0) - self._spd_hover_t) * sl_rate
        if abs(self._vol_hover_t) < 0.005:
            self._vol_hover_t = 0.0
        if abs(self._spd_hover_t) < 0.005:
            self._spd_hover_t = 0.0

        self.update()

    def clamp_to_screen(self, pos: tuple[int, int] | None = None) -> None:
        """Keep the blob visible inside the active monitor's available geometry."""
        if pos is not None:
            x, y = pos
        else:
            cursor = QCursor.pos()
            screen = QGuiApplication.screenAt(cursor) or QGuiApplication.primaryScreen()
            geo = screen.availableGeometry()
            # Default: bottom-right-ish area above taskbar so expanded 5-circle stack fits nicely
            x = geo.right() - self.CANVAS_W - 28
            y = geo.bottom() - self.CANVAS_H - 36

        probe = QPointF(x + self.BLOB_CX, y + self.BLOB_CY).toPoint()
        screen = QGuiApplication.screenAt(probe) or QGuiApplication.primaryScreen()
        geo = screen.availableGeometry()
        min_x = geo.left() - int(self.BLOB_CX - 60)
        max_x = geo.right() - int(self.BLOB_CX + 62)
        min_y = geo.top() - 8
        max_y = geo.bottom() - self.CANVAS_H + 12
        self.move(max(min_x, min(max_x, int(x))), max(min_y, min(max_y, int(y))))

    # ---------------- Geometry helpers (used by painter, hit-tests, and tests) ----------------

    def button_center(self, idx: int) -> tuple[QPointF, float, float]:
        """Return (center, radius, opacity) for control circle idx (0..4) at current morph progress."""
        raw = self._morph_raw
        if self._morph_target >= 0.5:
            # Staggered emergence when expanding
            delay = idx * 0.075
            local = max(0.0, min(1.0, (raw - delay) / max(0.001, 1.0 - delay)))
            eased = _ease_out_back(local, s=1.22)
        else:
            # Slightly quicker tucked collapse
            delay = (4 - idx) * 0.04
            local = max(0.0, min(1.0, (raw - delay) / max(0.001, 1.0 - delay)))
            eased = _ease_out_cubic(local)

        target_y = self.BTN_START_Y + idx * self.BTN_STEP_Y
        cy = self.BLOB_CY + (target_y - self.BLOB_CY) * eased
        alpha = max(0.0, min(1.0, local * 1.4))
        radius = self.BTN_R * (0.45 + 0.55 * min(1.05, eased))
        return QPointF(self.BLOB_CX, cy), radius, alpha

    def scrubber_curve_points(self, t: float | None = None) -> list[QPointF]:
        """Compute continuous 64-point peel-and-unroll curve from ring (t=0) to vertical scrubber (t=1)."""
        if t is None:
            t = self._morph_t
        t = max(0.0, min(1.0, t))
        pts: list[QPointF] = []
        n = self._curve_samples
        bulge = math.sin(math.pi * t)

        # Hooked top segment occupies u in [0, 0.17], vertical scrubber occupies [0.17, 1.0]
        hook_end = 0.17
        for i in range(n):
            u = i / float(n - 1)

            # t=0: circular playhead starting near 12 o'clock sweeping clockwise 352 deg
            angle_deg = -86.0 + u * 352.0
            rad = math.radians(angle_deg)
            cx0 = self.BLOB_CX + self.RING_R * math.cos(rad)
            cy0 = self.BLOB_CY + self.RING_R * math.sin(rad)

            # t=1: rounded top hook wrapping right side of blob, descending straight beside all 5 circles
            if u <= hook_end:
                v = u / hook_end
                # Quarter-ellipse arc from top-right of blob down to TRACK_X at BLOB_CY
                ang = math.radians(-82.0 + v * 82.0)
                rx = self.TRACK_X - self.BLOB_CX
                ry = self.RING_R + 2.0
                cx1 = self.BLOB_CX + rx * math.cos(ang) * 0.995
                cy1 = self.BLOB_CY + ry * math.sin(ang)
            else:
                v = (u - hook_end) / (1.0 - hook_end)
                cx1 = self.TRACK_X
                cy1 = self.TRACK_TOP_Y + v * (self.TRACK_BOT_Y - self.TRACK_TOP_Y)

            # Outward clockwise peel ribbon motion swinging cleanly outside the emerging circles
            px = cx0 + (cx1 - cx0) * t + bulge * (28.0 * math.sin(math.pi * u) + 34.0 * (u ** 0.8))
            py = cy0 + (cy1 - cy0) * t + bulge * (u ** 1.3) * 14.0
            pts.append(QPointF(px, py))
        return pts

    def _subpath(self, pts: list[QPointF], end_frac: float) -> QPainterPath:
        path = QPainterPath()
        frac = max(0.0, min(1.0, end_frac))
        if frac <= 0.001 or len(pts) < 2:
            return path
        total_segs = len(pts) - 1
        exact = frac * total_segs
        full = int(exact)
        rem = exact - full
        path.moveTo(pts[0])
        for i in range(1, min(len(pts), full + 1)):
            path.lineTo(pts[i])
        if full < total_segs and rem > 1e-4:
            p0 = pts[full]
            p1 = pts[full + 1]
            path.lineTo(QPointF(p0.x() + (p1.x() - p0.x()) * rem, p0.y() + (p1.y() - p0.y()) * rem))
        return path

    def _slider_rect(self, btn_idx: int) -> QRectF:
        cy = self.BTN_START_Y + btn_idx * self.BTN_STEP_Y
        right_x = self.BLOB_CX - self.BTN_R - self.SLIDER_GAP
        return QRectF(right_x - self.SLIDER_W, cy - self.SLIDER_H / 2.0, self.SLIDER_W, self.SLIDER_H)

    def _slider_hover_zone(self, btn_idx: int) -> QRectF:
        """Generous hover bridge spanning icon + gap + slider so cursor never slips off."""
        sr = self._slider_rect(btn_idx)
        return QRectF(sr.left() - 10, sr.top() - 16, (self.BLOB_CX + self.BTN_R) - (sr.left() - 10) + 4, sr.height() + 32)

    def _scrubber_hit_frac(self, pos: QPointF) -> float | None:
        if self._morph_t < 0.72:
            return None
        if abs(pos.x() - self.TRACK_X) <= 18.0 and (self.TRACK_TOP_Y - 24.0) <= pos.y() <= (self.TRACK_BOT_Y + 12.0):
            # Map vertical y to fraction matching the rendered scrubber curve
            if pos.y() <= self.TRACK_TOP_Y:
                return 0.0
            v = (pos.y() - self.TRACK_TOP_Y) / max(1.0, self.TRACK_BOT_Y - self.TRACK_TOP_Y)
            return max(0.0, min(1.0, 0.17 + v * 0.83))
        return None

    def _update_hover_state(self, pos: QPointF) -> None:
        now = time.monotonic()
        blob_dist = math.hypot(pos.x() - self.BLOB_CX, pos.y() - self.BLOB_CY)
        self._hovered_blob = blob_dist <= self.BLOB_R + 3.0

        dismiss_dist = math.hypot(pos.x() - self.DISMISS_CX, pos.y() - self.DISMISS_CY)
        self._hovered_dismiss = self._morph_t > 0.55 and dismiss_dist <= self.DISMISS_R + 4.0

        settings_dist = math.hypot(pos.x() - self.SETTINGS_CX, pos.y() - self.SETTINGS_CY)
        self._hovered_settings = self._morph_t > 0.55 and settings_dist <= self.SETTINGS_R + 4.0

        self._hovered_btn = None
        if self._morph_t > 0.55:
            for i in range(5):
                c, r, alpha = self.button_center(i)
                if alpha > 0.5 and math.hypot(pos.x() - c.x(), pos.y() - c.y()) <= r + 2.0:
                    self._hovered_btn = i
                    break

        # Hover bridges for Volume (3) and Speed (4) sliders
        if self._expanded and self._morph_t > 0.72:
            in_vol = self._hovered_btn == 3 or (self._vol_hover_t > 0.08 and self._slider_hover_zone(3).contains(pos))
            in_spd = self._hovered_btn == 4 or (self._spd_hover_t > 0.08 and self._slider_hover_zone(4).contains(pos))
            if in_vol:
                self._vol_hover_deadline = now + 0.22
            if in_spd:
                self._spd_hover_deadline = now + 0.22

        self._scrubber_hover_u = self._scrubber_hit_frac(pos)

        # Tooltips and cursor
        if self._scrubber_hover_u is not None:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setToolTip(f"Seek to {format_mmss(self._scrubber_hover_u * self._total_s)}")
        elif self._hovered_dismiss:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setToolTip(f"Stop & dismiss ({self._read_label})")
        elif self._hovered_settings:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setToolTip("Velvi Settings (voices, cloning, triggers)")
        elif self._hovered_btn is not None:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            tips = {
                0: f"Play / Pause ({self._pause_label})",
                1: f"Highlight: {self._highlight_mode.title()} (click to cycle)",
                2: f"Auto-scroll: {'On' if self._auto_scroll else 'Off'}",
                3: f"Volume: {'Muted' if self._muted else f'{int(round(self._volume * 100))}%'} (click to mute, hover to slide)",
                4: f"Speed: {_format_speed(self._speed)} (click to cycle, hover to slide)",
            }
            self.setToolTip(tips.get(self._hovered_btn, ""))
        elif self._hovered_blob:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setToolTip("Click to collapse · Drag to move" if self._expanded else "Click to expand · Drag to move")
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.setToolTip("")

    # ---------------- Mouse events ----------------

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pos = event.position()
        self._update_hover_state(pos)

        # 1. Dismiss & Settings companion buttons
        if self._hovered_dismiss:
            self.dismiss_clicked.emit()
            return
        if self._hovered_settings:
            self.settings_clicked.emit()
            return

        # 2. Volume / Speed horizontal sliders (if open)
        if self._vol_hover_t > 0.25:
            sr = self._slider_rect(3).adjusted(-6, -10, 6, 10)
            if sr.contains(pos):
                self._active_slider = "volume"
                self._apply_slider_from_x("volume", pos.x())
                return
        if self._spd_hover_t > 0.25:
            sr = self._slider_rect(4).adjusted(-6, -10, 6, 10)
            if sr.contains(pos):
                self._active_slider = "speed"
                self._apply_slider_from_x("speed", pos.x())
                return

        # 3. Vertical playhead scrubber
        scrub_u = self._scrubber_hit_frac(pos)
        if scrub_u is not None:
            self._scrubbing = True
            self._progress = scrub_u
            self.seek_requested.emit(scrub_u)
            self.update()
            return

        # 4. Control circles (0..4)
        if self._hovered_btn is not None:
            btn = self._hovered_btn
            if btn == 0:
                self.play_pause_clicked.emit()
            elif btn == 1:
                self.highlight_cycle_clicked.emit()
            elif btn == 2:
                self.auto_scroll_toggled.emit()
            elif btn == 3:
                self.mute_toggled.emit()
            elif btn == 4:
                self._cycle_speed()
            return

        # 5. Main blob -> click toggles expand/collapse, drag moves window
        if self._hovered_blob:
            self._press_pos = pos
            self._press_global = event.globalPosition()
            self._win_start_pos = QPointF(self.pos())
            self._dragging_window = False

    def mouseMoveEvent(self, event) -> None:
        pos = event.position()
        if self._active_slider is not None:
            self._apply_slider_from_x(self._active_slider, pos.x())
            return

        if self._scrubbing:
            v = (pos.y() - self.TRACK_TOP_Y) / max(1.0, self.TRACK_BOT_Y - self.TRACK_TOP_Y)
            u = max(0.0, min(1.0, 0.17 + v * 0.83)) if pos.y() > self.TRACK_TOP_Y else 0.0
            self._progress = u
            self.seek_requested.emit(u)
            self.update()
            return

        if self._press_global is not None and self._win_start_pos is not None:
            delta = event.globalPosition() - self._press_global
            if not self._dragging_window and math.hypot(delta.x(), delta.y()) > 5.0:
                self._dragging_window = True
            if self._dragging_window:
                new_x = int(round(self._win_start_pos.x() + delta.x()))
                new_y = int(round(self._win_start_pos.y() + delta.y()))
                self.move(new_x, new_y)
                return

        self._update_hover_state(pos)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self._active_slider is not None:
            self._active_slider = None
            return
        if self._scrubbing:
            self._scrubbing = False
            self.seek_requested.emit(self._progress)
            return
        if self._press_global is not None:
            was_drag = self._dragging_window
            self._press_pos = None
            self._press_global = None
            self._win_start_pos = None
            self._dragging_window = False
            if was_drag:
                self.clamp_to_screen((self.x(), self.y()))
                self.position_committed.emit(self.x(), self.y())
            else:
                self.set_expanded(not self._expanded)

    def leaveEvent(self, _event) -> None:
        self._hovered_blob = False
        self._hovered_dismiss = False
        self._hovered_settings = False
        self._hovered_btn = None
        self._scrubber_hover_u = None
        self.update()

    def _apply_slider_from_x(self, which: str, x: float) -> None:
        btn_idx = 3 if which == "volume" else 4
        sr = self._slider_rect(btn_idx)
        frac = max(0.0, min(1.0, (x - sr.left()) / max(1.0, sr.width())))
        if which == "volume":
            self._volume = round(frac, 2)
            self._muted = False
            self.volume_changed.emit(self._volume)
        else:
            raw = 0.5 + frac * 2.0
            snapped = round(raw * 20.0) / 20.0  # 0.05x steps
            self._speed = max(0.5, min(2.5, snapped))
            self.speed_changed.emit(self._speed)
        self.update()

    def _cycle_speed(self) -> None:
        cur = self._speed
        nxt = self.SPEED_PRESETS[0]
        for p in self.SPEED_PRESETS:
            if p > cur + 0.03:
                nxt = p
                break
        self._speed = nxt
        self.speed_changed.emit(nxt)
        self.update()

    # ---------------- Painting ----------------

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        # 1. Morphed circular->vertical playhead scrubber (drawn behind/beside blob)
        self._paint_scrubber(p)

        # 2. Compact remaining-time readout above blob (fades out on expand)
        compact_alpha = max(0.0, 1.0 - self._morph_t * 2.2)
        if compact_alpha > 0.02:
            remaining = max(0.0, self._total_s - self._elapsed_s)
            prefix = "~" if not self._is_exact and self._total_s > 0 else ""
            label = f"{prefix}{format_mmss(remaining)}" if self._total_s > 0 else "--:--"
            self._paint_badge_text(
                p,
                QPointF(self.BLOB_CX, self.BLOB_CY - self.RING_R - 14.0),
                label,
                alpha=int(255 * compact_alpha),
            )

        # 3. Expanded elapsed/total readout at bottom of vertical scrubber (fades in on expand)
        exp_alpha = max(0.0, (self._morph_t - 0.55) / 0.45)
        if exp_alpha > 0.02:
            prefix = "~" if not self._is_exact and self._total_s > 0 else ""
            label = f"{format_mmss(self._elapsed_s)} / {prefix}{format_mmss(self._total_s)}"
            self._paint_badge_text(
                p,
                QPointF(self.TRACK_X - 8.0, self.TRACK_BOT_Y + 22.0),
                label,
                alpha=int(255 * exp_alpha),
                font_px=11,
            )

        # 4. Five stacked control circles (emerge behind the main blob)
        if self._morph_raw > 0.01:
            for i in range(4, -1, -1):
                self._paint_control_button(p, i)

        # 5. Hover-revealed horizontal Volume & Speed sliders
        if self._vol_hover_t > 0.02:
            self._paint_slider(p, 3, self._vol_hover_t, 0.0 if self._muted else self._volume, f"{0 if self._muted else int(round(self._volume * 100))}%")
        if self._spd_hover_t > 0.02:
            spd_frac = (self._speed - 0.5) / 2.0
            self._paint_slider(p, 4, self._spd_hover_t, spd_frac, _format_speed(self._speed))

        # 6. Dismiss (x) and Settings (gear) companion buttons beside expanded blob
        if self._morph_t > 0.25:
            da = max(0.0, min(1.0, (self._morph_t - 0.25) / 0.55))
            self._paint_dismiss(p, da)
            self._paint_settings_btn(p, da)

        # 7. Main blue blob + inner eye-tracking audio visualizer creature
        self._paint_blob(p)

        # 8. Hover timestamp pill when hovering over expanded vertical scrubber
        if self._scrubber_hover_u is not None and self._morph_t > 0.8 and self._total_s > 0:
            v = max(0.0, min(1.0, (self._scrubber_hover_u - 0.17) / 0.83))
            hy = self.TRACK_TOP_Y + v * (self.TRACK_BOT_Y - self.TRACK_TOP_Y)
            self._paint_badge_text(
                p,
                QPointF(self.TRACK_X + 2.0, hy - 14.0),
                format_mmss(self._scrubber_hover_u * self._total_s),
                alpha=240,
                font_px=10,
            )

        p.end()

    def _paint_badge_text(self, p: QPainter, center: QPointF, text: str, alpha: int = 255, font_px: int = 12) -> None:
        font = QFont("Segoe UI", font_px)
        font.setBold(True)
        p.setFont(font)
        fm = QFontMetricsF(font)
        tw = fm.horizontalAdvance(text)
        th = fm.height()
        pw = tw + 14.0
        ph = th + 3.0
        px = max(4.0, min(self.width() - pw - 4.0, center.x() - pw / 2.0))
        py = max(2.0, min(self.height() - ph - 2.0, center.y() - ph / 2.0))
        pill = QRectF(px, py, pw, ph)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(15, 22, 32, int(alpha * 0.72)))
        p.drawRoundedRect(pill, pill.height() / 2.0, pill.height() / 2.0)
        p.setPen(QColor(186, 214, 245, alpha))
        p.drawText(pill, Qt.AlignmentFlag.AlignCenter, text)

    def _paint_scrubber(self, p: QPainter) -> None:
        pts = self.scrubber_curve_points(self._morph_t)
        full_path = self._subpath(pts, 1.0)

        track_w = 5.0 + 2.2 * self._morph_t
        if self._scrubber_hover_u is not None or self._scrubbing:
            track_w += 2.0

        # Subtle dark halo behind track for crisp visibility over any window
        halo_pen = QPen(QColor(12, 18, 28, 70), track_w + 3.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(halo_pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(full_path)

        # Base grey track
        base_pen = QPen(QColor(128, 138, 150, 215), track_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(base_pen)
        p.drawPath(full_path)

        # Buffered progress layer (soft light blue)
        if self._buffered_frac > 0.005:
            buf_path = self._subpath(pts, self._buffered_frac)
            buf_pen = QPen(QColor(115, 165, 220, 140), track_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            p.setPen(buf_pen)
            p.drawPath(buf_path)

        # Active playback progress layer
        if self._progress > 0.002:
            prog_path = self._subpath(pts, self._progress)
            prog_pen = QPen(QColor(82, 142, 218, 250), track_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            p.setPen(prog_pen)
            p.drawPath(prog_path)

            # Subtle scrubber thumb dot in expanded state
            if self._morph_t > 0.65:
                thumb_idx = min(len(pts) - 1, int(round(self._progress * (len(pts) - 1))))
                tp = pts[thumb_idx]
                tr = (track_w * 0.78) * min(1.0, (self._morph_t - 0.65) / 0.35)
                p.setPen(QPen(QColor(235, 245, 255, 230), 1.5))
                p.setBrush(QColor(55, 135, 235))
                p.drawEllipse(tp, tr, tr)

    def _paint_blob(self, p: QPainter) -> None:
        cx, cy, r = self.BLOB_CX, self.BLOB_CY, self.BLOB_R

        # Soft drop shadow
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 75))
        p.drawEllipse(QPointF(cx, cy + 3.0), r + 1.0, r + 1.0)

        # Outer blue circular blob with gentle highlight gradient
        grad = QRadialGradient(QPointF(cx - r * 0.28, cy - r * 0.32), r * 1.45)
        grad.setColorAt(0.0, QColor(40, 185, 255))
        grad.setColorAt(0.55, QColor(0, 152, 247))
        grad.setColorAt(1.0, QColor(0, 118, 205))
        p.setBrush(grad)
        p.setPen(QPen(QColor(255, 255, 255, 85 if self._hovered_blob else 45), 1.2))
        p.drawEllipse(QPointF(cx, cy), r, r)

        # Clip darker inner visualizer shape neatly inside the blob
        clip_path = QPainterPath()
        clip_path.addEllipse(QPointF(cx, cy), r - 2.0, r - 2.0)
        p.save()
        p.setClipPath(clip_path)

        vis_cx = cx + self._eye_offset.x()
        vis_cy = cy + self._eye_offset.y()
        self._paint_inner_visualizer(p, QPointF(vis_cx, vis_cy))
        p.restore()

    def _paint_inner_visualizer(self, p: QPainter, center: QPointF) -> None:
        """Organic 8-lobe creature animating with audio RMS + 5 spectral bands (eye-tracking inside blob)."""
        num_lobes = 10
        base_r = 9.2

        if self._state == "playing":
            energy = min(1.0, self._vis_smooth_rms * 4.8)
        elif self._state in ("preparing", "buffering"):
            energy = 0.28 + 0.18 * math.sin(self._phase * 6.5)
        elif self._state == "paused":
            energy = 0.08
        else:
            energy = 0.14

        # Organic 9-lobe playful ink-splat eye creature
        num_lobes = 9
        base_r = 9.0
        pts: list[QPointF] = []
        for i in range(num_lobes):
            theta = (2.0 * math.pi * i) / num_lobes + self._phase * (0.55 if self._state == "playing" else 0.2)
            band = self._vis_bands[i % 5]
            asym = 0.55 + 0.45 * math.sin(i * 2.37 + 0.7)
            if self._state == "playing":
                lobe = (
                    (asym * 2.0 - 0.8) * (1.8 + 3.6 * band)
                    + math.sin(self._phase * 8.2 + i * 1.9) * 1.4 * energy
                    + energy * 2.4
                )
            elif self._state in ("preparing", "buffering"):
                lobe = (asym * 2.0 - 0.8) * 2.2 + math.sin(self._phase * 5.0 + i * 1.4) * 1.8
            else:
                lobe = (asym * 2.0 - 0.8) * 2.3 + math.sin(i * 1.7 + 0.3) * 0.9
            rad = max(5.2, min(16.8, base_r + lobe))
            pts.append(QPointF(center.x() + rad * math.cos(theta), center.y() + rad * math.sin(theta)))

        splat = _catmull_rom_closed_path(pts)
        # Slightly warmer/muted dark navy-blue when paused, deep crisp teal-blue when speaking
        if self._state == "error":
            fill = QColor(145, 28, 42, 235)
        elif self._state == "paused":
            fill = QColor(0, 74, 118, 220)
        else:
            fill = QColor(0, 82, 130, 240)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(fill)
        p.drawPath(splat)

    def _paint_dismiss(self, p: QPainter, alpha: float) -> None:
        cx, cy = self.DISMISS_CX, self.DISMISS_CY
        r = self.DISMISS_R * (0.6 + 0.4 * alpha)
        p.setPen(Qt.PenStyle.NoPen)
        bg = QColor(110, 118, 128, int(235 * alpha)) if not self._hovered_dismiss else QColor(200, 68, 72, int(245 * alpha))
        p.setBrush(bg)
        p.drawEllipse(QPointF(cx, cy), r, r)
        pen = QPen(QColor(24, 28, 34, int(240 * alpha)) if not self._hovered_dismiss else QColor(255, 255, 255, int(245 * alpha)), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        d = r * 0.42
        p.drawLine(QPointF(cx - d, cy - d), QPointF(cx + d, cy + d))
        p.drawLine(QPointF(cx + d, cy - d), QPointF(cx - d, cy + d))

    def _paint_settings_btn(self, p: QPainter, alpha: float) -> None:
        cx, cy = self.SETTINGS_CX, self.SETTINGS_CY
        r = self.SETTINGS_R * (0.6 + 0.4 * alpha)
        p.setPen(Qt.PenStyle.NoPen)
        bg = (
            QColor(110, 122, 136, int(232 * alpha))
            if not self._hovered_settings
            else QColor(36, 152, 240, int(248 * alpha))
        )
        p.setBrush(bg)
        p.drawEllipse(QPointF(cx, cy), r, r)

        # Crisp 6-tooth vector gear icon
        ink = QColor(24, 30, 38, int(240 * alpha)) if not self._hovered_settings else QColor(255, 255, 255, int(250 * alpha))
        outer_r = r * 0.62
        inner_r = r * 0.44
        gear = QPainterPath()
        teeth = 6
        for i in range(teeth * 2):
            ang = math.radians(i * (360.0 / (teeth * 2)) - 15.0)
            rad = outer_r if i % 2 == 0 else inner_r
            pt = QPointF(cx + rad * math.cos(ang), cy + rad * math.sin(ang))
            if i == 0:
                gear.moveTo(pt)
            else:
                gear.lineTo(pt)
        gear.closeSubpath()
        p.setBrush(ink)
        p.setPen(QPen(ink, 1.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPath(gear)
        # Center hole
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawEllipse(QPointF(cx, cy), r * 0.22, r * 0.22)

    def _paint_control_button(self, p: QPainter, idx: int) -> None:
        center, r, alpha = self.button_center(idx)
        if alpha <= 0.02:
            return
        h, s, l = self.BTN_COLORS[idx]
        if self._hovered_btn == idx:
            l = min(94.0, l + 5.0)
        fill = _hsl_color(h, s, l, int(248 * alpha))

        # Soft drop shadow
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, int(60 * alpha)))
        p.drawEllipse(QPointF(center.x(), center.y() + 2.2), r, r)

        # Circle body
        p.setBrush(fill)
        border_a = int((110 if self._hovered_btn == idx else 45) * alpha)
        p.setPen(QPen(QColor(255, 255, 255, border_a), 1.2))
        p.drawEllipse(center, r, r)

        # Icon ink color (deep blue from sketch)
        ink = QColor(6, 62, 100, int(245 * alpha))
        muted_ink = QColor(40, 78, 102, int(145 * alpha))

        if idx == 0:  # Play / Pause
            if self._state == "playing":
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(ink)
                p.drawRoundedRect(QRectF(center.x() - 6.0, center.y() - 7.5, 4.2, 15.0), 1.5, 1.5)
                p.drawRoundedRect(QRectF(center.x() + 1.8, center.y() - 7.5, 4.2, 15.0), 1.5, 1.5)
            else:
                tri = QPainterPath()
                tri.moveTo(center.x() - 4.5, center.y() - 7.5)
                tri.lineTo(center.x() + 7.5, center.y())
                tri.lineTo(center.x() - 4.5, center.y() + 7.5)
                tri.closeSubpath()
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(ink)
                p.drawPath(tri)

        elif idx == 1:  # Highlight Mode: W / S / Off
            font = QFont("Segoe UI", 13)
            font.setBold(True)
            p.setFont(font)
            if self._highlight_mode == "word":
                p.setPen(ink)
                p.drawText(QRectF(center.x() - r, center.y() - r, r * 2, r * 2), Qt.AlignmentFlag.AlignCenter, "W")
            elif self._highlight_mode == "sentence":
                p.setPen(ink)
                p.drawText(QRectF(center.x() - r, center.y() - r, r * 2, r * 2), Qt.AlignmentFlag.AlignCenter, "S")
            else:
                p.setPen(muted_ink)
                p.drawText(QRectF(center.x() - r, center.y() - r, r * 2, r * 2), Qt.AlignmentFlag.AlignCenter, "W")
                p.setPen(QPen(QColor(150, 50, 58, int(215 * alpha)), 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawLine(QPointF(center.x() - 8, center.y() + 8), QPointF(center.x() + 8, center.y() - 8))

        elif idx == 2:  # Auto-Scroll Toggle (5th circle, above Volume)
            pen = QPen(ink if self._auto_scroll else muted_ink, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            # Three compact text lines + downward follow arrow on right
            for row, lw in enumerate((8.0, 6.0, 8.0)):
                ly = center.y() - 5.5 + row * 5.5
                p.drawLine(QPointF(center.x() - 9.0, ly), QPointF(center.x() - 9.0 + lw, ly))
            ax = center.x() + 5.5
            p.drawLine(QPointF(ax, center.y() - 6.5), QPointF(ax, center.y() + 6.5))
            p.drawLine(QPointF(ax - 3.6, center.y() + 3.0), QPointF(ax, center.y() + 6.8))
            p.drawLine(QPointF(ax + 3.6, center.y() + 3.0), QPointF(ax, center.y() + 6.8))
            if not self._auto_scroll:
                p.setPen(QPen(QColor(150, 50, 58, int(215 * alpha)), 2.1, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawLine(QPointF(center.x() - 8, center.y() + 8), QPointF(center.x() + 8, center.y() - 8))

        elif idx == 3:  # Volume speaker icon
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(muted_ink if self._muted or self._volume < 0.01 else ink)
            sp = QPainterPath()
            sp.moveTo(center.x() - 9.0, center.y() - 3.8)
            sp.lineTo(center.x() - 4.5, center.y() - 3.8)
            sp.lineTo(center.x() + 0.8, center.y() - 8.2)
            sp.lineTo(center.x() + 0.8, center.y() + 8.2)
            sp.lineTo(center.x() - 4.5, center.y() + 3.8)
            sp.lineTo(center.x() - 9.0, center.y() + 3.8)
            sp.closeSubpath()
            p.drawPath(sp)
            if self._muted or self._volume < 0.01:
                p.setPen(QPen(QColor(165, 52, 60, int(230 * alpha)), 2.1, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawLine(QPointF(center.x() + 4.0, center.y() - 3.8), QPointF(center.x() + 10.0, center.y() + 3.8))
                p.drawLine(QPointF(center.x() + 10.0, center.y() - 3.8), QPointF(center.x() + 4.0, center.y() + 3.8))
            else:
                p.setPen(QPen(ink, 1.9, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawArc(QRectF(center.x() - 1.5, center.y() - 4.8, 7.0, 9.6), -52 * 16, 104 * 16)
                if self._volume >= 0.45:
                    p.drawArc(QRectF(center.x() - 2.5, center.y() - 8.2, 12.0, 16.4), -52 * 16, 104 * 16)

        elif idx == 4:  # Playback speed readout
            label = _format_speed(self._speed)
            font_px = 12 if len(label) <= 3 else 10
            font = QFont("Segoe UI", font_px)
            font.setBold(True)
            p.setFont(font)
            p.setPen(ink)
            p.drawText(QRectF(center.x() - r, center.y() - r, r * 2, r * 2), Qt.AlignmentFlag.AlignCenter, label)

    def _paint_slider(self, p: QPainter, btn_idx: int, reveal_t: float, value_frac: float, badge_text: str) -> None:
        eased = _ease_out_cubic(reveal_t)
        full_sr = self._slider_rect(btn_idx)
        cur_w = full_sr.width() * eased
        sr = QRectF(full_sr.right() - cur_w, full_sr.top(), cur_w, full_sr.height())
        alpha = int(245 * min(1.0, reveal_t * 1.4))

        # Soft pill backdrop housing slider + readout
        backdrop = QRectF(sr.left() - 46.0, sr.top() - 9.0, cur_w + 54.0, sr.height() + 18.0)
        p.setPen(QPen(QColor(255, 255, 255, int(28 * eased)), 1.0))
        p.setBrush(QColor(18, 24, 34, int(228 * eased)))
        p.drawRoundedRect(backdrop, backdrop.height() / 2.0, backdrop.height() / 2.0)

        # Value badge text on left of slider
        if eased > 0.5:
            font = QFont("Segoe UI", 9)
            font.setBold(True)
            p.setFont(font)
            p.setPen(QColor(196, 222, 248, int(240 * (eased - 0.5) * 2.0)))
            p.drawText(QRectF(backdrop.left() + 6.0, backdrop.top(), 38.0, backdrop.height()), Qt.AlignmentFlag.AlignCenter, badge_text)

        # Base grey rail
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(115, 126, 138, alpha))
        p.drawRoundedRect(sr, sr.height() / 2.0, sr.height() / 2.0)

        # Active blue fill
        fill_w = max(sr.height(), cur_w * max(0.0, min(1.0, value_frac)))
        fill_rect = QRectF(sr.left(), sr.top(), min(cur_w, fill_w), sr.height())
        grad = QLinearGradient(fill_rect.topLeft(), fill_rect.topRight())
        grad.setColorAt(0.0, QColor(90, 145, 222, alpha))
        grad.setColorAt(1.0, QColor(56, 165, 245, alpha))
        p.setBrush(grad)
        p.drawRoundedRect(fill_rect, sr.height() / 2.0, sr.height() / 2.0)

        # Crisp thumb knob
        kx = sr.left() + cur_w * max(0.0, min(1.0, value_frac))
        ky = sr.center().y()
        p.setBrush(QColor(238, 247, 255, alpha))
        p.setPen(QPen(QColor(35, 118, 204, alpha), 1.6))
        p.drawEllipse(QPointF(kx, ky), 6.2, 6.2)
