"""Exercise the real first-run controls without touching Windows registration or audio."""

from unittest.mock import Mock

import numpy as np
import pytest
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication, QLabel

from velvi import config, controller
from velvi.audio_player import SegmentAudioPlayer
from velvi.text_segments import TextSegment


@pytest.fixture
def reader(monkeypatch, tmp_path):
    app = QApplication.instance() or QApplication([])
    path = tmp_path / "settings.json"
    monkeypatch.setattr(controller, "SETTINGS_PATH", path)
    monkeypatch.setattr(controller, "load_settings", lambda: config.load_settings(path))
    monkeypatch.setattr(controller, "save_settings", lambda s: config.save_settings(s, path))
    monkeypatch.setattr(controller, "set_startup_enabled", lambda _: None)
    monkeypatch.setattr(controller, "SynthesisSession", Mock())
    r = controller.ReaderController(app)
    monkeypatch.setattr(r.hooks, "start", lambda: None)
    monkeypatch.setattr(r.tray, "show", lambda: None)
    monkeypatch.setattr(r.player, "_ensure_stream", lambda: None)
    monkeypatch.setattr(r, "_preload_engine_async", lambda: r._engine_status_changed("loading", "Starting…"))
    yield r
    if r._welcome:
        r._welcome.reject()
    if r._settings_dlg:
        r._settings_dlg.reject()
        r._settings_dlg.deleteLater()
    if r._ui_active:
        r.stop_reading()
    r._ui_timer.stop()
    r._release_audio.stop()
    for widget in (r.blob, r.inplace_overlay, r.popup_overlay):
        widget.close()
        widget.deleteLater()
    r.tray.hide()
    r.tray.deleteLater()
    r.player.close()
    r.deleteLater()
    app.sendPostedEvents(None, QEvent.DeferredDelete)
    app.processEvents()


def test_recent_voices_follow_playback_once_per_read(reader):
    for voice in ("anna", "alba", "george", "peter", "alba"):
        reader.engine.voice_source = voice
        reader._begin_synthesis()
        reader._remember_playback_voice(reader.player.get_timeline())
        assert reader._voice_to_remember == voice
        reader._remember_playback_voice({"speech_started": True})
        assert reader._voice_to_remember is None
    reader._save_sliders()
    assert config.load_settings(controller.SETTINGS_PATH).recent_voices == ["alba", "peter", "george"]
    reader._voice_to_remember = "peter"
    reader._forget_voice("peter")
    reader._remember_playback_voice({"speech_started": True})
    assert reader.settings.recent_voices == ["alba", "george"]


def test_first_run_only_and_tray_reopen(reader):
    reader.start()
    dlg = reader._welcome
    assert dlg.isVisible() and dlg.eye.loading
    assert {"MB4", "MB5"} <= {l.text() for l in dlg.findChildren(QLabel)}
    reader._engine_progress_changed(48)
    assert dlg.progress.value() == 48
    dlg.reject()
    assert controller.SETTINGS_PATH.is_file()
    reader.start()
    assert reader._welcome is None
    reader.tray.welcome_requested.emit()
    assert reader._welcome.isVisible()
    reader._welcome.shortcuts_requested.emit()
    assert reader._welcome is None
    assert reader._settings_dlg._tabs.currentIndex() == 1


def test_existing_users_keep_custom_shortcuts(reader):
    reader.settings.read_trigger = "key:0x75"
    controller.save_settings(reader.settings)
    original = controller.SETTINGS_PATH.read_bytes()
    reader.start()
    assert reader._welcome is None
    reader._show_welcome()
    assert "F6" in {l.text() for l in reader._welcome.findChildren(QLabel)}
    reader._welcome.reject()
    assert controller.SETTINGS_PATH.read_bytes() == original


def test_sample_waits_for_voice_and_starts_once(reader):
    reader.start()
    reader._welcome.action.click()
    assert reader._pending_read == (controller._SAMPLE_TEXT, True)
    assert not reader._ui_active
    reader.engine.ready = True
    reader._engine_status_changed("idle", "Ready")
    reader._engine_status_changed("idle", "Ready")
    assert reader._welcome is None and reader._ui_active
    assert reader._host_hwnd == 0 and reader._pending_read is None
    controller.SynthesisSession.return_value.start.assert_called_once()


