"""Floating blue blob widget with eye-tracking audio visualizer, peel-and-unroll scrubber, and 5-circle stack."""

from __future__ import annotations

import math
import time
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt, Signal, QVariantAnimation
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QPainter,
    QPainterPath,
    QPen,
    QTransform,
)
from PySide6.QtWidgets import QWidget

from .control_hint import ControlHint
from .pulse import BUSY, draw_loading_eye

_BUSY_LABEL = {"loading": "Loading voice…", "preparing": "Preparing speech…", "buffering": "Buffering…"}


def format_mmss(seconds: float) -> str:
    s = max(0, int(round(seconds)))
    m, sec = divmod(s, 60)
    return f"{m:02d}:{sec:02d}"


@lru_cache(maxsize=12)
def _timer_arc(label: str, radius: float) -> QPainterPath:
    """Lay out the timer on the upper arc, with each glyph tangent to the ring."""
    font = QFont("Segoe UI")
    font.setBold(True)
    font.setPixelSize(60)
    metrics = QFontMetricsF(font)
    widths = [metrics.horizontalAdvance(ch) for ch in label]
    # Limit long estimates to the upper 130 degrees so the ends stay readable.
    scale = min(15 / 60, math.radians(130) * (radius + 5) / sum(widths))
    cursor = -sum(widths) / 2
    arc = QPainterPath()
    for ch, width in zip(label, widths):
        angle = (cursor + width / 2) * scale / (radius + 5)
        glyph = QPainterPath()
        glyph.addText(-width / 2, 0, font, ch)
        transform = QTransform().rotateRadians(angle).translate(0, -radius).scale(scale, scale)
        arc.addPath(transform.map(glyph))
        cursor += width
    return arc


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
    CANVAS_W = 380
    CANVAS_H = 404
    BLOB_CX = 216.0
    BLOB_CY = 62.0
    BLOB_R = 26.0
    RING_R = 32.0
    DISMISS_CX = 186.0
    DISMISS_CY = 33.5
    DISMISS_R = 8.75
    SETTINGS_CX = 173.0
    SETTINGS_CY = 58.0
    SETTINGS_R = 11.5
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
    PLAYED = QColor("#979dff")
    TRACK = QColor("#414d6a")
    HEAD = QColor("#f2f5ff")
    # Upper speech bands have substantially less power than the first two.
    _BAND_GAIN = (1.3, 1.7, 6.0, 23.0, 72.0)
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
    _EYE_REACH = 14.5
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
            | Qt.WindowType.WindowDoesNotAcceptFocus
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
        # The playback clock stops immediately on dismissal. Let the final
        # fold and blink finish independently, even when speech is cancelled.
        self._exit_motion = QVariantAnimation(self)
        self._exit_motion.setStartValue(0.0)
        self._exit_motion.setEndValue(1.0)
        self._exit_motion.valueChanged.connect(self._animate_exit)
        self._exit_motion.finished.connect(self.hide)
        self._exit_t = 0.0
        self._pop_times: tuple[float, float] | None = None
        self._pop_elapsed = 0.0

        # Hover sliders (Volume = index 3, Speed = index 4)
        self._vol_hover_t = 0.0
        self._spd_hover_t = 0.0
        self._vol_hover_deadline = 0.0
        self._spd_hover_deadline = 0.0
        self._hovered_btn: int | None = None
        self._hovered_slider: int | None = None
        self._hover_scales = [0.0] * 5
        self._press_times = [1.0] * 5
        self._hovered_dismiss = False
        self._hovered_settings = False
        self._hovered_blob = False
        self._face_hover = self._face_press = self._rebound = 0.0
        self._gear_hover = self._close_hover = self._seek_hover = 0.0
        self._read_label = "MB5"
        self._pause_label = "MB4"
        self._scrubber_hover_u: float | None = None
        self._hint = ControlHint(self)
        self._hint_target = None
        self._hint_elapsed = 0.0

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
        self._pop_times = None
        self._cancel_exit()
        self._reset_hint()
        self._expanded = bool(expanded)
        self._morph_target = 1.0 if self._expanded else 0.0
        if not expanded:
            self._scrubber_hover_u = None
            self._vol_hover_deadline = self._spd_hover_deadline = 0.0
        if instant:
            self._press_pos = self._press_global = self._win_start_pos = None
            self._active_slider = self._scrubber_hover_u = None
            self._dragging_window = self._scrubbing = False
            self._hovered_blob = self._hovered_settings = self._hovered_dismiss = False
            self._face_hover = self._face_press = self._rebound = 0.0
            self._gear_hover = self._close_hover = self._seek_hover = 0.0
            self._vol_hover_deadline = self._spd_hover_deadline = 0.0
            self._vol_hover_t = self._spd_hover_t = 0.0
            self._hovered_btn = self._hovered_slider = None
            self._hover_scales = [0.0] * 5
            self._press_times = [1.0] * 5
            self._morph_t = self._morph_target
            if self._state != "playing":
                self._voice_energy = 0.0
        self.update()

    def popup(self, pop_times: tuple[float, float]):
        self._pop_times = pop_times
        self._pop_elapsed = 0.0
        self._pop_fallback = time.monotonic() + .12
        self._state = "preparing"
        self._voice_energy = self._progress = self._elapsed_s = self._total_s = 0.0
        self._eye_offset = QPointF()
        self.show()
        self.update()

    def dismiss(self):
        if not self.isVisible() or self._exit_motion.state() == QVariantAnimation.Running:
            return
        self._clear_hover()
        self._pop_times = None
        self._scrubbing = self._dragging_window = False
        self._press_pos = self._press_global = self._win_start_pos = self._active_slider = None
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._fold_from = self._morph_t
        self._exit_energy = self._voice_energy
        self._fold_ms = round(250 * self._fold_from)
        self._exit_motion.setDuration(self._fold_ms + 340)
        self._exit_motion.start()

    def _cancel_exit(self):
        self._exit_motion.stop()
        self._exit_t = 0.0
        self.setAttribute(Qt.WA_TransparentForMouseEvents, False)

    def _animate_exit(self, value):
        ms = value * self._exit_motion.duration()
        self._voice_energy = self._exit_energy * (1 - _smooth(ms, 0, 95))
        self._morph_t = self._fold_from * (1 - _smooth(ms, 0, max(1, self._fold_ms)))
        self._exit_t = max(0.0, (ms - self._fold_ms) / 340)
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
            power = max(0.0, target) * self._BAND_GAIN[i]
            self._vis_bands[i] += (math.sqrt(power / (1 + power)) - self._vis_bands[i]) * 0.72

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

    def tick(self, dt: float | None = None, cursor_global: QPointF | None = None,
             *, cue_start: float | None = None) -> None:
        """Advance animations, eye tracking, and hover sliders at ~60 fps."""
        now = time.monotonic()
        if dt is None:
            dt = max(0.001, min(0.05, now - self._last_tick))
        self._last_tick = now
        if self._pop_times:
            # A disabled or unavailable device must never leave a hidden player.
            start = cue_start if cue_start is not None else self._pop_fallback
            self._pop_elapsed = max(self._pop_elapsed, now - start)
            if self._pop_elapsed >= self._pop_times[1] + .235:
                self._pop_times = None

        # All components use the same reversible clock, even on rapid re-clicks.
        step = dt / self._morph_duration
        delta = self._morph_target - self._morph_t
        self._morph_t += max(-step, min(step, delta))

        # Lift quiet syllables above the noise floor. Fast attack catches a
        # consonant in one frame, slower release bridges adjacent audio blocks.
        voiced = max(0.0, self._vis_rms - 0.003) if self._state == "playing" else 0.0
        target = 1.0 - math.exp(-20.0 * voiced)
        tau = 0.010 if target > self._voice_energy else 0.052
        self._voice_energy += (target - self._voice_energy) * (1 - math.exp(-dt / tau))
        if self._voice_energy < 0.015:
            self._voice_energy = 0.0

        # Keep hover and sliders live, but ease the loading curl back to center.
        if cursor_global is None:
            cursor_global = QPointF(QCursor.pos())
        blob_global = QPointF(self.x() + self.BLOB_CX, self.y() + self.BLOB_CY)
        gaze = QPointF()
        if self._state not in BUSY:
            delta = cursor_global - blob_global
            # Look around a shallow dome, easing into the rim without a hard stop.
            gaze = delta * (self._EYE_REACH / math.hypot(165.0, delta.x(), delta.y()))
        self._eye_offset += (gaze - self._eye_offset) * (1 - math.exp(-14.0 * dt))
        if self._eye_offset.manhattanLength() < 0.01:
            self._eye_offset = QPointF()

        hover_ease = 1 - math.exp(-18 * dt)
        self._face_hover += (float(self._hovered_blob) - self._face_hover) * hover_ease
        self._gear_hover += (float(self._hovered_settings) - self._gear_hover) * hover_ease
        self._close_hover += (float(self._hovered_dismiss) - self._close_hover) * hover_ease
        seeking = self._scrubbing or self._scrubber_hover_u is not None
        self._seek_hover += (float(seeking) - self._seek_hover) * hover_ease
        pressed = self._press_pos is not None and not self._dragging_window
        self._face_press += (float(pressed) - self._face_press) * (1 - math.exp(-34 * dt))
        self._rebound = max(0.0, self._rebound - dt / 0.34)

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

        self._tick_hint(dt, cursor_global - QPointF(self.pos()))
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
        half = 2.15 + 1.65 * spread + (self.TRACK_HALF_WIDTH - 3.8) * _smooth(t, 0.4, 0.80)
        bend += 1.4 * self._face_hover * (1 - spread)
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

        self._hovered_slider = None
        # Hover bridges for Volume (3) and Speed (4) sliders
        if self._expanded and self._morph_t > 0.72:
            in_vol = self._hovered_btn == 3 or (self._vol_hover_t > 0.08 and self._slider_hover_zone(3).contains(pos))
            in_spd = self._hovered_btn == 4 or (self._spd_hover_t > 0.08 and self._slider_hover_zone(4).contains(pos))
            if in_vol:
                self._vol_hover_deadline = now + 0.22
                self._hovered_slider = 3
            if in_spd:
                self._spd_hover_deadline = now + 0.22
                self._hovered_slider = 4

        self._scrubber_hover_u = self._scrubber_hit_frac(pos)

        target = self._hover_target()
        if target != self._hint_target:
            self._reset_hint()
        self.setCursor(Qt.PointingHandCursor if target is not None else Qt.ArrowCursor)

    def _hover_target(self):
        if self._hovered_dismiss:
            return "dismiss"
        if self._hovered_settings:
            return "settings"
        if self._scrubber_hover_u is not None:
            return "seek"
        if self._hovered_blob:
            return "face"
        return self._hovered_btn if self._hovered_btn is not None else self._hovered_slider

    def _reset_hint(self):
        self._hint.hide()
        self._hint_target = None
        self._hint_elapsed = 0.0

    def _tick_hint(self, dt, local):
        if (not self.isVisible() or self._scrubbing or self._active_slider
                or self._press_global is not None or self._morph_t != self._morph_target
                or QGuiApplication.mouseButtons() & Qt.LeftButton):
            return
        target = self._hover_target()
        if target is None:
            return
        self._hint_target = target
        self._hint_elapsed += dt
        if self._hint_elapsed < 0.7:
            return

        x, y = self.BLOB_CX - self.BTN_R - 13, self.BLOB_CY
        if target == "dismiss":
            x, y = self.DISMISS_CX - 22, self.DISMISS_CY
            label = ("Stop reading", "", self._read_label)
        elif target == "settings":
            x, y = self.SETTINGS_CX - 24, self.SETTINGS_CY
            label = ("Settings", "Voices, shortcuts and playback")
        elif target == "face":
            x = self.SETTINGS_CX - 24 if self._expanded else self.BLOB_CX - self.RING_R - 12
            action = "Collapse player" if self._expanded else "Expand player"
            title = _BUSY_LABEL.get(self._state, action)
            detail = "Drag to move"
            if self._state in BUSY:
                detail = f"{action}  ·  Drag to move"
            elif self._total_s > 0:
                detail += f"  ·  {format_mmss(self._elapsed_s)} elapsed  ·  {format_mmss(self._total_s - self._elapsed_s)} left"
            label = (title, detail)
        elif target == "seek":
            y = local.y()
            x = self.SETTINGS_CX - 24 if y < 90 else x
            label = (f"Seek to {format_mmss(self._scrubber_hover_u * self._total_s)}"
                     if self._total_s else "Drag to seek",)
        else:
            y = self.BTN_START_Y + target * self.BTN_STEP_Y
            # Keep the horizontal slider and its hover bridge unobstructed.
            if target in (3, 4):
                x = self._slider_rect(target).left() - 12
            label = self._button_hint(target)
        alternate = self.CANVAS_W if target == "seek" else self.TRACK_X + 18
        self._hint.present(self.mapToGlobal(QPointF(x, y).toPoint()), self.x() + int(alternate), *label)

    def _button_hint(self, index):
        if index == 0:
            if self._state in BUSY:
                return (_BUSY_LABEL[self._state],)
            if self._state == "finished" or (self._state == "paused" and self._progress >= 1):
                title = "Replay from start"
            else:
                title = "Pause reading" if self._state == "playing" else "Resume reading"
            return (title, "", self._pause_label)
        if index == 1:
            return {
                "word": ("Word highlighting", "Click to highlight sentences"),
                "sentence": ("Sentence highlighting", "Click to turn highlighting off"),
                "off": ("Highlighting off", "Click to highlight words"),
            }[self._highlight_mode]
        if index == 2:
            return (("Auto-scroll on", "Click to stop following the text") if self._auto_scroll
                    else ("Auto-scroll off", "Click to follow the text"))
        if index == 3:
            action = "unmute" if self._muted else "mute"
            return ("Muted" if self._muted else f"Volume  {self._volume:.0%}", f"Click to {action} or drag the slider")
        return (f"Reading speed  {_format_speed(self._speed)}", "Click to cycle or drag the slider")

    # ---------------- Mouse events ----------------

    def enterEvent(self, event):
        self._update_hover_state(event.position())

    def hideEvent(self, event):
        self._pop_times = None
        self._cancel_exit()
        self._clear_hover()
        super().hideEvent(event)

    def mousePressEvent(self, event) -> None:
        if self._exit_motion.state() == QVariantAnimation.Running or event.button() != Qt.MouseButton.LeftButton:
            return
        self._reset_hint()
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
            self._face_press = max(self._face_press, 0.6)
            self._rebound = 0.0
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
            self._update_hover_state(event.position())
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
                self._rebound = 1.0
                self.set_expanded(not self._expanded)

    def leaveEvent(self, _event) -> None:
        self._clear_hover()

    def _clear_hover(self):
        self._reset_hint()
        self._hovered_blob = False
        self._hovered_dismiss = False
        self._hovered_settings = False
        self._hovered_btn = self._hovered_slider = None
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

    def _paint_popup(self, p):
        # The face springs up on the first pop. The ring slips out from
        # behind it on the second, with a small recoil as they settle.
        first, second = self._pop_times
        t = self._pop_elapsed
        a, b = t - first, t - second
        rise = 1 - (1 - _smooth(t, 0, first + .064)) ** 2
        lift = math.sin(math.pi * _smooth(a, -.012, .088))
        bounce = math.sin(math.pi * _smooth(b, -.016, .120))
        settle = math.sin(math.pi * _smooth(b, .083, .212))
        center = QPointF(self.BLOB_CX, self.BLOB_CY)

        p.save()
        p.translate(center)
        ring = .56 + .44 * _smooth(b, -.040, .044) + .12 * bounce - .034 * settle
        p.scale(ring, ring)
        p.translate(-center)
        p.setOpacity(_smooth(b, -.040, .024))
        self._paint_scrubber(p)
        p.restore()

        p.save()
        p.translate(center + QPointF(0, 9 * (1 - rise) - 2 * lift - 1.6 * bounce))
        p.scale(rise * (.90 + .10 * _smooth(b, 0, .100) + .14 * lift + .10 * bounce - .025 * settle),
                rise * (.86 + .14 * _smooth(b, 0, .100) + .24 * lift + .16 * bounce - .035 * settle))
        p.translate(-center)
        self._paint_blob(p)
        p.restore()
        self._paint_time(p, opacity=_smooth(b, .04, .20))

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        if self._pop_times:
            self._paint_popup(p)
            p.end()
            return
        if self._exit_t > 0:
            # Squash down, spring up and tuck into the center of the ring.
            t = self._exit_t
            squeeze = math.sin(math.pi * _smooth(t, 0, .58))
            lift = _smooth(t, .27, .85)
            scale = 1 - _smooth(t, .37, 1)
            p.translate(self.BLOB_CX, self.BLOB_CY + 4 * squeeze - 11 * lift)
            p.scale(scale * (1 + .12 * squeeze), scale * (1 - .19 * squeeze + .16 * lift))
            p.translate(-self.BLOB_CX, -self.BLOB_CY)
            p.setOpacity(1 - _smooth(t, .68, 1))
        self._paint_scrubber(p)
        if self._exit_motion.state() != QVariantAnimation.Running:
            self._paint_time(p)
        if self._morph_t > 0.4:
            for idx in range(5):
                self._paint_control_button(p, idx)
            self._paint_slider(p, 3, self._vol_hover_t, 0.0 if self._muted else self._volume)
            self._paint_slider(p, 4, self._spd_hover_t, (self._speed - 0.5) / 2.0)
            self._paint_companions(p)
        self._paint_blob(p)
        p.end()

    def _timer_label(self, target=None) -> str:
        prefix = "~" if not self._is_exact else ""
        total = f"{prefix}{format_mmss(self._total_s)}" if self._total_s > 0 else "--:--"
        # Count completed seconds, then match the rounded duration at the end.
        elapsed = self._total_s if self._elapsed_s >= self._total_s else int(self._elapsed_s)
        if target is not None:
            elapsed = target * self._total_s
        return f"{format_mmss(elapsed)}/{total}"

    def _paint_time(self, p: QPainter, opacity=1.0) -> None:
        t = self._morph_t
        color = QColor("#788bd4")
        p.save()
        if t < 0.24:
            fade = _smooth(t, 0.0, 0.24)
            p.setOpacity(opacity * (1.0 - fade))
            p.translate(self.BLOB_CX, self.BLOB_CY)
            p.scale(1 + .06 * fade, 1 + .06 * fade)
            p.fillPath(_timer_arc(self._timer_label(), self.RING_R + 9), color)
        elif t > 0.78:
            font = QFont("Segoe UI")
            font.setPixelSize(15)
            font.setBold(True)
            p.setPen(color)
            fade = _smooth(t, 0.78, 0.98)
            p.setOpacity(fade)
            left = self.TRACK_X + 11.0
            y = self.TRACK_BOT_Y - 6.0 + 6 * (1 - fade)
            target = self._progress if self._scrubbing else self._scrubber_hover_u
            label = self._timer_label(target)
            if target is not None and self._total_s > 0:
                pts = self.scrubber_curve_points()
                index = target * (len(pts) - 1)
                k = min(int(index), len(pts) - 2)
                y = pts[k].y() + (pts[k + 1].y() - pts[k].y()) * (index - k) - 10
            width = self.CANVAS_W - left - 2
            text_width = QFontMetricsF(font).horizontalAdvance(label)
            if text_width > width:
                font.setPixelSize(int(15 * width / text_width))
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
            p.fillPath(ribbon(self._buffered_frac).intersected(base), QColor("#536080"))
        if self._progress > 0:
            played = ribbon(self._progress)
            if self._progress > 0.93 and slash > 0:
                played = played.intersected(base) if self._progress < 1.0 else base
            p.fillPath(played, self.PLAYED)
        if 0 < self._progress < 1:
            # A bright center and dark rim also mark the boundary on white pages.
            end = self._progress * last
            k = min(int(end), last - 1)
            head = pts[k] + (pts[k + 1] - pts[k]) * (end - k)
            radius = 2.6 + 1.5 * slash + 1.65 * self._seek_hover
            p.save()
            p.setPen(self._stroke(QColor("#363d87"), 1.35))
            p.setBrush(self.HEAD)
            p.drawEllipse(head, radius, radius)
            p.restore()

    def _gaze_offset(self) -> QPointF:
        return self._eye_offset * (1 - _smooth(self._exit_t, 0, .28))

    def _eye_path(self) -> QPainterPath:
        """Project the pupil and the speaking silhouette onto the same shallow curve."""
        energy = self._voice_energy
        rest_radius = 7.5
        # Foreshorten only along the gaze. The perpendicular diameter stays
        # full size and the projection becomes identity at the center.
        gaze = self._gaze_offset() / self._EYE_REACH
        x, y = gaze.x(), gaze.y()
        tilt = 0.15
        project = QTransform(1 - tilt * x * x, -tilt * x * y,
                             -tilt * x * y, 1 - tilt * y * y, 0, 0)
        core = QPainterPath()
        core.addEllipse(QPointF(), rest_radius, rest_radius)
        core = project.map(core)
        if energy == 0:
            return core

        # Open the silhouette on soft voices, leaving a wide range of motion
        # for the tips on loud vowels. No independent idle or loading wobble.
        opening = 1.0 - (1.0 - energy) ** 4
        points = []
        for x, y, band in self._EYE_CONTOUR:
            length = math.hypot(x, y)
            direction = QPointF(x / length, y / length)
            if band is None:
                radius = length * (0.98 + energy * 0.21)
            else:
                level = max(0.0, min(1.0, self._vis_bands[band]))
                radius = length * 0.78 + 1.6 + energy * 3.1 + 6.8 * level
            radius = 6.2 + opening * (min(20.0, radius) - 6.2)
            # The long tips wrap away faster than the core. Anchor the bend
            # at the pupil's edge so quiet syllables emerge without a seam.
            bend = 0.0085 * (radius ** 2 - rest_radius ** 2)
            points.append(project.map(direction * radius) - gaze * bend)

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
        path.addPath(core)
        return path

    def _paint_blob(self, p: QPainter) -> None:
        center = QPointF(self.BLOB_CX, self.BLOB_CY)
        p.save()
        p.translate(center)
        bounce = math.sin((1 - self._rebound) * math.tau) * self._rebound ** 2
        size = 1 + 0.055 * self._face_hover - 0.11 * self._face_press
        p.scale(size + 0.095 * bounce, size + 0.045 * bounce)
        p.setBrush(self.FACE.lighter(round(100 + 7 * self._face_hover)))
        p.drawEllipse(QPointF(), self.BLOB_R, self.BLOB_R)
        blink = _smooth(self._exit_t, .08, .37)
        p.translate(self._gaze_offset())
        ink = self.VISUALIZER.darker(round(100 + 29 * self._voice_energy))
        if blink and not self._voice_energy:
            # Bend the closed eyelid into a tiny happy arc as the face lifts.
            width = 7.5 + blink
            height = 7.5 - 5.8 * blink
            arch = 5.5 * blink
            lid = QPainterPath(QPointF(-width, arch / 2))
            lid.cubicTo(-width, -height * 1.33 - arch, width, -height * 1.33 - arch, width, arch / 2)
            lid.cubicTo(width, height * 1.33 - arch, -width, height * 1.33 - arch, -width, arch / 2)
            p.fillPath(lid, ink)
            p.restore()
            return
        if self._state in BUSY:
            draw_loading_eye(p, (self._last_tick % 1) * 360, scale=.65)
            p.restore()
            return
        p.fillPath(self._eye_path(), QColor("#ac364b") if self._state == "error" else ink)
        p.restore()

    @staticmethod
    def _stroke(color: QColor, width: float) -> QPen:
        return QPen(color, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)

    def _paint_companions(self, p: QPainter) -> None:
        for gear, x, y, r, hover in (
            (False, self.DISMISS_CX, self.DISMISS_CY, self.DISMISS_R, self._close_hover),
            (True, self.SETTINGS_CX, self.SETTINGS_CY, self.SETTINGS_R, self._gear_hover),
        ):
            # The trailing end passes the gear first and the close button last.
            t = (self._morph_t - (0.56 if gear else 0.68)) / 0.26
            if t <= 0:
                continue
            p.save()
            p.translate(x, y)
            scale = _ease_out_back(t) * (1.0 + 0.115 * hover)
            p.scale(scale, scale)
            target = QColor("#387ed1" if gear else "#ce566b")
            p.setBrush(QColor(*(round(a + (b - a) * hover)
                                for a, b in zip(self.COMPANION.getRgb(), target.getRgb()))))
            p.drawEllipse(QPointF(), r, r)
            p.setPen(self._stroke(QColor("#ffffff"), 2.0 if gear else 1.8))
            if gear:
                p.scale(1.27, 1.27)
                p.rotate(45 * (1 - _smooth(t, 0, 1)) + 35 * hover)
                p.drawEllipse(QPointF(), 3.05, 3.05)
                for _ in range(8):
                    p.drawLine(QPointF(0, 3.25), QPointF(0, 4.35))
                    p.rotate(45)
            else:
                p.rotate(-12 * hover)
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
        bounce = -0.19 * math.sin(math.tau * press) * (1 - press) ** 1.4
        scale = r / self.BTN_R * (1.0 + 0.095 * self._hover_scales[idx] + bounce)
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
