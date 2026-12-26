"""Main Qt controller with dual follow-along modes: On-Screen Flow (default) and Popup Reader Window."""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import replace

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import QApplication

from .audio_player import EarconPlayer, SegmentAudioPlayer
from .config import SETTINGS_PATH, ReaderSettings, format_trigger_label, load_settings, save_settings
from .screen_locator import (
    LocateResult,
    PassageContext,
    capture_window_image,
    get_foreground_root_hwnd,
    get_window_logical_rect,
    is_window_valid_and_visible,
    locate_segments_in_image,
    scroll_dragging,
    scroll_input_busy,
    send_smooth_scroll,
)
from .scroll_tracker import PageFollow, ScrollTracker, WheelGlide
from .startup import set_startup_enabled
from .text_capture import capture_selected_text
from .text_segments import TextSegment, segment_text
from .tts_engine import SynthesisSession, VelvetEngine
from .win_hooks import GlobalInputHook
from .ui.blob_widget import BlobWidget
from .ui.highlight_overlay import InPlaceHighlightOverlay
from .ui.reader_overlay import ReaderOverlayWidget
from .ui.settings_dialog import SettingsDialog
from .ui.tray import ReaderTray
from .ui.welcome import WelcomeDialog

log = logging.getLogger("velvi.controller")

_SAMPLE_TEXT = "Hi, I'm Velvi. Select a few lines on your screen, and I'll read them aloud. Watch the words light up as I speak."