@pytest.mark.parametrize("state", ["playing", "paused", "finished"])
def test_save_replaces_cached_voice_at_current_word(reader, state):
    reader.engine.ready = True
    reader.start_reading("One sentence. Say these words now.", is_sample=True)
    old = reader._active_session
    old_id = reader._session_counter
    prev = reader._active_segments[1]
    prev.actual_duration_s = 2
    for i, word in enumerate(prev.words):
        word.start_s, word.end_s = i / 2, (i+1) / 2
    pcm = np.ones(96000, dtype=np.float32)
    reader._on_segment_ready(old_id, 1, pcm)
    reader.player.seek_to_word(1, 2)
    reader.player._state = state
    reader._open_settings()
    dlg = reader._settings_dlg
    dlg._voice_list.setCurrentRow(1)
    assert dlg._selected_voice != reader.settings.voice
    dlg._save.click()
    old.cancel.assert_called_once()
    assert reader._session_counter != old_id
    assert reader._active_segments[1].words[0] is not prev.words[0]
    reader._on_segment_ready(old_id, 1, pcm)
    assert not reader.player._raw_pcm
    reader._engine_status_changed("idle", "Ready")
    if state != "finished":
        reader._active_session.prioritize.assert_called_with(1)
        assert reader.player._pending_word == 2
    reader._on_segment_ready(reader._session_counter, 1, pcm * .25)
    assert reader.player.get_timeline()["state"] == state
    assert reader.player._raw_pcm[1][0] == .25


def test_returning_reader_gets_compact_wait_and_no_second_capture(reader, monkeypatch):
    controller.save_settings(reader.settings)
    reader.start()
    reader._pending_host_hwnd = 12345
    reader._on_text_captured("Keep the original selection.")
    assert reader._welcome.compact
    assert not reader._welcome.heading.isVisible()
    reader._handle_read_trigger()
    assert reader._welcome is None
    reader._on_text_captured("Only this selection should play.")
    reader.engine.ready = True
    reader._engine_status_changed("idle", "Ready")
    assert reader._host_hwnd == 12345
    assert reader._active_segments[0].display_text == "Only this selection should play."
    assert not reader.popup_overlay._flow._laid_words
    reader.settings.follow_style = "popup"
    reader._sync_active_overlay_visibility()
    assert reader.popup_overlay._flow._laid_words


def test_idle_audio_release_skips_replay_and_reopens_device(reader, monkeypatch):
    streams = Mock()
    monkeypatch.setattr("velvi.audio_player.sd.OutputStream", streams)
    player = SegmentAudioPlayer()
    try:
        player.start_session([TextSegment(0, "one", "one")], 1)
        player.stop()
        player.start_session([TextSegment(0, "two", "two")], 2)
        player.release_idle_stream()
        streams.return_value.close.assert_not_called()
        player.stop()
        player.release_idle_stream()
        streams.return_value.close.assert_called_once()
        player.start_session([TextSegment(0, "three", "three")], 3)
        assert streams.call_count == 2
    finally:
        player.close()


def test_popup_hit_test_and_paint_range_near_document_end(reader):
    flow = reader.popup_overlay._flow
    flow.set_segments(controller.segment_text("A line of text to read. " * 200))
    last = flow._laid_words[-1]
    p = last.rect.center()
    assert flow._hit_test(p) is last
    assert last in flow._words_between(p.y(), p.y() + 40)
    assert flow._laid_words[0] not in flow._words_between(p.y(), p.y() + 40)
    flow.set_segments([])
    assert flow._hit_test(p) is None


@pytest.mark.parametrize("cancel", ["shortcut", "close", "button", "error"])
def test_cancel_or_failure_never_speaks_later(reader, cancel):
    reader.start()
    reader._on_text_captured("This selection must not play.")
    if cancel == "shortcut":
        reader._handle_read_trigger()
    elif cancel == "close":
        reader._welcome.reject()
    elif cancel == "button":
        reader._welcome.action.click()
    else:
        reader._engine_status_changed("error", "Offline")
        assert reader._welcome.action.text() == "Try again"
        reader._welcome.action.click()
        assert reader._welcome.eye.loading
    assert reader._pending_read is None
    reader.engine.ready = True
    reader._engine_status_changed("idle", "Ready")
    assert not reader._ui_active


def test_timeline_rebuilds_after_out_of_order_delivery_and_replay(monkeypatch):
    player = SegmentAudioPlayer()
    monkeypatch.setattr(player, "_ensure_stream", lambda: None)
    try:
        parts = [TextSegment(i, "test", "test") for i in range(3)]
        player.start_session(parts, 1)
        assert player.get_timeline()["total_s"] == 3
        pcm = np.zeros(100, dtype=np.float32)
        for i in (2, 0, 1):
            parts[i].actual_duration_s = i + 2
            player.add_segment_audio(1, i, pcm)
            snap = player.get_timeline()
            assert snap["total_s"] == sum(s.duration_s for s in parts)
            assert snap["is_exact"] == (i == 1)
        player.seek_to_time(5.01)
        assert player.get_timeline()["elapsed_s"] == pytest.approx(5, abs=.05)
        player.start_session(parts[:1], 2)
        player.add_segment_audio(1, 2, pcm)
        snap = player.get_timeline()
        assert snap["total_s"] == 2 and snap["buffered_frac"] == 0
    finally:
        player.close()
