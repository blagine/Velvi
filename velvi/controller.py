"""Main Qt controller bridging global hooks, capture, VelvetEngine, SegmentAudioPlayer, blob, overlay, and tray."""

from __future__ import annotations

import logging
import threading

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication

from .audio_player import EarconPlayer, SegmentAudioPlayer
from .config import ReaderSettings, format_trigger_label, load_settings, save_settings
from .startup import set_startup_enabled
from .text_capture import capture_selected_text
from .text_segments import segment_text
from .tts_engine import SynthesisSession, VelvetEngine
from .win_hooks import GlobalInputHook
from .ui.blob_widget import BlobWidget
from .ui.reader_overlay import ReaderOverlayWidget
from .ui.settings_dialog import SettingsDialog
from .ui.tray import ReaderTray

log = logging.getLogger("velvi.controller")

_SAMPLE_TEXT = (
    "Welcome to Velvi. Highlight any text in your browser, code editor, or PDF viewer, "
    "and press your read trigger to hear it aloud at forty-eight kilohertz with LavaSR enhancement. "
    "Press your pause trigger anytime to pause and resume seamlessly while dictating."
)


class ReaderController(QObject):
    """Coordinates all Velvi subsystems safely onto the Qt main thread."""

    _sig_pause_toggle = Signal()
    _sig_read_trigger = Signal()
    _sig_engine_status = Signal(str, str)  # (icon_state, message)
    _sig_captured_text = Signal(str)
    _sig_synth_error = Signal(int, str)
    _sig_playback_finished = Signal()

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
        self._active_session: SynthesisSession | None = None
        self._ui_active = False
        self._capturing = False
        self._settings_dlg: SettingsDialog | None = None

        # UI Widgets
        self.blob = BlobWidget()
        self.blob.set_trigger_labels(
            format_trigger_label(self.settings.read_trigger, short=True),
            format_trigger_label(self.settings.pause_trigger, short=True),
        )
        self.overlay = ReaderOverlayWidget()
        self.overlay.set_font_size(self.settings.reader_font_size)
        self.tray = ReaderTray(
            highlight_mode=self.settings.highlight_mode,
            auto_scroll=self.settings.auto_scroll,
            start_with_windows=self.settings.start_with_windows,
        )

        # Internal signals
        self._sig_pause_toggle.connect(self._handle_pause_toggle)
        self._sig_read_trigger.connect(self._handle_read_trigger)
        self._sig_engine_status.connect(self.tray.set_status)
        self._sig_captured_text.connect(self._on_text_captured)
        self._sig_synth_error.connect(self._on_synth_error)
        self._sig_playback_finished.connect(self._on_playback_finished)

        # Blob signals
        self.blob.play_pause_clicked.connect(self._toggle_pause)
        self.blob.dismiss_clicked.connect(lambda: self.stop_reading(play_earcon=True))
        self.blob.settings_clicked.connect(self._open_settings)
        self.blob.highlight_cycle_clicked.connect(self._cycle_highlight_mode)
        self.blob.auto_scroll_toggled.connect(self._toggle_auto_scroll)
        self.blob.mute_toggled.connect(self._toggle_mute)
        self.blob.volume_changed.connect(self._set_volume)
        self.blob.speed_changed.connect(self._set_speed)
        self.blob.seek_requested.connect(self.player.seek_to_fraction)
        self.blob.position_committed.connect(self._save_blob_pos)

        # Overlay signals
        self.overlay.word_clicked.connect(self._on_word_clicked)
        self.overlay.hide_requested.connect(lambda: self._set_highlight_mode("off"))
        self.overlay.geometry_committed.connect(self._save_reader_rect)

        # Tray signals
        self.tray.open_settings_requested.connect(self._open_settings)
        self.tray.highlight_mode_selected.connect(self._set_highlight_mode)
        self.tray.auto_scroll_toggled.connect(self._set_auto_scroll)
        self.tray.startup_toggled.connect(self._set_start_with_windows)
        self.tray.test_read_requested.connect(lambda: self.start_reading(_SAMPLE_TEXT))
        self.tray.reload_engine_requested.connect(self._preload_engine_async)
        self.tray.quit_requested.connect(self.shutdown)

        # 60 fps UI timer (ONLY active while reading UI is open -> 0% CPU when idle!)
        self._ui_timer = QTimer(self)
        self._ui_timer.setInterval(16)
        self._ui_timer.timeout.connect(self._on_ui_tick)

        # Global Win32 hooks (Mouse 6 = Read/Stop, Mouse 5 = Pause/Resume by default)
        self.hooks = GlobalInputHook(
            on_pause_toggle=lambda: self._sig_pause_toggle.emit(),
            on_read_trigger=lambda: self._sig_read_trigger.emit(),
            is_active_fn=lambda: self._ui_active,
            read_trigger=self.settings.read_trigger,
            pause_trigger=self.settings.pause_trigger,
            read_swallow_mode=self.settings.read_swallow_mode,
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
            "Hooks active (read=%s, pause=%s, swallow=%s) | Tray active",
            self.settings.read_trigger,
            self.settings.pause_trigger,
            self.settings.read_swallow_mode,
        )
        self._preload_engine_async()

    def _preload_engine_async(self) -> None:
        def worker() -> None:
            try:
                self._sig_engine_status.emit("loading", "Loading VelvetVoice…")
                self.engine.load(
                    voice=self.settings.voice,
                    flow_gain=self.settings.flow_gain,
                    cpu_threads=self.settings.cpu_threads,
                    codec=self.settings.codec,
                    on_status=lambda msg: self._sig_engine_status.emit("loading", msg),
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
        if self._ui_active:
            self.stop_reading(play_earcon=True)
            return
        if self._capturing:
            return
        self._capturing = True

        def capture_worker() -> None:
            try:
                text = capture_selected_text()
            finally:
                self._capturing = False
            self._sig_captured_text.emit(text)

        threading.Thread(target=capture_worker, name="VelviCapture", daemon=True).start()

    def _on_text_captured(self, text: str) -> None:
        if not text or not text.strip():
            log.debug("Read trigger pressed with no selected text; ignoring.")
            return
        self.start_reading(text)

    # ---------------- Reading lifecycle ----------------

    def start_reading(self, raw_text: str) -> None:
        if not self.engine.ready:
            self.tray.set_status("loading", "Still warming up engine…")
            return
        segments = segment_text(raw_text)
        if not segments:
            return

        if self._active_session is not None:
            self._active_session.cancel()
            self._active_session = None

        self._session_counter += 1
        sid = self._session_counter
        self._ui_active = True

        self.earcons.play_start()
        self.player.start_session(segments, sid)

        self.blob.set_expanded(False, instant=True)
        self.blob.clamp_to_screen(tuple(self.settings.blob_pos) if self.settings.blob_pos else None)
        self.blob.show()

        self.overlay.set_segments(segments)
        self.overlay.set_status("preparing")
        if self.settings.highlight_mode in ("word", "sentence"):
            self.overlay.place_near_blob(self.blob, self.settings.reader_rect)
            self.overlay.show()
        else:
            self.overlay.hide()

        self._ui_timer.start()
        self.tray.set_status("preparing", "Preparing speech…")

        session = SynthesisSession(
            engine=self.engine,
            session_id=sid,
            segments=segments,
            on_segment_ready=self._on_segment_ready,
            on_error=lambda s_id, msg: self._sig_synth_error.emit(s_id, msg),
        )
        self._active_session = session
        session.start()

    def stop_reading(self, play_earcon: bool = False) -> None:
        if play_earcon and self._ui_active:
            self.earcons.play_stop()
        if self._active_session is not None:
            self._active_session.cancel()
            self._active_session = None
        self.player.stop()
        self._ui_active = False
        self._ui_timer.stop()
        self.blob.hide()
        self.overlay.hide()
        if self.engine.ready:
            self.tray.set_status("idle", self._ready_status_text())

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
        self.overlay.set_status("error", message)
        self.tray.set_status("error", message)

    def _on_playback_finished(self) -> None:
        if not self._ui_active:
            return
        if self.settings.dismiss_on_finish:
            self.stop_reading(play_earcon=False)
        else:
            self.overlay.set_status("finished")
            self.tray.set_status("finished", "Finished")

    # ---------------- Controls ----------------

    def _toggle_pause(self) -> None:
        new_state = self.player.toggle_pause()
        if new_state == "paused":
            self.tray.set_status("paused", "Paused")
        elif new_state == "playing":
            self.tray.set_status("playing", "Speaking")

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

    def _set_highlight_mode(self, mode: str) -> None:
        self.settings.highlight_mode = mode
        save_settings(self.settings)
        self.tray.sync_preferences(self.settings.highlight_mode, self.settings.auto_scroll, self.settings.start_with_windows)
        if self._ui_active:
            if mode == "off":
                self.overlay.hide()
            else:
                if not self.overlay.isVisible():
                    self.overlay.place_near_blob(self.blob, self.settings.reader_rect)
                    self.overlay.show()

    def _toggle_auto_scroll(self) -> None:
        self._set_auto_scroll(not self.settings.auto_scroll)

    def _set_auto_scroll(self, enabled: bool) -> None:
        self.settings.auto_scroll = bool(enabled)
        save_settings(self.settings)
        self.tray.sync_preferences(self.settings.highlight_mode, self.settings.auto_scroll, self.settings.start_with_windows)

    def _toggle_mute(self) -> None:
        self.settings.muted = not self.settings.muted
        self.player.set_muted(self.settings.muted)
        save_settings(self.settings)

    def _set_volume(self, value: float) -> None:
        self.settings.volume = round(max(0.0, min(1.0, value)), 2)
        self.settings.muted = False
        self.player.set_volume(self.settings.volume)
        self.player.set_muted(False)
        save_settings(self.settings)

    def _set_speed(self, speed: float) -> None:
        self.settings.speed = round(max(0.5, min(2.5, speed)), 2)
        self.player.set_speed(self.settings.speed)
        save_settings(self.settings)

    def _set_start_with_windows(self, enabled: bool) -> None:
        self.settings.start_with_windows = bool(enabled)
        try:
            set_startup_enabled(self.settings.start_with_windows)
        except Exception as exc:
            log.warning("Failed to update startup registry key: %s", exc)
        save_settings(self.settings)
        self.tray.sync_preferences(self.settings.highlight_mode, self.settings.auto_scroll, self.settings.start_with_windows)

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
            self.overlay.place_near_blob(self.blob, None)

    # ---------------- Settings studio ----------------

    def _open_settings(self) -> None:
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
        dlg.reload_engine_requested.connect(self._preload_engine_async)
        self._settings_dlg = dlg
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _apply_settings(self, updated: ReaderSettings, engine_reload_needed: bool) -> None:
        voice_changed = updated.voice != self.settings.voice
        self.settings = updated
        save_settings(self.settings)

        self.earcons.enabled = updated.earcons_enabled
        self.player.set_volume(updated.volume)
        self.player.set_speed(updated.speed)
        self.overlay.set_font_size(updated.reader_font_size)
        self.hooks.update_triggers(updated.read_trigger, updated.pause_trigger, updated.read_swallow_mode)
        self.blob.set_trigger_labels(
            format_trigger_label(updated.read_trigger, short=True),
            format_trigger_label(updated.pause_trigger, short=True),
        )
        try:
            set_startup_enabled(updated.start_with_windows)
        except Exception as exc:
            log.warning("Failed to update startup key: %s", exc)
        self.tray.sync_preferences(updated.highlight_mode, updated.auto_scroll, updated.start_with_windows)

        if self._ui_active:
            if updated.highlight_mode == "off":
                self.overlay.hide()
            elif not self.overlay.isVisible():
                self.overlay.place_near_blob(self.blob, updated.reader_rect)
                self.overlay.show()

        if engine_reload_needed:
            self._preload_engine_async()
        elif voice_changed and self.engine.ready:
            def switch_worker() -> None:
                try:
                    self._sig_engine_status.emit("loading", "Switching voice…")
                    resolved = self.engine.switch_voice(updated.voice)
                    self.settings.voice = resolved
                    save_settings(self.settings)
                    self._sig_engine_status.emit("idle", self._ready_status_text())
                except Exception as exc:
                    log.exception("Voice switch failed: %s", exc)
                    self._sig_engine_status.emit("error", f"Voice error: {exc}")

            threading.Thread(target=switch_worker, name="VelviVoiceSwitch", daemon=True).start()
        elif self.engine.ready and not self._ui_active:
            self.tray.set_status("idle", self._ready_status_text())

    # ---------------- 60 fps UI Tick ----------------

    def _on_ui_tick(self) -> None:
        snap = self.player.get_timeline()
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
        self.blob.tick()

        if self.overlay.isVisible():
            self.overlay.set_status(snap["state"], snap.get("error", ""))
            self.overlay.update_highlight(
                self.settings.highlight_mode,
                snap["active_seg"],
                snap["active_word"],
                self.settings.auto_scroll,
            )
            self.overlay.tick_scroll()

    # ---------------- Shutdown ----------------

    def shutdown(self) -> None:
        log.info("Shutting down Velvi…")
        self._ui_timer.stop()
        if self._active_session is not None:
            self._active_session.cancel()
            self._active_session = None
        self.hooks.stop()
        self.player.close()
        self.engine.close()
        self.blob.hide()
        self.overlay.hide()
        self.tray.hide()
        self.app.quit()