class ReaderController(QObject):
    """Coordinates hooks, capture, engine, audio player, blob, dual overlays, and tray."""

    _sig_pause_toggle = Signal()
    _sig_read_trigger = Signal()
    _sig_engine_status = Signal(str, str)
    _sig_engine_progress = Signal(int)
    _sig_captured_text = Signal(str)
    _sig_synth_error = Signal(int, str)
    _sig_playback_finished = Signal()
    _sig_scroll_activity = Signal(int)
    _sig_word_click_seek = Signal(int, int)
    _sig_locate_done = Signal(int, int, object)  # (session_id, locate_seq, (result, tracker))

    def __init__(self, app: QApplication, parent=None):
        super().__init__(parent)
        self.app = app
        self.settings: ReaderSettings = load_settings()
        try:
            set_startup_enabled(self.settings.start_with_windows)
        except Exception as exc:
            log.warning("Could not sync Windows startup registry key: %s", exc)

        self.engine = VelvetEngine()
        self.earcons = EarconPlayer(enabled=self.settings.earcons_enabled)
        self.player = SegmentAudioPlayer(
            volume=self.settings.volume,
            muted=self.settings.muted,
            speed=self.settings.speed,
            on_need_segment=self._on_need_segment,
            on_finished=lambda: self._sig_playback_finished.emit(),
        )

        self._session_counter = 0
        self._locate_seq = 0
        self._active_session: SynthesisSession | None = None
        self._voice_to_remember: str | None = None
        self._active_segments: list[TextSegment] = []
        self._flat_index_map: dict[tuple[int, int], int] = {}
        self._ui_active = False
        self._capturing = False
        self._settings_dlg: SettingsDialog | None = None
        self._engine_loading = False
        self._engine_status = ("loading", "Starting Velvi…")
        self._engine_progress = -1
        self._loading_config = None
        self._welcome: WelcomeDialog | None = None
        self._pending_read: tuple[str, bool] | None = None

        # Pre-capture & in-place highlight tracking
        self._pending_host_hwnd: int = 0
        self._pending_cursor: QPointF | None = None
        self._selection_hint: QPointF | None = None
        self._host_hwnd: int = 0
        self._host_rect: QRectF | None = None
        self._word_rects_logical: dict[tuple[int, int], QRectF] = {}
        self._min_flat_idx: int | None = None
        self._max_flat_idx: int | None = None
        self._manual_scroll_until: float = 0.0
        self._last_auto_scroll_ts: float = 0.0
        self._fruitless_auto_scrolls: int = 0
        self._follow = PageFollow()
        self._glide: WheelGlide | None = None
        self._passage_context: PassageContext | None = None
        self._drag_y: float | None = None
        self._locating: bool = False
        self._tracker: ScrollTracker | None = None
        self._check_motion_at = 0.0
        self._scroll_origin: ScrollTracker | None = None
        self._retry_empty = 0
        self._auto_reference = None
        self._last_tick_ts: float = time.monotonic()

        # Thread-safe physical-pixel hit-test snapshot for instant WM_LBUTTONDOWN click-to-seek
        self._hit_lock = threading.Lock()
        self._hit_enabled = False
        self._hit_host_hwnd = 0
        self._hit_blob_phys: tuple[float, float, float, float] | None = None
        self._hit_rects_phys: list[tuple[int, int, float, float, float, float]] = []

        # UI Widgets
        self.blob = BlobWidget()
        self.blob.set_trigger_labels(
            format_trigger_label(self.settings.read_trigger, short=True),
            format_trigger_label(self.settings.pause_trigger, short=True),
        )
        self.inplace_overlay = InPlaceHighlightOverlay()
        self.popup_overlay = ReaderOverlayWidget()
        self.inplace_overlay.set_appearance(self.settings)
        self.popup_overlay.set_appearance(self.settings)
        self.popup_overlay.set_font_size(self.settings.reader_font_size)
        self.tray = ReaderTray(
            highlight_mode=self.settings.highlight_mode,
            auto_scroll=self.settings.auto_scroll,
            start_with_windows=self.settings.start_with_windows,
            follow_style=self.settings.follow_style,
        )

        # Internal signals
        self._sig_pause_toggle.connect(self._handle_pause_toggle)
        self._sig_read_trigger.connect(self._handle_read_trigger)
        self._sig_engine_status.connect(self._engine_status_changed)
        self._sig_engine_progress.connect(self._engine_progress_changed)
        self._sig_captured_text.connect(self._on_text_captured)
        self._sig_synth_error.connect(self._on_synth_error)
        self._sig_playback_finished.connect(self._on_playback_finished)
        self._sig_scroll_activity.connect(self._on_manual_scroll)
        self._sig_word_click_seek.connect(self._on_word_clicked)
        self._sig_locate_done.connect(self._on_locate_done)

        # Blob signals
        self.blob.play_pause_clicked.connect(self._toggle_pause)
        self.blob.dismiss_clicked.connect(lambda: self.stop_reading(play_earcon=True))
        self.blob.settings_clicked.connect(self._open_settings)
        self.blob.highlight_cycle_clicked.connect(self._cycle_highlight_mode)
        self.blob.auto_scroll_toggled.connect(self._toggle_auto_scroll)
        self.blob.mute_toggled.connect(self._toggle_mute)
        self.blob.volume_changed.connect(self._set_volume)
        self.blob.speed_changed.connect(self._set_speed)
        self.blob.seek_requested.connect(self._seek_to_fraction)
        self.blob.position_committed.connect(self._save_blob_pos)

        # Popup overlay signals
        self.popup_overlay.word_clicked.connect(self._on_word_clicked)
        self.popup_overlay.hide_requested.connect(lambda: self._set_highlight_mode("off"))
        self.popup_overlay.geometry_committed.connect(self._save_reader_rect)

        # Tray signals
        self.tray.open_settings_requested.connect(self._open_settings)
        self.tray.welcome_requested.connect(self._show_welcome)
        self.tray.highlight_mode_selected.connect(self._set_highlight_mode)
        self.tray.follow_style_selected.connect(self._set_follow_style)
        self.tray.auto_scroll_toggled.connect(self._set_auto_scroll)
        self.tray.startup_toggled.connect(self._set_start_with_windows)
        self.tray.test_read_requested.connect(lambda: self.start_reading(_SAMPLE_TEXT, is_sample=True))
        self.tray.reload_engine_requested.connect(self._preload_engine_async)
        self.tray.quit_requested.connect(self.shutdown)

        # 60 fps UI timer (ONLY active while reading UI is open -> 0% CPU when idle!)
        self._ui_timer = QTimer(self)
        self._ui_timer.setInterval(16)
        self._ui_timer.timeout.connect(self._on_ui_tick)

        # Leave enough time for the stop fade and a quick replay, then stop
        # requesting silent audio blocks from the sound device.
        self._release_audio = QTimer(self)
        self._release_audio.setSingleShot(True)
        self._release_audio.setInterval(1500)
        self._release_audio.timeout.connect(self.player.release_idle_stream)

        # Apply every slider movement to playback, but persist only the final value.
        self._slider_save = QTimer(self)
        self._slider_save.setSingleShot(True)
        self._slider_save.timeout.connect(self._save_sliders)
        self._slider_retries = 0

        # Debounced scroll/resize re-locate timer for On-Screen Flow
        self._relocate_timer = QTimer(self)
        self._relocate_timer.setSingleShot(True)
        self._relocate_timer.setInterval(180)
        self._relocate_timer.timeout.connect(self._trigger_relocate)

        # Global Win32 hooks
        self.hooks = GlobalInputHook(
            on_pause_toggle=lambda: self._sig_pause_toggle.emit(),
            on_read_trigger=lambda: self._sig_read_trigger.emit(),
            is_active_fn=lambda: self._ui_active or self._pending_read is not None,
            read_trigger=self.settings.read_trigger,
            pause_trigger=self.settings.pause_trigger,
            read_swallow_mode=self.settings.read_swallow_mode,
            on_scroll_activity=self._sig_scroll_activity.emit,
            check_word_click_fn=self._hit_test_word_phys,
            on_word_click_seek=lambda si, wi: self._sig_word_click_seek.emit(si, wi),
        )

    def _ready_status_text(self) -> str:
        norm_lbl = "GPU" if self.engine.normalizer_is_gpu else "CPU"
        r_lbl = format_trigger_label(self.settings.read_trigger, short=True)
        p_lbl = format_trigger_label(self.settings.pause_trigger, short=True)
        return f"Ready ({r_lbl} read · {p_lbl} pause · Norm {norm_lbl})"

    def start(self) -> None:
        self.tray.show()
        self.hooks.start()
        log.info(
            "Hooks active (read=%s, pause=%s, swallow=%s, style=%s) | Tray active",
            self.settings.read_trigger,
            self.settings.pause_trigger,
            self.settings.read_swallow_mode,
            self.settings.follow_style,
        )
        log.info("Smooth page centering loaded (auto-scroll=%s, return delay=%.1fs).",
                 self.settings.auto_scroll, self.settings.scroll_return_delay)
        self._preload_engine_async()
        if not SETTINGS_PATH.is_file():
            self._show_welcome()

    def _show_welcome(self, *, background=False):
        if self._welcome is None:
            dlg = WelcomeDialog(self.settings, compact=background and bool(self._pending_read))
            dlg.finished.connect(self._welcome_closed)
            dlg.shortcuts_requested.connect(self._open_shortcuts)
            dlg.sample_requested.connect(lambda: self.start_reading(_SAMPLE_TEXT, is_sample=True))
            dlg.retry_requested.connect(self._preload_engine_async)
            dlg.cancel_requested.connect(self._cancel_pending_read)
            self._welcome = dlg
            self._sync_welcome()
            dlg.setAttribute(Qt.WA_ShowWithoutActivating, background)
            dlg.show()
        if not background:
            self._welcome.raise_()
            self._welcome.activateWindow()

    def _sync_welcome(self):
        if self._welcome is not None:
            self._welcome.set_status(*self._engine_status, self._engine_progress, self._pending_read is not None)

    def _welcome_closed(self):
        self._welcome = None
        self._pending_read = None
        # A new install has no preferences yet. Never overwrite existing ones.
        if not SETTINGS_PATH.is_file():
            try:
                save_settings(self.settings)
            except OSError:
                log.warning("Could not save first-run settings", exc_info=True)

    def _open_shortcuts(self):
        self._open_settings()
        self._settings_dlg.show_shortcuts()

    def _cancel_pending_read(self):
        self._pending_read = None
        if self._welcome and self._welcome.compact:
            self._welcome.reject()
        else:
            self._sync_welcome()

    def _engine_progress_changed(self, percent: int):
        self._engine_progress = percent
        self._sync_welcome()

    def _engine_status_changed(self, status: str, text: str) -> None:
        if status != "loading" and self._loading_config is not None:
            previous = self._loading_config
            self._loading_config = None
            current = self._engine_config()
            if previous != current:
                # A shortcut/voice choice can be saved while loading. Apply
                # the newest voice without paying for another full preload.
                voice_only = (status == "idle" and
                              all(previous[k] == current[k] for k in current if k != "voice"))
                self._preload_engine_async(voice_only=voice_only)
                return
        self._engine_loading = status == "loading"
        self._engine_status = (status, text)
        if status == "error":
            self._pending_read = None
        self._sync_welcome()
        if self._settings_visible():
            self._settings_dlg.set_engine_loading(self._engine_loading)
        self.tray.set_status(status, text)
        if status == "idle" and self._pending_read:
            raw_text, is_sample = self._pending_read
            self._pending_read = None
            self.start_reading(raw_text, is_sample)
        elif self._ui_active and self._active_session is None:
            if status == "idle":
                self._begin_synthesis()
            elif status == "error":
                self._on_synth_error(self._session_counter, text)

    def _engine_config(self):
        s = self.settings
        return dict(voice=s.voice, flow_gain=s.flow_gain, cpu_threads=s.cpu_threads, codec=s.codec)

    def _preload_engine_async(self, *, voice_only=False) -> None:
        if self._loading_config is not None:
            return
        config = self._loading_config = self._engine_config()
        self._engine_progress = -1
        self._engine_status_changed("loading", "Switching voice…" if voice_only else "Getting your voice ready…")

        def worker() -> None:
            try:
                if voice_only:
                    self.engine.switch_voice(config["voice"])
                else:
                    self.engine.load(
                        **config,
                        on_status=lambda msg: self._sig_engine_status.emit("loading", msg),
                        on_progress=self._sig_engine_progress.emit,
                    )
                self._sig_engine_status.emit("idle", self._ready_status_text())
            except Exception as exc:
                log.exception("Engine preload failed: %s", exc)
                self._sig_engine_status.emit("error", f"Load error: {exc}")

        threading.Thread(target=worker, name="VelviPreload", daemon=True).start()

    # ---------------- Hook handlers ----------------

    def _handle_pause_toggle(self) -> None:
        log.info("Pause trigger fired (ui_active=%s).", self._ui_active)
        if not self._ui_active:
            return
        self._toggle_pause()

    def _handle_read_trigger(self) -> None:
        log.info("Read trigger fired (ui_active=%s, capturing=%s).", self._ui_active, self._capturing)
        if self._pending_read:
            self._cancel_pending_read()
            return
        if self._ui_active:
            self.stop_reading(play_earcon=True)
            return
        if self._capturing:
            return
        if not self.engine.ready and not self._engine_loading:
            self._show_welcome()
            return
        self._capturing = True
        self._pending_host_hwnd = get_foreground_root_hwnd()
        self._pending_cursor = QPointF(QCursor.pos())
        source = self._pending_host_hwnd

        def capture_worker() -> None:
            text = ""
            try:
                text = capture_selected_text(source)
            except Exception:
                log.exception("Selection capture failed")
            finally:
                self._sig_captured_text.emit(text)

        threading.Thread(target=capture_worker, name="VelviCapture", daemon=True).start()

    def _on_text_captured(self, text: str) -> None:
        self._capturing = False
        if not text or not text.strip():
            log.debug("Read trigger pressed with no selected text; ignoring.")
            return
        self.start_reading(text, is_sample=False)

    # ---------------- Reading lifecycle ----------------

    def start_reading(self, raw_text: str, is_sample: bool = False) -> None:
        if self._engine_loading or not self.engine.ready:
            if self._engine_loading:
                self._pending_read = (raw_text, is_sample)
            self._show_welcome(background=not is_sample)
            self._sync_welcome()
            return
        if self._welcome is not None:
            self._welcome.accept()
        segments = segment_text(raw_text)
        if not segments:
            return

        if self._active_session is not None:
            self._active_session.cancel()
            self._active_session = None

        self._session_counter += 1
        sid = self._session_counter
        self._ui_active = True
        self._active_segments = segments
        self._flat_index_map = {}
        fi = 0
        for s in segments:
            for wi in range(len(s.words)):
                self._flat_index_map[(s.index, wi)] = fi
                fi += 1

        self._reset_mapping()
        self._follow = PageFollow()
        self._passage_context = None
        self._drag_y = None
        self._auto_reference = None
        self._retry_empty = 0
        self._last_auto_scroll_ts = 0.0
        self._manual_scroll_until = 0.0
        self._fruitless_auto_scrolls = 0
        self._clear_hit_snapshot()

        self._release_audio.stop()
        self.player.start_session(segments, sid, start_cue=self.earcons.start_pcm if self.earcons.enabled else None)

        # Always show floating compact blob
        self.blob.set_expanded(False, instant=True)
        self.blob.clamp_to_screen(tuple(self.settings.blob_pos) if self.settings.blob_pos else None)
        self.blob.popup(self.earcons.pop_times)

        self._host_hwnd = 0 if is_sample else self._pending_host_hwnd
        self._selection_hint = None if is_sample else self._pending_cursor
        self._pending_cursor = self._selection_hint
        self._host_rect = None

        if self.settings.highlight_mode == "off" or self._settings_visible():
            self.inplace_overlay.hide()
            self.popup_overlay.hide()
        elif self.settings.follow_style == "on_screen" and not is_sample and self._host_hwnd:
            self.popup_overlay.hide()
            self.inplace_overlay.clear_rects()
            self.inplace_overlay.set_active(self.settings.highlight_mode, 0, -1)
            self.inplace_overlay.show()
            # Let the source repaint the cleared selection before taking OCR pixels.
            self._relocate_timer.start(60)
        else:
            self.inplace_overlay.hide()
            self.popup_overlay.set_segments(segments)
            self.popup_overlay.set_status("preparing")
            self.popup_overlay.place_near_blob(self.blob, self.settings.reader_rect)
            self.popup_overlay.show()

        self._last_tick_ts = time.monotonic()
        self._ui_timer.start()
        self.tray.set_status("preparing", "Preparing speech…")

        self._begin_synthesis()

    def _begin_synthesis(self):
        # Preloading, cloning and Settings previews never enter the reading history.
        self._voice_to_remember = self.engine.voice_source
        session = SynthesisSession(
            engine=self.engine,
            session_id=self._session_counter,
            segments=self._active_segments,
            on_segment_ready=self._on_segment_ready,
            smooth_speech=self.settings.soften_sibilance,
            on_error=lambda s_id, msg: self._sig_synth_error.emit(s_id, msg),
        )
        self._active_session = session
        snap = self.player.get_timeline()
        if snap["active_seg"] > 0 and snap["state"] != "finished":
            session.prioritize(snap["active_seg"])
        session.start()

    def _replace_reading_voice(self):
        self._voice_to_remember = None
        # Saving a voice invalidates every cached clip, including replay and
        # speed-adjusted audio. An old worker may still be aligning its last
        # sentence, so give the replacement independent word timings.
        snap = self.player.get_timeline()
        if self._active_session is not None:
            self._active_session.cancel()
            self._active_session = None
        self._session_counter += 1
        self._active_segments = [
            replace(s, words=[replace(w) for w in s.words],
                    estimated_duration_s=s.duration_s, actual_duration_s=None)
            for s in self._active_segments
        ]
        self.player.stop()
        self.player.start_session(self._active_segments, self._session_counter, resume_from=snap)
        self._pending_cursor = self._selection_hint

    def stop_reading(self, play_earcon: bool = False) -> None:
        self._voice_to_remember = None
        if play_earcon and self._ui_active:
            self.earcons.play_stop()
        if self._active_session is not None:
            self._active_session.cancel()
            self._active_session = None
        self._relocate_timer.stop()
        self.player.stop()
        self._release_audio.start()
        self._ui_active = False
        self._ui_timer.stop()
        self._active_segments = []
        self._passage_context = None
        self._flat_index_map.clear()
        self._reset_mapping()
        self.blob.dismiss()
        self.inplace_overlay.clear_rects()
        self.inplace_overlay.hide()
        self.popup_overlay.hide()
        self.popup_overlay.set_segments([])
        if self.engine.ready:
            self.tray.set_status("idle", self._ready_status_text())

    # ---------------- In-Place OCR Locator ----------------

    def _settings_visible(self) -> bool:
        return self._settings_dlg is not None and self._settings_dlg.isVisible()

    def _suspend_follow(self) -> None:
        # Invalidate outstanding OCR as well as the pixels and mouse hook.
        self._reset_mapping()
        self._drag_y = None
        self._auto_reference = None
        self._fruitless_auto_scrolls = 0
        self.inplace_overlay.hide()
        self.popup_overlay.hide()

    def _clear_hit_snapshot(self) -> None:
        with self._hit_lock:
            self._hit_enabled = False
            self._hit_rects_phys = []
            self._hit_blob_phys = None
            self._hit_host_hwnd = 0

    def _update_hit_snapshot(
        self,
        phys_map: dict[tuple[int, int], tuple[float, float, float, float]] | None = None,
    ) -> None:
        screen = QGuiApplication.screenAt(self.blob.geometry().center()) or QGuiApplication.primaryScreen()
        dpr = float(screen.devicePixelRatio() or 1.0)
        bg = self.blob.geometry()
        origin = screen.geometry().topLeft()
        blob_phys = (origin.x() + (bg.x() - origin.x()) * dpr,
                     origin.y() + (bg.y() - origin.y()) * dpr, bg.width() * dpr, bg.height() * dpr)
        settings_open = self._settings_visible()

        with self._hit_lock:
            self._hit_host_hwnd = self._host_hwnd
            self._hit_blob_phys = blob_phys
            if phys_map is not None:
                self._hit_rects_phys = [
                    (si, wi, x, y, w, h) for (si, wi), (x, y, w, h) in phys_map.items()
                ]
            self._hit_enabled = (
                self._ui_active
                and self.settings.follow_style == "on_screen"
                and self.settings.highlight_mode != "off"
                and not settings_open
                and bool(self._hit_rects_phys)
            )

    def _hit_test_word_phys(self, pt_x: int, pt_y: int) -> tuple[int, int] | None:
        """Ultra-fast (<0.02 ms) physical-pixel hit test called directly from WH_MOUSE_LL."""
        with self._hit_lock:
            if not self._hit_enabled or not self._hit_rects_phys:
                return None
            bp = self._hit_blob_phys
            if bp is not None and (bp[0] <= pt_x <= bp[0] + bp[2]) and (bp[1] <= pt_y <= bp[1] + bp[3]):
                return None
            rects = self._hit_rects_phys
            host_hwnd = self._hit_host_hwnd
        if host_hwnd and get_foreground_root_hwnd() != host_hwnd:
            return None
        for si, wi, x, y, w, h in rects:
            if (x - 4.0) <= pt_x <= (x + w + 4.0) and (y - 3.0) <= pt_y <= (y + h + 3.0):
                return (si, wi)
        return None

    def _reset_mapping(self) -> None:
        self._glide = None
        self._locate_seq += 1
        self._locating = False
        self._tracker = None
        self._scroll_origin = None
        self._relocate_timer.stop()
        self._word_rects_logical.clear()
        self._min_flat_idx = self._max_flat_idx = None
        self._clear_hit_snapshot()
        self.inplace_overlay.clear_rects()

    def _scroll_started(self, glide: WheelGlide | None = None) -> None:
        # Hide both the spoken word and hover outline. A previous lock is
        # only a hint for matching duplicate passages after scrolling stops.
        origin = self._tracker or self._scroll_origin
        self._reset_mapping()
        self._scroll_origin = origin
        self._retry_empty = 0
        self._glide = glide
        if glide is None:
            self._relocate_timer.start(180)

    def _advance_glide(self, now: float, cursor: QPointF, snap: dict) -> None:
        glide = self._glide
        if glide is None:
            return
        follow = self._follow
        if snap["state"] == "playing" and self.settings.auto_scroll and self._host_rect is not None and follow.anchor is not None:
            origin = self._scroll_origin
            key = (snap["active_seg"], snap["active_word"])
            rect = origin.result.word_rects.get(key) if origin else None
            reached = False
            if (glide.recovering and rect is not None and abs(glide.total) > 360
                    and glide.delivered and now >= glide.next_sample and len(origin.samples) >= 3):
                # Some of the manual wheel input can be lost against a page
                # boundary. Brake when the original glyphs reach the midpoint.
                glide.next_sample = now + 0.065
                cap = capture_window_image(self._host_hwnd)
                shift = origin.measure(cap) if cap else None
                if shift is not None:
                    remaining = self._host_rect.center().y() - rect.center().y() - shift / origin.scale
                    reached = (remaining if glide.total > 0 else -remaining) <= rect.height()
            if not reached and glide.delivered != glide.total:
                delta = glide.advance(now)
                if not delta:
                    return
                if send_smooth_scroll(self._host_hwnd, self._host_rect, delta, cursor, follow.anchor, glide.native):
                    glide.delivered += delta
                    if glide.delivered != glide.total:
                        return
                    if (not glide.prior and not glide.recovering and not glide.whole_ticks
                            and abs(glide.total) >= 100 and rect is not None):
                        glide.next_sample = now + 0.025
                        return
            elif not reached and rect is not None:
                # Two matching observations distinguish a short wheel response
                # from a browser that is still animating the final inputs.
                if now < glide.next_sample:
                    return
                cap = capture_window_image(self._host_hwnd)
                shift = origin.measure(cap) if cap else None
                if shift is not None:
                    if glide.last_shift is None:
                        glide.last_shift = shift
                        glide.next_sample = now + 0.03
                        return
                    if abs(shift - glide.last_shift) <= 1:
                        moved = shift / origin.scale
                        remaining = self._host_rect.center().y() - rect.center().y() - moved
                        if glide.finish_centering(now, moved, remaining):
                            return
        # The input stopped, was interrupted, or the host rejected it. Only
        # re-read after the gesture, never between its individual wheel events.
        self._glide = None
        if glide.prior + glide.delivered:
            follow.sent(glide.prior + glide.delivered, glide.recovering)
            self._fruitless_auto_scrolls += 1
        else:
            self._auto_reference = None
        self._relocate_timer.start(120)

    def _on_manual_scroll(self, wheel: int = 0) -> None:
        if (not self._ui_active or self.settings.follow_style != "on_screen"
                or self.settings.highlight_mode == "off" or self._settings_visible()
                or get_foreground_root_hwnd() != self._host_hwnd):
            return
        now = time.monotonic()
        if self.settings.auto_scroll and now >= self._manual_scroll_until:
            log.info("Manual scroll. Follow resumes %.1fs after last input.", self.settings.scroll_return_delay)
        self._manual_scroll_until = now + self.settings.scroll_return_delay
        if self._glide and self._glide.recovering and self._glide.delivered:
            self._follow.sent(self._glide.delivered, recovering=True)
        self._follow.manual(wheel)
        self._fruitless_auto_scrolls = 0
        self._auto_reference = None
        self._scroll_started()

    def _check_motion(self, now: float) -> None:
        tracker = self._tracker
        if tracker is None or now < self._check_motion_at:
            return
        # Also detect unhooked movement such as a scrollbar drag.
        self._check_motion_at = now + 0.15
        capture = capture_window_image(self._host_hwnd)
        movement = tracker.measure(capture) if capture else None
        if movement != 0:
            estimate = round(120 * movement / (tracker.scale * self._follow.pixels_per_tick)) if movement else 0
            self._on_manual_scroll(estimate)

    def _apply_mapping(self, res: LocateResult) -> None:
        if self._passage_context is None:
            self._passage_context = res.context
        self._word_rects_logical = dict(res.word_rects)
        if res.word_rects:
            midpoint = res.host_rect.center().y()
            nearest = min(res.word_rects.values(), key=lambda rect: abs(rect.center().y() - midpoint))
            self._follow.anchor = nearest.center()
        self._min_flat_idx = res.min_flat_idx
        self._max_flat_idx = res.max_flat_idx
        self.inplace_overlay.set_word_rects(res.word_rects, res.host_rect)
        self._update_hit_snapshot(res.word_rects_phys)

    def _trigger_relocate(self) -> None:
        if (
            not self._ui_active
            or self.settings.follow_style != "on_screen"
            or self.settings.highlight_mode == "off"
            or self._settings_visible()
            or not self._host_hwnd
            or self._locating
            or self._glide is not None
            or self._relocate_timer.isActive()
            or not is_window_valid_and_visible(self._host_hwnd)
        ):
            return
        if get_foreground_root_hwnd() != self._host_hwnd:
            if self.inplace_overlay.isVisible():
                self._relocate_timer.start(250)
            return
        snap = self.player.get_timeline()
        if snap.get("state") == "finished":
            return
        expected_flat = self._flat_index_map.get((snap["active_seg"], snap["active_word"]))
        cap = capture_window_image(self._host_hwnd)
        if cap is None:
            self._relocate_timer.start(350)
            return
        hint = self._pending_cursor
        self._pending_cursor = None
        if self._scroll_origin:
            origin = self._scroll_origin
            dy = origin.measure(cap)
            if dy is not None:
                previous = origin.translated(dy).word_rects
                key = (snap["active_seg"], snap["active_word"])
                anchor = previous.get(key) or next(iter(previous.values()), None)
                if anchor is not None:
                    hint = anchor.center()
        self._start_locate_job(
            self._session_counter, cap, cursor_hint=hint, expected_flat_idx=expected_flat,
        )

    def _start_locate_job(
        self,
        session_id: int,
        cap_tuple,
        cursor_hint: QPointF | None,
        expected_flat_idx: int | None,
    ) -> None:
        self._locate_seq += 1
        seq = self._locate_seq
        self._locating = True
        raw, img_w, img_h, host_rect, dpr, phys_origin = cap_tuple
        self._host_rect = QRectF(host_rect)
        segs = list(self._active_segments)
        original = self._passage_context

        def worker() -> None:
            try:
                res = locate_segments_in_image(
                    segs,
                    raw,
                    img_w,
                    img_h,
                    host_rect,
                    dpr,
                    phys_origin=phys_origin,
                    cursor_hint=cursor_hint,
                    expected_flat_idx=expected_flat_idx,
                    original=original,
                )
                tracker = ScrollTracker(res, cap_tuple) if res.word_rects else None
            except Exception as exc:
                log.warning("Screen word locate failed: %s", exc)
                res = LocateResult({}, {}, None, None, host_rect, 0.0)
                tracker = None
            self._sig_locate_done.emit(session_id, seq, (res, tracker))

        threading.Thread(target=worker, name="VelviLocate", daemon=True).start()

    def _on_locate_done(self, session_id: int, seq: int, payload: tuple[LocateResult, ScrollTracker | None]) -> None:
        if session_id != self._session_counter or seq != self._locate_seq or not self._ui_active:
            return
        self._locating = False
        if self.settings.follow_style != "on_screen" or self.settings.highlight_mode == "off" or self._settings_visible():
            return

        if get_foreground_root_hwnd() != self._host_hwnd:
            self._relocate_timer.start(250)
            return

        res, tracker = payload
        self._tracker = tracker if tracker and tracker.samples else None
        if res.word_rects and self._tracker:
            # Inertial motion can outlast wheel input. Never draw translated
            # boxes or enable click-to-seek until a fresh frame agrees with OCR.
            cap = capture_window_image(self._host_hwnd)
            if not cap or self._tracker.measure(cap) != 0:
                if self._manual_scroll_until > time.monotonic() and self._auto_reference is None:
                    self._manual_scroll_until = time.monotonic() + self.settings.scroll_return_delay
                self._scroll_started()
                return
            self._scroll_origin = None
            self._check_motion_at = time.monotonic() + 0.15
            self._retry_empty = 0
            moved = self._follow.observe(res.word_rects, self._auto_reference)
            if self._auto_reference is not None:
                if not self._auto_reference:
                    log.info("Auto-scroll found the passage again.")
                elif not moved:
                    log.info("Auto-scroll found no movement (attempt %d, delta %d).",
                             self._fruitless_auto_scrolls, self._follow.last_delta)
            if moved:
                self._fruitless_auto_scrolls = 0
            self._auto_reference = None
            snap = self.player.get_timeline()
            if snap.get("state") == "finished":
                self._suspend_follow()
                return
            self.inplace_overlay.set_active(self.settings.highlight_mode, snap["active_seg"], snap["active_word"])
            self._apply_mapping(res)
            if not self.inplace_overlay.isVisible():
                self.inplace_overlay.show()
            log.info(
                "In-place highlight locked %d words in %.0f ms (flat=[%s..%s]).",
                len(res.word_rects),
                res.elapsed_ms,
                res.min_flat_idx,
                res.max_flat_idx,
            )
        else:
            origin = self._scroll_origin
            self._reset_mapping()
            if self._follow.return_delta:
                self._scroll_origin = origin
            if self._retry_empty < 2 and not (self.settings.auto_scroll and self._follow.return_delta):
                self._retry_empty += 1
                self._relocate_timer.start(350)

    # ---------------- Synthesis & playback callbacks ----------------

    def _on_segment_ready(self, session_id: int, seg_idx: int, pcm_48k) -> None:
        self.player.add_segment_audio(session_id, seg_idx, pcm_48k)

    def _on_need_segment(self, seg_idx: int) -> None:
        sess = self._active_session
        if sess is not None:
            sess.prioritize(seg_idx)

    def _on_synth_error(self, session_id: int, message: str) -> None:
        if session_id != self._session_counter or not self._ui_active:
            return
        self.player.set_error(message)
        self.popup_overlay.set_status("error", message)
        self.tray.set_status("error", message)

    def _on_playback_finished(self) -> None:
        # The audio thread may have queued this signal just before a restart.
        if not self._ui_active or self.player.get_timeline()["state"] != "finished":
            return
        if self.settings.dismiss_on_finish:
            self.stop_reading(play_earcon=False)
        else:
            self._suspend_follow()
            self.tray.set_status("finished", "Finished")

    # ---------------- Controls ----------------

    def _toggle_pause(self) -> None:
        snap = self.player.get_timeline()
        replay = snap["state"] == "finished" or (snap["state"] == "paused" and snap.get("at_end"))
        new_state = self.player.toggle_pause()
        if new_state == "paused":
            self.tray.set_status("paused", "Paused")
        elif new_state == "playing":
            if replay:
                self._restart_follow()
            self.tray.set_status("playing", "Speaking")

    def _restart_follow(self) -> None:
        self._suspend_follow()
        self._follow = PageFollow()
        self._pending_cursor = self._selection_hint
        self._retry_empty = self._fruitless_auto_scrolls = 0
        self._last_auto_scroll_ts = self._manual_scroll_until = 0.0
        self._auto_reference = None
        self._sync_active_overlay_visibility()

    def _seek_to_fraction(self, fraction: float) -> None:
        replay = self.player.get_timeline()["state"] == "finished"
        self.player.seek_to_fraction(fraction)
        if replay:
            self._restart_follow()

    def _on_word_clicked(self, seg_idx: int, word_idx: int) -> None:
        self.player.seek_to_word(seg_idx, word_idx)
        sess = self._active_session
        if sess is not None:
            sess.prioritize(seg_idx)

    def _cycle_highlight_mode(self) -> None:
        order = ("word", "sentence", "off")
        cur = self.settings.highlight_mode
        nxt = order[(order.index(cur) + 1) % len(order)] if cur in order else "word"
        self._set_highlight_mode(nxt)

    def _sync_active_overlay_visibility(self) -> None:
        if not self._ui_active:
            return
        if (self.settings.highlight_mode == "off" or self._settings_visible()
                or self.player.get_timeline()["state"] == "finished"):
            self._suspend_follow()
        elif self.settings.follow_style == "on_screen" and self._host_hwnd:
            self.popup_overlay.hide()
            if not self.inplace_overlay.isVisible():
                self.inplace_overlay.show()
            if not self._word_rects_logical:
                self._trigger_relocate()
            else:
                self._update_hit_snapshot()
        else:
            self.inplace_overlay.hide()
            self._reset_mapping()
            if not self.popup_overlay.isVisible():
                self.popup_overlay.set_segments(self._active_segments)
                self.popup_overlay.place_near_blob(self.blob, self.settings.reader_rect)
                self.popup_overlay.show()

    def _set_highlight_mode(self, mode: str) -> None:
        self.settings.highlight_mode = mode
        save_settings(self.settings)
        self.tray.sync_preferences(
            self.settings.highlight_mode,
            self.settings.auto_scroll,
            self.settings.start_with_windows,
            self.settings.follow_style,
        )
        self._sync_active_overlay_visibility()

    def _set_follow_style(self, style: str) -> None:
        if style not in ("on_screen", "popup"):
            return
        self.settings.follow_style = style
        save_settings(self.settings)
        self.tray.sync_preferences(
            self.settings.highlight_mode,
            self.settings.auto_scroll,
            self.settings.start_with_windows,
            self.settings.follow_style,
        )
        self._sync_active_overlay_visibility()

    def _toggle_auto_scroll(self) -> None:
        self._set_auto_scroll(not self.settings.auto_scroll)

    def _set_auto_scroll(self, enabled: bool) -> None:
        self.settings.auto_scroll = bool(enabled)
        self._fruitless_auto_scrolls = 0
        if enabled and self._ui_active and not self._word_rects_logical:
            self._trigger_relocate()
        save_settings(self.settings)
        self.tray.sync_preferences(
            self.settings.highlight_mode,
            self.settings.auto_scroll,
            self.settings.start_with_windows,
            self.settings.follow_style,
        )

    def _toggle_mute(self) -> None:
        self.settings.muted = not self.settings.muted
        self.player.set_muted(self.settings.muted)
        save_settings(self.settings)

    def _set_volume(self, value: float) -> None:
        self.settings.volume = round(max(0.0, min(1.0, value)), 2)
        self.settings.muted = False
        self.player.set_volume(self.settings.volume)
        self.player.set_muted(False)
        self._schedule_slider_save()

    def _set_speed(self, speed: float) -> None:
        self.settings.speed = round(max(0.5, min(2.5, speed)), 2)
        self.player.set_speed(self.settings.speed)
        self._schedule_slider_save()

    def _schedule_slider_save(self) -> None:
        self._slider_retries = 3
        self._slider_save.start(160)

    def _save_sliders(self) -> None:
        try:
            save_settings(self.settings)
        except PermissionError as exc:
            # Windows can briefly deny atomic replacement while a reader has
            # settings.json open. Retry on the event loop without blocking audio.
            if self._slider_retries:
                self._slider_retries -= 1
                self._slider_save.start(250)
            else:
                log.warning("Could not save playback controls: %s", exc)

    def _set_start_with_windows(self, enabled: bool) -> None:
        self.settings.start_with_windows = bool(enabled)
        try:
            set_startup_enabled(self.settings.start_with_windows)
        except Exception as exc:
            log.warning("Failed to update startup registry key: %s", exc)
        save_settings(self.settings)
        self.tray.sync_preferences(
            self.settings.highlight_mode,
            self.settings.auto_scroll,
            self.settings.start_with_windows,
            self.settings.follow_style,
        )

    def _save_blob_pos(self, x: int, y: int) -> None:
        self.settings.blob_pos = [x, y]
        save_settings(self.settings)

    def _save_reader_rect(self, rect: list[int]) -> None:
        self.settings.reader_rect = list(rect)
        save_settings(self.settings)

    def _reset_window_positions(self) -> None:
        self.settings.blob_pos = None
        self.settings.reader_rect = None
        save_settings(self.settings)
        if self._ui_active:
            self.blob.clamp_to_screen(None)
            self.popup_overlay.place_near_blob(self.blob, None)

    # ---------------- Settings studio ----------------

    def _open_settings(self) -> None:
        if self._welcome is not None:
            self._welcome.accept()
        if self._settings_dlg is not None and self._settings_dlg.isVisible():
            self._settings_dlg.raise_()
            self._settings_dlg.activateWindow()
            return
        norm_mode = "GPU" if self.engine.normalizer_is_gpu else "CPU"
        dlg = SettingsDialog(
            self.settings,
            self.engine.presets,
            engine=self.engine,
            hooks=self.hooks,
            on_reset_positions=self._reset_window_positions,
            normalizer_mode=norm_mode,
        )
        dlg.settings_saved.connect(self._apply_settings)
        dlg.voice_deleted.connect(self._forget_voice)
        dlg.set_engine_loading(self._engine_loading)
        dlg.reload_engine_requested.connect(self._preload_engine_async)
        dlg.finished.connect(self._sync_active_overlay_visibility)
        self._suspend_follow()
        self._settings_dlg = dlg
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _forget_voice(self, source: str) -> None:
        if self._voice_to_remember and os.path.normcase(self._voice_to_remember) == os.path.normcase(source):
            self._voice_to_remember = None
        self.settings.forget_voice(source)
        self._schedule_slider_save()

    def _remember_playback_voice(self, snap: dict) -> None:
        if not self._voice_to_remember or not snap.get("speech_started"):
            return
        source, self._voice_to_remember = self._voice_to_remember, None
        if self.settings.remember_voice(source):
            self._schedule_slider_save()
            if self._settings_visible():
                self._settings_dlg.set_recent_voices(self.settings.recent_voices)

    def _apply_settings(self, updated: ReaderSettings, engine_reload_needed: bool) -> None:
        voice_changed = updated.voice != self.settings.voice
        self.settings = updated
        save_settings(self.settings)
        if self._ui_active and (voice_changed or engine_reload_needed):
            self._replace_reading_voice()

        self.earcons.enabled = updated.earcons_enabled
        self.player.set_volume(updated.volume)
        self.player.set_speed(updated.speed)
        self.popup_overlay.set_font_size(updated.reader_font_size)
        self.inplace_overlay.set_appearance(updated)
        self.popup_overlay.set_appearance(updated)
        self.hooks.update_triggers(updated.read_trigger, updated.pause_trigger, updated.read_swallow_mode)
        self.blob.set_trigger_labels(
            format_trigger_label(updated.read_trigger, short=True),
            format_trigger_label(updated.pause_trigger, short=True),
        )
        try:
            set_startup_enabled(updated.start_with_windows)
        except Exception as exc:
            log.warning("Failed to update startup key: %s", exc)
        self.tray.sync_preferences(
            updated.highlight_mode,
            updated.auto_scroll,
            updated.start_with_windows,
            updated.follow_style,
        )
        self._sync_active_overlay_visibility()

        if engine_reload_needed or voice_changed:
            self._preload_engine_async(voice_only=not engine_reload_needed and self.engine.ready)
        elif self.engine.ready and not self._ui_active:
            self.tray.set_status("idle", self._ready_status_text())

    # ---------------- 60 fps UI Tick ----------------

    def _on_ui_tick(self) -> None:
        now = time.monotonic()
        dt = max(0.001, min(0.05, now - self._last_tick_ts))
        self._last_tick_ts = now

        snap = self.player.get_timeline()
        self._remember_playback_voice(snap)
        self.tray.sync_playback(snap["state"])
        rms, bands = self.player.get_visualizer_frame()

        self.blob.set_state_snapshot(
            state=snap["state"],
            elapsed_s=snap["elapsed_s"],
            total_s=snap["total_s"],
            is_exact=snap["is_exact"],
            progress=snap["progress"],
            buffered_frac=snap["buffered_frac"],
            volume=snap["volume"],
            muted=snap["muted"],
            speed=snap["speed"],
            highlight_mode=self.settings.highlight_mode,
            auto_scroll=self.settings.auto_scroll,
            vis_rms=rms,
            vis_bands=bands,
        )
        self.blob.tick(dt=dt, cue_start=self.player.cue_start)

        if self.settings.highlight_mode == "off" or self._settings_visible() or snap["state"] == "finished":
            if self.inplace_overlay.isVisible() or self.popup_overlay.isVisible() or self._locating:
                self._suspend_follow()
            return

        if self.settings.follow_style == "on_screen" and self._host_hwnd:
            self._tick_inplace_overlay(snap, now, dt)
        else:
            if not self.popup_overlay.isVisible():
                self._sync_active_overlay_visibility()
            self.popup_overlay.set_status(snap["state"], snap.get("error", ""))
            self.popup_overlay.update_highlight(
                self.settings.highlight_mode,
                snap["active_seg"],
                snap["active_word"],
                self.settings.auto_scroll,
            )
            self.popup_overlay.tick_scroll()

    def _tick_inplace_overlay(self, snap: dict, now: float, dt: float) -> None:
        fg = get_foreground_root_hwnd()
        host_visible = fg == self._host_hwnd and is_window_valid_and_visible(self._host_hwnd)
        if not host_visible:
            self._drag_y = None
            if self.inplace_overlay.isVisible():
                self.inplace_overlay.hide()
                self._reset_mapping()
            return

        if not self.inplace_overlay.isVisible():
            self.inplace_overlay.show()
            self._relocate_timer.start(120)

        # Detect host window move/resize
        info = get_window_logical_rect(self._host_hwnd)
        if info is not None and self._host_rect is not None:
            new_rect, _, _ = info
            if (
                abs(new_rect.x() - self._host_rect.x()) > 3
                or abs(new_rect.y() - self._host_rect.y()) > 3
                or abs(new_rect.width() - self._host_rect.width()) > 3
                or abs(new_rect.height() - self._host_rect.height()) > 3
            ):
                self._host_rect = new_rect
                self._follow = PageFollow()
                self._auto_reference = None
                self._fruitless_auto_scrolls = 0
                self._reset_mapping()
                self._relocate_timer.start(120)

        cursor = QPointF(QCursor.pos())
        # Dragging a scrollbar need not produce a wheel event. Keep renewing
        # the grace period until release, including when the text is gone.
        if scroll_dragging():
            if self._drag_y is None:
                self._drag_y = cursor.y()
        elif self._drag_y is not None:
            travel = cursor.y() - self._drag_y
            self._drag_y = None
            if abs(travel) > 6 and not self._word_rects_logical and self._follow.anchor is not None:
                self._on_manual_scroll(-2400 if travel > 0 else 2400)
            elif now < self._manual_scroll_until:
                self._manual_scroll_until = now + self.settings.scroll_return_delay
        self._check_motion(now)
        if self._glide is not None:
            self._advance_glide(now, cursor, snap)
            return

        active_seg = snap["active_seg"]
        active_word = snap["active_word"]
        self.inplace_overlay.set_active(self.settings.highlight_mode, active_seg, active_word)
        self.inplace_overlay.tick(dt)

        # Update hover-to-seek highlight directly on the real page
        hovered_key: tuple[int, int] | None = None
        if not self.blob.geometry().contains(cursor.toPoint()):
            for key, r in self._word_rects_logical.items():
                if r.adjusted(-4.0, -3.0, 4.0, 3.0).contains(cursor):
                    hovered_key = key
                    break
        self.inplace_overlay.set_hovered(hovered_key)

        # Smart host auto-scroll when enabled and user hasn't scrolled manually recently
        if (
            self.settings.auto_scroll
            and snap["state"] == "playing"
            and fg == self._host_hwnd
            and not self._locating
            and not self._relocate_timer.isActive()
            and active_word >= 0
            and now >= self._manual_scroll_until
            and now - self._last_auto_scroll_ts >= 0.15
            and self._host_rect is not None
        ):
            key = (active_seg, active_word)
            follow = self._follow
            delta = follow.plan(self._host_rect, self._word_rects_logical, key,
                                self._flat_index_map.get(key), self._min_flat_idx, self._max_flat_idx)
            if not delta:
                return
            if scroll_input_busy():
                return
            if delta * follow.last_delta < 0:
                self._fruitless_auto_scrolls = 0
            recovering = not self._word_rects_logical
            if not recovering and self._fruitless_auto_scrolls >= 2:
                # Do not keep pushing at a document boundary. A previously
                # blocked direction must not disable following for the session.
                if (now - self._last_auto_scroll_ts < 3.0 or
                        (follow.last_target_y is not None and abs(follow.anchor.y() - follow.last_target_y) < 8)):
                    return
                self._fruitless_auto_scrolls = 0
            self._last_auto_scroll_ts = now
            native = self._fruitless_auto_scrolls > 0 and not self.blob.geometry().contains(cursor.toPoint())
            log.info("Auto-scroll %s (delta %d).", "recovering" if recovering else "centering", delta)
            self._auto_reference = dict(self._word_rects_logical)
            self._scroll_started(WheelGlide(delta, now, recovering, native, follow.whole_ticks))

    # ---------------- Shutdown ----------------

    def shutdown(self) -> None:
        log.info("Shutting down Velvi…")
        if self._slider_save.isActive():
            self._slider_save.stop()
            self._slider_retries = 0
            self._save_sliders()
        self._ui_timer.stop()
        self._release_audio.stop()
        self._relocate_timer.stop()
        if self._active_session is not None:
            self._active_session.cancel()
            self._active_session = None
        self.hooks.stop()
        self.player.close()
        self.engine.close()
        self.blob.hide()
        self.inplace_overlay.hide()
        self.popup_overlay.hide()
        self.tray.hide()
        self.app.quit()
