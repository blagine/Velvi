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
    QPainter,
    QPainterPath,
    QPen,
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


def _smooth(t: float, start: float, end: float) -> float:
    u = max(0.0, min(1.0, (t - start) / (end - start)))
    return u * u * (3.0 - 2.0 * u)


def _ease_out_back(t: float, s: float = 1.45) -> float:
    t = max(0.0, min(1.0, t))
    u = t - 1.0
    return 1.0 + u * u * ((s + 1.0) * u + s)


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
    CANVAS_W = 338
    CANVAS_H = 404
    BLOB_CX = 216.0
    BLOB_CY = 62.0
    BLOB_R = 26.0
    RING_R = 32.0
    DISMISS_CX = 186.0
    DISMISS_CY = 33.5
    DISMISS_R = 8.75
    SETTINGS_CX = 176.0
    SETTINGS_CY = 56.5
    SETTINGS_R = 8.75
    BTN_R = 20.0
    BTN_START_Y = 120.0
    BTN_STEP_Y = 52.0  # 5 buttons: 120, 172, 224, 276, 328
    TRACK_X = 255.0
    TRACK_HALF_WIDTH = 5.8
    TRACK_TOP_Y = 62.0
    TRACK_BOT_Y = 340.0
    SLIDER_W = 122.0
    SLIDER_GAP = 10.0
    SLIDER_H = 11.0

    # VELVI-011 silhouette with a brighter cyan ramp. Keep the same track
    # and played colors on the ring, vertical timeline and both sliders.
    FACE = QColor("#03a0f0")
    VISUALIZER = QColor("#005fa3")
    INK = QColor("#064d7d")
    PLAYED = QColor("#657fe1")
    TRACK = QColor("#59647c")
    COMPANION = QColor("#314f68")
    BTN_COLORS = (
        (200.09, 99.09, 56.86),  # #24b5fe
        (199.54, 94.60, 63.73),  # #4bc1fa
        (199.27, 90.73, 70.39),  # #6fccf8
        (198.46, 85.25, 76.08),  # #8ed6f6
        (197.50, 76.60, 81.57),  # #acdff4
    )

    # Hand-shaped contour in local pixels. Each outer corner has an audio
    # band assigned to it. The broad valleys keep a solid, uneven core.
    _EYE_REACH = 6.5
    _EYE_CONTOUR = (
        (-12, -11, 1), (-3.1, -7.2, None),
        (1.7, -12.6, 3), (4.4, -6.1, None),
        (12, -7.2, 2), (7.6, 0.1, None),
        (11.7, 11.5, 0), (2.7, 7.2, None),
        (-2.0, 10.1, 4), (-4.9, 6.4, None),
        (-12.6, 6.7, 2), (-8.0, 1.0, None),
        (-11.3, -2.3, 1), (-7.7, -4.1, None),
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
        self._morph_duration = 0.54
        self._last_tick = time.monotonic()

        # Hover sliders (Volume = index 3, Speed = index 4)
        self._vol_hover_t = 0.0
        self._spd_hover_t = 0.0
        self._vol_hover_deadline = 0.0
        self._spd_hover_deadline = 0.0
        self._hovered_btn: int | None = None
        self._hover_scales = [0.0] * 5
        self._press_times = [1.0] * 5
        self._hovered_dismiss = False
        self._hovered_settings = False
        self._hovered_blob = False
        self._read_label = "MB5"
        self._pause_label = "MB4"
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
        self._voice_energy = 0.0
        self._vis_bands = [0.0, 0.0, 0.0, 0.0, 0.0]
        self._eye_offset = QPointF(0.0, 0.0)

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
        if not expanded:
            self._scrubber_hover_u = None
            self._vol_hover_deadline = self._spd_hover_deadline = 0.0
        if instant:
            self._vol_hover_t = self._spd_hover_t = 0.0
            self._hovered_btn = None
            self._hover_scales = [0.0] * 5
            self._press_times = [1.0] * 5
            self._morph_t = self._morph_target
            if self._state != "playing":
                self._voice_energy = 0.0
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
            # The highest speech bands carry quieter consonants.
            self._vis_bands[i] += (math.sqrt(min(1.0, max(0.0, target))) - self._vis_bands[i]) * 0.62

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

        # All components use the same reversible clock, even on rapid re-clicks.
        step = dt / self._morph_duration
        delta = self._morph_target - self._morph_t
        self._morph_t += max(-step, min(step, delta))

        # Lift quiet syllables above the noise floor. Fast attack catches a
        # consonant in one frame, slower release bridges adjacent audio blocks.
        voiced = max(0.0, self._vis_rms - 0.003) if self._state == "playing" else 0.0
        target = 1.0 - math.exp(-13.0 * voiced)
        tau = 0.012 if target > self._voice_energy else 0.047
        self._voice_energy += (target - self._voice_energy) * (1 - math.exp(-dt / tau))
        if self._voice_energy < 0.015:
            self._voice_energy = 0.0

        # Eye tracking toward mouse cursor
        if cursor_global is None:
            cursor_global = QPointF(QCursor.pos())
        blob_global = QPointF(self.x() + self.BLOB_CX, self.y() + self.BLOB_CY)
        dx = cursor_global.x() - blob_global.x()
        dy = cursor_global.y() - blob_global.y()
        dist = math.hypot(dx, dy)
        max_offset = self._EYE_REACH
        if dist > 1e-3:
            reach = min(1.0, dist / 180.0)
            target_ox = (dx / dist) * max_offset * reach
            target_oy = (dy / dist) * max_offset * reach
        else:
            target_ox, target_oy = 0.0, 0.0
        eye_ease = 1 - math.exp(-14.0 * dt)
        self._eye_offset = QPointF(
            self._eye_offset.x() + (target_ox - self._eye_offset.x()) * eye_ease,
            self._eye_offset.y() + (target_oy - self._eye_offset.y()) * eye_ease,
        )

        # Ease into hover independently of frame rate. Keep the slider open
        # while the mouse rests on it, even without a stream of move events.
        for idx in range(5):
            target = float(self._expanded and self._hovered_btn == idx)
            self._hover_scales[idx] += (target - self._hover_scales[idx]) * (1 - math.exp(-23 * dt))
            self._press_times[idx] = min(1.0, self._press_times[idx] + dt / 0.24)

        if self._expanded and self._morph_t > 0.72:
            local = cursor_global - QPointF(self.pos())
            vol_open = (self._active_slider == "volume" or now < self._vol_hover_deadline
                        or (self._vol_hover_t > 0.08 and self._slider_hover_zone(3).contains(local)))
            spd_open = (self._active_slider == "speed" or now < self._spd_hover_deadline
                        or (self._spd_hover_t > 0.08 and self._slider_hover_zone(4).contains(local)))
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
        min_x = geo.left() - int(self._slider_rect(3).left() - 4)
        max_x = geo.right() - self.CANVAS_W
        min_y = geo.top() - 8
        max_y = geo.bottom() - self.CANVAS_H + 12
        self.move(max(min_x, min(max_x, int(x))), max(min_y, min(max_y, int(y))))

    # ---------------- Geometry helpers (used by painter, hit-tests, and tests) ----------------

    def button_center(self, idx: int) -> tuple[QPointF, float, float]:
        """Each control springs into its own slot just behind the rolling edge."""
        start = 0.415 + idx * 0.068
        local = (self._morph_t - start) / 0.31
        spring = _ease_out_back(local, s=1.38)
        y = self.BTN_START_Y + idx * self.BTN_STEP_Y - 16.0 * (1.0 - spring)
        return QPointF(self.BLOB_CX, y), self.BTN_R * spring, _smooth(local, 0.0, 0.37)

    def scrubber_curve_points(self, t: float | None = None) -> list[QPointF]:
        return self._scrubber_profile(t, self._curve_samples)[0]

    def _scrubber_profile(self, t: float | None, count: int) -> tuple[list[QPointF], list[QPointF]]:
        """Return the visible centerline and half-width vectors for hit testing and paint."""
        if t is None:
            t = self._morph_t
        # The two ends start together at twelve. The trailing end sweeps
        # clockwise through the bottom and left to the final tapered tip.
        # The leading end follows until three, then travels down the tangent.
        radius = self.TRACK_X - self.BLOB_CX
        height = self.TRACK_BOT_Y - self.TRACK_TOP_Y
        turn = _smooth(t, 0, 0.885)
        sweep = (math.tau - 0.28) * (1 - (1 - turn) ** 1.66)
        start = -math.pi / 2 + sweep
        travel = (math.pi / 2 + height / radius) * _smooth(t, 0, 0.90) ** 1.30
        # Keep the seam closed until the upper-right quadrant.
        lead = start + (travel - sweep) * _smooth(t, 0.08, 0.21)
        end = min(lead, 0.0)
        straight = max(0.0, lead) * radius
        spread = _smooth(t, 0, 0.32)
        bend = self.RING_R + (radius - self.RING_R) * spread
        half = 1.7 + 2.1 * spread + (self.TRACK_HALF_WIDTH - 3.8) * _smooth(t, 0.4, 0.80)
        inner = bend - half
        arc = (math.tau + end - start) * bend
        taper = _smooth(t, 0.56, 0.83)
        pts, sides = [], []
        origin = QPointF(self.BLOB_CX, self.BLOB_CY)
        for i in range(count):
            distance = (arc + straight) * i / (count - 1)
            if distance < arc:
                angle = start + distance / bend
                normal = QPointF(math.cos(angle), math.sin(angle))
                # The inner arc stays concentric as the outside narrows.
                profile = math.sin(math.pi * 0.5 * distance / arc) ** 1.35
                width = half * (1 - taper * (1 - profile))
                point = origin + normal * (inner + width)
            else:
                normal = QPointF(math.cos(end), math.sin(end))
                width = half
                point = origin + normal * bend + QPointF(0, distance - arc)
            pts.append(point)
            sides.append(normal * width)
        return pts, sides

    def _project_scrubber(self, pos: QPointF) -> tuple[float, float]:
        """Project onto the rendered centerline, including the hooked first seconds."""
        pts = self.scrubber_curve_points()
        best = math.inf
        fraction = 0.0
        for i, (a, b) in enumerate(zip(pts, pts[1:])):
            edge = b - a
            u = max(0.0, min(1.0, QPointF.dotProduct(pos - a, edge) / QPointF.dotProduct(edge, edge)))
            delta = pos - (a + edge * u)
            dist2 = QPointF.dotProduct(delta, delta)
            if dist2 < best:
                best = dist2
                fraction = (i + u) / (len(pts) - 1)
        return fraction, math.sqrt(best)

    def _slider_rect(self, btn_idx: int) -> QRectF:
        cy = self.BTN_START_Y + btn_idx * self.BTN_STEP_Y
        right_x = self.BLOB_CX - self.BTN_R - self.SLIDER_GAP
        return QRectF(right_x - self.SLIDER_W, cy - self.SLIDER_H / 2.0, self.SLIDER_W, self.SLIDER_H)

    def _slider_hover_zone(self, btn_idx: int) -> QRectF:
        """Generous hover bridge spanning icon + gap + slider so cursor never slips off."""
        sr = self._slider_rect(btn_idx)
        return QRectF(sr.left() - 10, sr.top() - 16, (self.BLOB_CX + self.BTN_R) - (sr.left() - 10) + 4, sr.height() + 32)

    def _scrubber_hit_frac(self, pos: QPointF) -> float | None:
        if not self._expanded or self._morph_t < 0.90:
            return None
        if math.hypot(pos.x() - self.BLOB_CX, pos.y() - self.BLOB_CY) <= self.BLOB_R + 2.0:
            return None
        fraction, distance = self._project_scrubber(pos)
        return fraction if distance <= 11.0 else None

    def _update_hover_state(self, pos: QPointF) -> None:
        now = time.monotonic()
        blob_dist = math.hypot(pos.x() - self.BLOB_CX, pos.y() - self.BLOB_CY)
        self._hovered_blob = blob_dist <= self.BLOB_R + 3.0

        dismiss_dist = math.hypot(pos.x() - self.DISMISS_CX, pos.y() - self.DISMISS_CY)
        self._hovered_dismiss = self._morph_t > 0.74 and dismiss_dist <= self.DISMISS_R + 4.0

        settings_dist = math.hypot(pos.x() - self.SETTINGS_CX, pos.y() - self.SETTINGS_CY)
        self._hovered_settings = self._morph_t > 0.62 and settings_dist <= self.SETTINGS_R + 4.0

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
            action = "collapse" if self._expanded else "expand"
            timing = f"{format_mmss(self._elapsed_s)} elapsed · {format_mmss(self._total_s - self._elapsed_s)} left"
            self.setToolTip(f"Click to {action} · Drag to move" + (f"\n{timing}" if self._total_s > 0 else ""))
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
        if self._expanded and self._vol_hover_t > 0.25:
            sr = self._slider_rect(3).adjusted(-6, -10, 6, 10)
            if sr.contains(pos):
                self._active_slider = "volume"
                self._apply_slider_from_x("volume", pos.x())
                return
        if self._expanded and self._spd_hover_t > 0.25:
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
            self._press_times[btn] = 0.0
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
            u, _ = self._project_scrubber(pos)
            self._scrubber_hover_u = u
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
            self._update_hover_state(event.position())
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
        # The centers of the two rounded ends mark the extremes.
        travel = sr.width() - sr.height()
        frac = max(0.0, min(1.0, (x - sr.left() - sr.height() / 2) / travel))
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
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        self._paint_scrubber(p)
        self._paint_time(p)
        if self._morph_t > 0.4:
            for idx in range(5):
                self._paint_control_button(p, idx)
            self._paint_slider(p, 3, self._vol_hover_t, 0.0 if self._muted else self._volume)
            self._paint_slider(p, 4, self._spd_hover_t, (self._speed - 0.5) / 2.0)
            self._paint_companions(p)
        self._paint_blob(p)
        p.end()

    def _paint_time(self, p: QPainter) -> None:
        prefix = "~" if not self._is_exact else ""
        label = f"{prefix}{format_mmss(self._total_s)}" if self._total_s > 0 else "--:--"
        t = self._morph_t
        p.save()
        font = QFont("Segoe UI")
        font.setPixelSize(15)
        font.setBold(True)
        p.setFont(font)
        p.setPen(QColor("#5874b2"))
        if t < 0.24:
            fade = _smooth(t, 0.0, 0.24)
            p.setOpacity(1.0 - fade)
            p.drawText(QRectF(self.BLOB_CX - 60, 6 - 5 * fade, 120, 20), Qt.AlignCenter, label)
        elif t > 0.78:
            fade = _smooth(t, 0.78, 0.98)
            p.setOpacity(fade)
            left = self.TRACK_X + 11.0
            y = self.TRACK_BOT_Y - 6.0 + 6 * (1 - fade)
            target = self._progress if self._scrubbing else self._scrubber_hover_u
            if target is not None and self._total_s > 0:
                label = format_mmss(target * self._total_s)
                pts = self.scrubber_curve_points()
                index = target * (len(pts) - 1)
                k = min(int(index), len(pts) - 2)
                y = pts[k].y() + (pts[k + 1].y() - pts[k].y()) * (index - k) - 10
                p.setPen(self.INK)
            width = self.CANVAS_W - left - 2
            if QFontMetricsF(font).horizontalAdvance(label) > width:
                font.setPixelSize(12)
                p.setFont(font)
            p.drawText(QRectF(left, y, width, 20), Qt.AlignLeft | Qt.AlignVCenter, label)
        p.restore()

    def _paint_scrubber(self, p: QPainter) -> None:
        pts, sides = self._scrubber_profile(self._morph_t, 160)
        last = len(pts) - 1
        slash = _smooth(self._morph_t, 0.68, 0.90)
        # The two sides of the diagonal foot end 12 logical pixels apart.
        def ribbon(frac: float, full: bool = False) -> QPainterPath:
            # Interpolate between samples so progress moves continuously.
            end = frac * last
            k = min(int(end), last - 1)
            u = end - k
            tip = pts[k] * (1 - u) + pts[k + 1] * u
            side = sides[k] * (1 - u) + sides[k + 1] * u
            path = QPainterPath(pts[0] - sides[0])
            # The rounded caps overlap briefly as the ring closes.
            path.setFillRule(Qt.WindingFill)
            for i in range(1, k + 1):
                path.lineTo(pts[i] - sides[i])
            # Round the free end while it travels, then flatten it into
            # the diagonal foot. The moving playback cap stays round.
            cut = slash if full else 0.0
            side -= QPointF(0, 6.0 * cut)
            down = QPointF(-side.y(), side.x()) * (1 - cut)
            path.lineTo(tip - side)
            path.cubicTo(tip - side + down * 0.552, tip + down - side * 0.552, tip + down)
            path.cubicTo(tip + down + side * 0.552, tip + side + down * 0.552, tip + side)
            # Skip the final samples under the diagonal cut.
            for i in range(k - 3 if full and slash > 0 else k, -1, -1):
                path.lineTo(pts[i] + sides[i])
            # Close the other end with a cap that vanishes into the taper.
            across = sides[0]
            back = QPointF(across.y(), -across.x())
            root = pts[0]
            path.cubicTo(root + across + back * 0.552, root + back + across * 0.552, root + back)
            path.cubicTo(root + back - across * 0.552, root - across + back * 0.552, root - across)
            path.closeSubpath()
            return path

        base = ribbon(1.0, full=True)
        p.fillPath(base, self.TRACK)
        if (self._scrubber_hover_u is not None or self._scrubbing) and self._progress < self._buffered_frac < 1:
            # Surface buffered audio on interaction, retaining the grey resting rail.
            p.fillPath(ribbon(self._buffered_frac).intersected(base), QColor("#8d9bab"))
        if self._progress > 0:
            played = ribbon(self._progress)
            if self._progress > 0.93 and slash > 0:
                played = played.intersected(base) if self._progress < 1.0 else base
            p.fillPath(played, self.PLAYED)

    def _eye_path(self) -> QPainterPath:
        """Round an asymmetric silhouette while independently moving its tips."""
        energy = self._voice_energy
        rest_radius = 7.5
        if energy == 0:
            resting = QPainterPath()
            resting.addEllipse(QPointF(), rest_radius, rest_radius)
            return resting

        # Open the silhouette on soft voices, leaving a wide range of motion
        # for the tips on loud vowels. No independent idle or loading wobble.
        opening = 1.0 - (1.0 - energy) ** 3
        points = []
        for x, y, band in self._EYE_CONTOUR:
            length = math.hypot(x, y)
            direction = QPointF(x / length, y / length)
            if band is None:
                radius = length * (0.90 + energy * 0.16)
            else:
                level = max(0.0, min(1.0, self._vis_bands[band]))
                reach = max(0.0, QPointF.dotProduct(self._eye_offset, direction) / self._EYE_REACH)
                radius = length * 0.80 + energy * (2.7 + 5.0 * level) + 4.3 * reach ** 5
            # Withdraw the tips beneath the circular core at low volume.
            points.append(direction * (6.2 + opening * (min(17.6, radius) - 6.2)))

        # Fillet the peaks and valleys with tangent quadratic arcs. Leave
        # straight shoulders on the long spikes so the tips stay expressive.
        def shoulder(point: QPointF, neighbor: QPointF, rounding: float) -> QPointF:
            edge = neighbor - point
            return point + edge * min(0.48, rounding / math.hypot(edge.x(), edge.y()))

        path = QPainterPath()
        for i, point in enumerate(points):
            rounding = 3.65 if self._EYE_CONTOUR[i][2] is not None else 2.0
            enter = shoulder(point, points[i - 1], rounding)
            leave = shoulder(point, points[(i + 1) % len(points)], rounding)
            if i == 0:
                path.moveTo(enter)
            else:
                path.lineTo(enter)
            path.quadTo(point, leave)
        path.closeSubpath()
        # Both contours wind clockwise. Keep the curves intact at low levels.
        path.setFillRule(Qt.WindingFill)
        path.addEllipse(QPointF(), rest_radius, rest_radius)
        return path

    def _paint_blob(self, p: QPainter) -> None:
        center = QPointF(self.BLOB_CX, self.BLOB_CY)
        p.setBrush(self.FACE)
        p.drawEllipse(center, self.BLOB_R, self.BLOB_R)
        p.save()
        p.translate(center + self._eye_offset)
        p.fillPath(self._eye_path(), QColor("#ac364b") if self._state == "error" else self.VISUALIZER)
        p.restore()

    @staticmethod
    def _stroke(color: QColor, width: float) -> QPen:
        return QPen(color, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)

    def _paint_companions(self, p: QPainter) -> None:
        for gear, x, y, r, hover in (
            (False, self.DISMISS_CX, self.DISMISS_CY, self.DISMISS_R, self._hovered_dismiss),
            (True, self.SETTINGS_CX, self.SETTINGS_CY, self.SETTINGS_R, self._hovered_settings),
        ):
            # The trailing end passes the gear first and the close button last.
            t = (self._morph_t - (0.56 if gear else 0.68)) / 0.26
            if t <= 0:
                continue
            p.save()
            p.translate(x, y)
            scale = _ease_out_back(t) * (1.09 if hover else 1.0)
            p.scale(scale, scale)
            p.setBrush(QColor("#ce566b") if hover and not gear else self.COMPANION)
            p.drawEllipse(QPointF(), r, r)
            p.setPen(self._stroke(QColor("#ffffff"), 2.0 if gear else 1.8))
            if gear:
                p.rotate(45 * (1 - _smooth(t, 0, 1)))
                p.drawEllipse(QPointF(), 3.05, 3.05)
                for _ in range(8):
                    p.drawLine(QPointF(0, 3.25), QPointF(0, 4.35))
                    p.rotate(45)
            else:
                p.drawLine(QPointF(-2.65, -2.65), QPointF(2.65, 2.65))
                p.drawLine(QPointF(-2.65, 2.65), QPointF(2.65, -2.65))
            p.restore()

    def _paint_control_button(self, p: QPainter, idx: int) -> None:
        center, r, opacity = self.button_center(idx)
        if opacity < 0.01:
            return
        p.save()
        p.setOpacity(opacity)
        p.translate(center)
        press = self._press_times[idx]
        bounce = -0.15 * math.sin(math.tau * press) * (1 - press) ** 2
        scale = r / self.BTN_R * (1.0 + 0.06 * self._hover_scales[idx] + bounce)
        p.scale(scale, scale)
        color = _hsl_color(*self.BTN_COLORS[idx])
        p.setBrush(color)
        p.drawEllipse(QPointF(), self.BTN_R, self.BTN_R)
        self._paint_control_icon(p, idx, color)
        p.restore()

    def _paint_control_icon(self, p: QPainter, idx: int, color: QColor) -> None:
        """Rounded vector glyphs on a shared 20px grid, centered on the button."""
        hover = self._hover_scales[idx]
        p.setBrush(Qt.NoBrush)
        p.setPen(self._stroke(self.INK, 2.6))
        if idx == 0:
            if self._state == "playing":
                p.setPen(Qt.NoPen)
                p.setBrush(self.INK)
                for sign in (-1, 1):
                    x = sign * (4.25 + 0.6 * hover)
                    p.drawRoundedRect(QRectF(x - 2.4, -8, 4.8, 16), 2.4, 2.4)
            else:
                play = QPainterPath(QPointF(-6.3, -5.9))
                play.cubicTo(-6.3, -8.3, -4.5, -9.1, -2.4, -7.9)
                play.lineTo(7.5, -2.1)
                play.cubicTo(9.4, -1.0, 9.4, 1.0, 7.5, 2.1)
                play.lineTo(-2.4, 7.9)
                play.cubicTo(-4.5, 9.1, -6.3, 8.3, -6.3, 5.9)
                play.closeSubpath()
                p.fillPath(play, self.INK)
        elif idx == 1:
            # The underline previews the highlight span of each reading mode.
            sentence = self._highlight_mode == "sentence"
            off = self._highlight_mode == "off"
            p.setPen(self._stroke(self.INK, 3.0))
            if sentence:
                glyph = QPainterPath(QPointF(4.3, -6.8))
                glyph.cubicTo(1.3, -9.3, -4.7, -8.5, -4.7, -5.3)
                glyph.cubicTo(-4.7, -1.6, 4.9, -3.3, 4.9, 0.7)
                glyph.cubicTo(4.9, 4.5, -1.6, 4.7, -4.7, 2.0)
            else:
                glyph = QPainterPath(QPointF(-8.3, -7.3))
                glyph.lineTo(-5.4, 2.3)
                glyph.quadTo(-4.8, 4.0, -3.9, 2.4)
                glyph.lineTo(-0.8, -3.5)
                glyph.quadTo(0, -5.0, 0.8, -3.5)
                glyph.lineTo(3.9, 2.4)
                glyph.quadTo(4.8, 4.0, 5.4, 2.3)
                glyph.lineTo(8.3, -7.3)
            if off:
                p.translate(0, 2)
            p.drawPath(glyph)
            if off:
                p.translate(0, -2)
                self._paint_slash(p, color)
            else:
                span = (8 if sentence else 5) + 1.25 * hover
                p.setPen(self._stroke(self.INK, 2.5))
                p.drawLine(QPointF(-span, 8), QPointF(span, 8))
        elif idx == 2:
            # Leave separation between the text and the descending arrow.
            p.setPen(self._stroke(self.INK, 2.5))
            for y, end in ((-5.5, -0.8), (0, -2.8), (5.5, -2.8)):
                p.drawLine(QPointF(-9.0, y), QPointF(end, y))
            p.save()
            p.translate(5.5, hover * 1.65)
            p.drawLine(QPointF(0, -7.0), QPointF(0, 6.6))
            p.drawPolyline([QPointF(-3.9, 2.8), QPointF(0, 6.8), QPointF(3.9, 2.8)])
            p.restore()
            if not self._auto_scroll:
                self._paint_slash(p, color)
        elif idx == 3:
            speaker = QPainterPath(QPointF(-8.5, -4))
            speaker.lineTo(-5.9, -4)
            speaker.lineTo(-1.8, -7.5)
            speaker.cubicTo(-0.3, -8.8, 1.1, -8.0, 1.1, -6.1)
            speaker.lineTo(1.1, 6.1)
            speaker.cubicTo(1.1, 8.0, -0.3, 8.8, -1.8, 7.5)
            speaker.lineTo(-5.9, 4)
            speaker.lineTo(-8.5, 4)
            speaker.quadTo(-10.5, 4, -10.5, 2)
            speaker.lineTo(-10.5, -2)
            speaker.quadTo(-10.5, -4, -8.5, -4)
            p.fillPath(speaker, self.INK)
            p.setPen(self._stroke(self.INK, 2.4))
            if self._muted or self._volume < 0.01:
                p.drawLine(QPointF(5, -2.5), QPointF(10, 2.5))
                p.drawLine(QPointF(5, 2.5), QPointF(10, -2.5))
            else:
                for x, h in ((4.5, 3.1), (7.6 + hover, 6.5)):
                    arc = QPainterPath(QPointF(x, -h))
                    arc.cubicTo(x + 0.54 * h, -0.48 * h, x + 0.54 * h, 0.48 * h, x, h)
                    p.drawPath(arc)
        else:
            self._paint_speed(p)

    def _paint_speed(self, p: QPainter) -> None:
        # Outline the number once at a large size for smooth scaling during
        # the spring animation. Fit 1x through 2.45x without clipping.
        digits = _format_speed(self._speed)[:-1]
        font = QFont("Segoe UI")
        font.setWeight(QFont.Weight.Bold)
        font.setPixelSize(64)
        font.setLetterSpacing(QFont.AbsoluteSpacing, -2)
        number = QPainterPath()
        number.addText(QPointF(), font, digits)
        box = number.boundingRect()
        scale = min(15.0 / box.height(), 31.0 / (box.width() + 37.0))
        p.scale(scale, scale)
        p.translate(-box.center().x() - 18.5, -box.center().y())
        p.fillPath(number, self.INK)
        p.translate(box.right() + 23, box.center().y() + 1.5)
        p.setPen(self._stroke(self.INK, 8.2))
        p.drawLine(QPointF(-10, -10), QPointF(10, 10))
        p.drawLine(QPointF(-10, 10), QPointF(10, -10))

    def _paint_slash(self, p: QPainter, color: QColor) -> None:
        for ink, width in ((color, 4.8), (self.INK, 2.35)):
            p.setPen(self._stroke(ink, width))
            p.drawLine(QPointF(-9, 9), QPointF(9, -9))

    def _paint_slider(self, p: QPainter, idx: int, reveal: float, value: float) -> None:
        reveal *= _smooth(self._morph_t, 0.72, 0.94)
        if reveal <= 0.01:
            return
        rect = self._slider_rect(idx)
        p.save()
        p.setOpacity(_smooth(reveal, 0, 0.45))
        # Reveal from the button outwards without shifting the value under the pointer.
        extent = rect.width() * (1 - (1 - reveal) ** 3)
        rect.setLeft(rect.right() - extent)
        r = self.SLIDER_H / 2
        p.setBrush(self.TRACK)
        p.drawRoundedRect(rect, r, r)
        if value > 0:
            fill = QRectF(rect)
            fill.setWidth(min(rect.width(), 2 * r + (rect.width() - 2 * r) * value))
            p.setBrush(self.PLAYED)
            p.drawRoundedRect(fill, r, r)
        if self._active_slider == "volume" and idx == 3:
            font = QFont("Segoe UI")
            font.setPixelSize(13)
            font.setBold(True)
            p.setFont(font)
            p.setPen(self.PLAYED)
            p.drawText(rect.adjusted(-55, -3, -rect.width() - 5, 3), Qt.AlignRight | Qt.AlignVCenter, f"{value:.0%}")
        p.restore()
