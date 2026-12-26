"""Comprehensive tests for Velvi core engine, segmentation, audio player, UI, and startup."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import time

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from velvi.audio_player import SegmentAudioPlayer
from velvi.config import ReaderSettings, SAMPLE_RATE, load_settings, save_settings
from velvi.startup import VALUE_NAME, build_startup_command, is_startup_enabled, set_startup_enabled
from velvi.text_segments import align_words_to_audio, clean_for_speech, segment_text
from velvi.tts_engine import SynthesisSession, VelvetEngine


# ---------------- 1. Text segmentation & alignment ----------------


def test_clean_for_speech_markdown():
    raw = "## Hello **World**!\nCheck `foo_bar()` and [VelvetVoice](https://github.com/ysharma3501/VelvetVoice).\n- First item\n- Second item"
    cleaned = clean_for_speech(raw)
    assert "**" not in cleaned
    assert "`" not in cleaned
    assert "VelvetVoice" in cleaned
    assert "https://" not in cleaned
    assert "##" not in cleaned


def test_segment_text_abbreviations_decimals_and_chunks():
    text = (
        "Dr. Smith tested v1.2 at 3.14 seconds, e.g. across Chrome and Edge. "
        "It worked without breaking!\n\n"
        "Second paragraph has a super long sentence with multiple clauses, including math like x <= 10.5, "
        "and price $49.99/mo, and extra words to make sure the splitter breaks long text cleanly into safe segments "
        "that never exceed the neural normalizer token context window even when reading technical documentation."
    )
    segs = segment_text(text, max_chars=160, max_words=28)
    assert len(segs) >= 3
    assert "Dr. Smith" in segs[0].display_text
    assert "v1.2" in segs[0].display_text
    assert "3.14" in segs[0].display_text
    assert any(s.paragraph_break_before for s in segs[1:])
    assert all(len(s.words) <= 28 for s in segs)


def test_align_words_to_audio_trims_silence():
    segs = segment_text("Hello brave world.")
    assert len(segs) == 1
    seg = segs[0]
    # 0.2s leading silence, 1.0s tone, 0.2s trailing silence = 1.4s
    lead = np.zeros(int(0.2 * SAMPLE_RATE), dtype=np.float32)
    t = np.arange(int(1.0 * SAMPLE_RATE), dtype=np.float32) / SAMPLE_RATE
    tone = (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    tail = np.zeros(int(0.2 * SAMPLE_RATE), dtype=np.float32)
    pcm = np.concatenate([lead, tone, tail])

    align_words_to_audio(seg, pcm, sample_rate=SAMPLE_RATE)
    assert seg.actual_duration_s == pytest.approx(1.4, abs=0.01)
    assert seg.words[0].start_s >= 0.16
    assert seg.words[-1].end_s <= 1.24
    assert seg.words[0].start_s < seg.words[1].start_s < seg.words[2].start_s


# ---------------- 2. Config persistence ----------------


def test_settings_roundtrip_and_sanitization(tmp_path: Path):
    import json
    from velvi.config import format_trigger_label

    path = tmp_path / "settings.json"
    s = ReaderSettings(
        speed=9.9,
        volume=-0.5,
        highlight_mode="bogus",
        read_trigger="invalid",
        pause_trigger="bad_val",
        read_swallow_mode="weird",
        reader_font_size=99,
        auto_scroll=False,
    )
    save_settings(s, path)
    loaded = load_settings(path)
    assert loaded.speed == 2.5
    assert loaded.volume == 0.0
    assert loaded.highlight_mode == "word"
    assert loaded.follow_style == "on_screen"
    assert loaded.read_trigger == "mouse:xbutton2"
    assert loaded.pause_trigger == "mouse:xbutton1"
    assert loaded.read_swallow_mode == "when_active"
    assert loaded.reader_font_size == 20
    assert loaded.auto_scroll is False

    # Verify popup style persists cleanly
    s_popup = ReaderSettings(follow_style="popup", scroll_return_delay=4.5)
    save_settings(s_popup, path)
    assert load_settings(path).follow_style == "popup"
    assert load_settings(path).scroll_return_delay == 4.5

    # Legacy v1.0 migration
    legacy_path = tmp_path / "legacy.json"
    legacy_path.write_text(json.dumps({"swallow_f6_when_active": False, "mouse_trigger": "xbutton1"}), encoding="utf-8")
    mig = load_settings(legacy_path)
    assert mig.scroll_return_delay == 2.0
    assert mig.read_swallow_mode == "never"
    assert mig.read_trigger == "mouse:xbutton1"

    assert format_trigger_label("mouse:xbutton1") == "MB4 (Side Back)"
    assert format_trigger_label("mouse:xbutton2") == "MB5 (Side Forward)"
    assert format_trigger_label("mouse:xbutton1", short=True) == "MB4"
    assert format_trigger_label("mouse:xbutton2", short=True) == "MB5"
    assert format_trigger_label("key:0x75") == "F6"


def test_dismiss_default_respects_explicit_opt_out(tmp_path):
    path = tmp_path / "settings.json"
    assert load_settings(path).dismiss_on_finish
    path.write_text("{}")
    assert load_settings(path).dismiss_on_finish
    save_settings(ReaderSettings(dismiss_on_finish=False), path)
    assert not load_settings(path).dismiss_on_finish


def test_unusable_clone_does_not_enter_library(tmp_path):
    import soundfile as sf
    from velvi.voices import import_voice_file, save_recorded_voice

    silent = tmp_path / "silent.wav"
    dest = tmp_path / "voices"
    sf.write(silent, np.zeros(SAMPLE_RATE), SAMPLE_RATE)
    with pytest.raises(ValueError, match="No usable audio"):
        import_voice_file(silent, "Clip", voices_dir=dest)
    with pytest.raises(ValueError, match="No usable audio"):
        save_recorded_voice(np.full(SAMPLE_RATE, np.nan), SAMPLE_RATE, "Mic", voices_dir=dest)
    assert not list(dest.glob("*.wav"))


def test_clone_preview_synthesizes_and_restores_reader_even_on_error(tmp_path):
    from unittest.mock import Mock, call

    engine = VelvetEngine()
    engine.voice_source = "anna"
    engine.tts = Mock()
    engine.tts.generate.return_value.waveforms = [np.ones(100)]
    voice = str(tmp_path / "sample.wav")
    pcm, rate = engine.preview_voice(voice, "A new phrase.")
    engine.tts.generate.assert_called_once_with(["A new phrase."], profile=False, seed=101)
    assert len(pcm) == 100 and rate == engine.sample_rate
    changes = [call(voice, truncate=True), call("anna", truncate=False)]
    assert engine.tts.use_voice.call_args_list == changes
    engine.tts.generate.side_effect = RuntimeError("preview failed")
    with pytest.raises(RuntimeError, match="preview failed"):
        engine.preview_voice(voice)
    assert engine.tts.use_voice.call_args_list == changes * 2
    assert engine.voice_source == "anna"


def test_voice_manager_import_record_list_delete(tmp_path: Path):
    import soundfile as sf
    from velvi.voices import delete_managed_voice, import_voice_file, list_custom_voices, save_recorded_voice

    voices_dir = tmp_path / "voices"
    voices_dir.mkdir()
    src = tmp_path / "sample.wav"
    t = np.arange(SAMPLE_RATE, dtype=np.float32) / SAMPLE_RATE
    stereo = np.stack([0.3 * np.sin(2 * np.pi * 220 * t), 0.3 * np.sin(2 * np.pi * 220 * t)], axis=1)
    sf.write(str(src), stereo, SAMPLE_RATE)

    imp = import_voice_file(src, "My Test Clone", voices_dir=voices_dir)
    assert imp.managed is True
    assert imp.duration_s == pytest.approx(1.0, abs=0.05)
    assert Path(imp.source).parent == voices_dir.resolve()

    rec = save_recorded_voice(0.2 * np.sin(2 * np.pi * 330 * t), SAMPLE_RATE, "Mic Test", voices_dir=voices_dir)
    assert rec.managed is True
    assert Path(rec.source).is_file()

    # Refuses deleting files outside managed directory
    with pytest.raises(PermissionError):
        delete_managed_voice(src, voices_dir=voices_dir)

    assert delete_managed_voice(imp.source, voices_dir=voices_dir) is True
    assert not Path(imp.source).exists()


def test_global_input_hook_matching_swallow_and_capture():
    from velvi.win_hooks import GlobalInputHook

    events: list[str] = []
    active = {"val": False}
    hook = GlobalInputHook(
        on_pause_toggle=lambda: events.append("pause"),
        on_read_trigger=lambda: events.append("read"),
        is_active_fn=lambda: active["val"],
        read_trigger="mouse:xbutton2",
        pause_trigger="mouse:xbutton1",
        read_swallow_mode="when_active",
        debounce_s=0.0,
    )
    # Pause ALWAYS passes through (returns False)
    assert hook._handle_binding_down("mouse:xbutton1", is_mouse=True) is False
    assert hook._handle_binding_up("mouse:xbutton1", is_mouse=True) is False
    assert events[-1] == "pause"

    # Read passes through when idle, swallows when active
    assert hook._handle_binding_down("mouse:xbutton2", is_mouse=True) is False
    assert hook._handle_binding_up("mouse:xbutton2", is_mouse=True) is False
    active["val"] = True
    assert hook._handle_binding_down("mouse:xbutton2", is_mouse=True) is True
    assert hook._handle_binding_up("mouse:xbutton2", is_mouse=True) is True
    assert events == ["pause", "read", "read"]

    # Capture collects the chord until the first release.
    captured: list[str | None] = []
    hook.start_capture(lambda b: captured.append(b))
    assert hook._handle_binding_down("mouse:xbutton1", is_mouse=True) is True
    assert not captured
    assert hook._handle_binding_up("mouse:xbutton1", is_mouse=True) is True
    assert captured == ["mouse:xbutton1"]


def test_winrt_ocr_and_sequence_alignment():
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor, QFont, QImage, QPainter
    from PySide6.QtWidgets import QApplication
    from velvi.screen_locator import locate_segments_in_image

    app = QApplication.instance() or QApplication([])

    def render_page(text: str) -> tuple[bytes, int, int, QRectF]:
        w, h = 760, 180
        img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(QColor(18, 22, 29))
        p = QPainter(img)
        p.setPen(QColor(225, 232, 240))
        p.setFont(QFont("Segoe UI", 14))
        p.drawText(QRectF(24, 24, w - 48, h - 48), Qt.TextFlag.TextWordWrap, text)
        p.end()
        return bytes(img.constBits()), w, h, QRectF(100, 100, w, h)

    full_text = (
        "Highlight any text across Chrome, Edge, or Antigravity and press MB5 to hear it read aloud. "
        "Hover over any word directly on the original page to jump straight there immediately."
    )
    segs = segment_text(full_text)

    # 1. Full text visible
    raw, w, h, host = render_page(full_text)
    res_full = locate_segments_in_image(segs, raw, w, h, host, dpr=1.0, phys_origin=(100.0, 100.0))
    assert len(res_full.word_rects) >= 18
    assert len(res_full.word_rects_phys) == len(res_full.word_rects)
    assert res_full.min_flat_idx == 0

    # 2. Partial/scrolled viewport (only second sentence on screen!)
    partial_text = "Hover over any word directly on the original page to jump straight there immediately."
    raw_p, wp, hp, host_p = render_page(partial_text)
    res_part = locate_segments_in_image(segs, raw_p, wp, hp, host_p, dpr=1.0, phys_origin=(100.0, 100.0))
    assert len(res_part.word_rects) >= 10
    assert res_part.min_flat_idx is not None and res_part.min_flat_idx >= 10

    # 3. Unrelated text -> zero ghost boxes!
    raw_u, wu, hu, host_u = render_page("Completely unrelated shopping list bananas apples coffee beans.")
    res_unrel = locate_segments_in_image(segs, raw_u, wu, hu, host_u, dpr=1.0, phys_origin=(100.0, 100.0))
    assert len(res_unrel.word_rects) == 0


def test_inplace_highlight_overlay_offscreen():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QRectF
    from PySide6.QtWidgets import QApplication
    from velvi.ui.highlight_overlay import InPlaceHighlightOverlay

    app = QApplication.instance() or QApplication([])
    ov = InPlaceHighlightOverlay()
    host = QRectF(50, 50, 500, 200)
    rects = {
        (0, 0): QRectF(80, 90, 52, 20),
        (0, 1): QRectF(140, 90, 44, 20),
        (0, 2): QRectF(192, 90, 70, 20),
        (0, 3): QRectF(80, 122, 60, 20),
    }
    ov.set_word_rects(rects, host)
    for mode in ("word", "sentence", "off"):
        ov.set_active(mode, 0, 1)
        ov.set_hovered((0, 2))
        ov.tick(0.05)
        ov.grab()
    assert len(ov._seg_rects[0]) == 2  # Merged into 2 visual line bars!
    ov.close()
    app.processEvents()


# ---------------- 3. Audio player (no hardware output required for state/stretch tests) ----------------


def test_short_gestures_have_soft_edges_and_opposite_pitch_motion():
    import io
    import wave
    from velvi.audio_player import EarconPlayer

    cues = EarconPlayer()
    first, second = cues.pop_times
    assert .010 < first < .030 and .085 < second - first < .105

    def dominant_frequency(samples, offset_ms):
        start = SAMPLE_RATE * offset_ms // 1000
        frame = samples[start:start + SAMPLE_RATE // 50]
        spectrum = np.abs(np.fft.rfft(frame * np.hanning(len(frame)), n=4096))
        return np.fft.rfftfreq(4096, 1 / SAMPLE_RATE)[spectrum.argmax()]

    pitches = []
    for data in (cues._start_wav, cues._stop_wav):
        with wave.open(io.BytesIO(data), "rb") as wav:
            assert wav.getframerate() == SAMPLE_RATE
            assert wav.getnchannels() == 1 and wav.getsampwidth() == 2
            samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2") / 32768
        assert .1 < len(samples) / SAMPLE_RATE < .2
        assert samples[0] == samples[-1] == 0
        assert .1 < np.abs(samples).max() < .25
        # Both tones land in their second bubble, after the quiet gap.
        tail_ms = round(second * 1000) + 7
        pitches.append((dominant_frequency(samples, 10), dominant_frequency(samples, tail_ms)))
    (pop_onset, pop_tail), (tap_onset, tap_tail) = pitches
    assert pop_tail > pop_onset + 100
    assert tap_tail < tap_onset - 40
    assert pop_tail > 2 * tap_tail


def test_earcon_player_nonblocking():
    from velvi.audio_player import EarconPlayer

    earcons = EarconPlayer(enabled=True)
    earcons.play_start()
    time.sleep(0.05)
    earcons.play_stop()
    time.sleep(0.05)


def test_audio_player_speed_seek_pause_and_visualizer():
    needed: list[int] = []
    player = SegmentAudioPlayer(
        sample_rate=SAMPLE_RATE,
        volume=0.8,
        speed=1.0,
        on_need_segment=lambda idx: needed.append(idx),
    )
    try:
        segs = segment_text("One two three four. Five six seven eight.")
        assert len(segs) == 2
        # Build synthetic 1.0s tones for each segment
        t = np.arange(SAMPLE_RATE, dtype=np.float32) / SAMPLE_RATE
        tone1 = (0.25 * np.sin(2 * np.pi * 330 * t)).astype(np.float32)
        tone2 = (0.25 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
        align_words_to_audio(segs[0], tone1, SAMPLE_RATE)
        align_words_to_audio(segs[1], tone2, SAMPLE_RATE)

        player.start_session(segs, session_id=1)
        player.add_segment_audio(1, 0, tone1)
        player.add_segment_audio(1, 1, tone2)
        snap = player.get_timeline()
        assert snap["state"] == "playing"
        assert snap["total_s"] == pytest.approx(2.0, abs=0.02)
        assert snap["is_exact"] is True
        assert snap["buffered_frac"] == pytest.approx(1.0, abs=0.01)

        # Pause/Resume toggle
        assert player.toggle_pause() == "paused"
        assert player.toggle_pause() == "playing"

        # Seek to second segment
        player.seek_to_word(1, 0)
        snap2 = player.get_timeline()
        assert snap2["active_seg"] == 1
        assert snap2["elapsed_s"] >= 0.95

        # Speed change preserves fractional timeline & halves display duration at 2.0x
        for spd in (0.5, 1.5, 2.0):
            player.set_speed(spd)
            time.sleep(0.25)
            sn = player.get_timeline()
            assert sn["total_s"] == pytest.approx(2.0 / spd, abs=0.05)

        # Audio callback produces real visualizer energy
        out = np.zeros((1024, 1), dtype=np.float32)
        player.set_speed(1.0)
        player.seek_to_word(0, 0)
        player._audio_callback(out, 1024, None, None)
        rms, bands = player.get_visualizer_frame()
        assert rms > 0.05
        assert len(bands) == 5
        assert max(bands) > 0.05

        # Volume mute zeros output buffer while keeping visualizer alive
        player.set_muted(True)
        out_muted = np.ones((1024, 1), dtype=np.float32)
        player._audio_callback(out_muted, 1024, None, None)
        assert float(np.max(np.abs(out_muted))) == 0.0
    finally:
        player.close()


# ---------------- 4. Real VelvetEngine integration test ----------------


def test_installed_voice_library_is_private(tmp_path, monkeypatch):
    from velvi import voices

    project = tmp_path / "program" / "1.4.0"
    data = tmp_path / "local"
    sibling = project.parent / "outputs" / "voices"
    sibling.mkdir(parents=True)
    (sibling / "outside.wav").touch()
    managed = data / "voices"
    managed.mkdir(parents=True)
    monkeypatch.setattr(voices, "PROJECT_ROOT", project)
    monkeypatch.setattr(voices, "APP_DATA_DIR", data)
    monkeypatch.setattr(voices, "resolve_voices_dir", lambda: managed)
    assert voices.list_custom_voices() == []
    (managed / "mine.wav").touch()
    assert [v.name for v in voices.list_custom_voices()] == ["mine"]
    monkeypatch.setattr(voices, "APP_DATA_DIR", project)
    assert {v.name for v in voices.list_custom_voices()} == {"mine", "outside"}


def test_velvet_engine_hybrid_gpu_norm_cpu_48k_lavasr():
    voice_path = os.environ.get("VELVI_TEST_VOICE")
    if not voice_path:
        pytest.skip("Set VELVI_TEST_VOICE to a test recording to run the GPU integration test.")

    engine = VelvetEngine()
    try:
        engine.load(voice=voice_path)
        assert engine.ready is True
        assert engine.normalizer_is_gpu is True
        assert "anna" in engine.presets

        segs = segment_text("In 2026, flow_gain = 0.9 runs at 48 kHz. Second sentence tests streaming cancellation.")
        assert len(segs) == 2

        received: list[tuple[int, np.ndarray]] = []
        sess = SynthesisSession(
            engine=engine,
            session_id=7,
            segments=segs,
            on_segment_ready=lambda _sid, idx, pcm: received.append((idx, pcm)),
        )
        sess.start()
        deadline = time.monotonic() + 20.0
        while len(received) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert len(received) == 2
        assert received[0][0] == 0
        assert received[0][1].dtype == np.float32
        assert len(received[0][1]) > SAMPLE_RATE * 0.5
        assert "forty eight" in segs[0].normalized_text.lower() or "48" in segs[0].normalized_text
        assert segs[0].actual_duration_s is not None

        if engine.aligner is not None:
            # Known onsets: repeat the same spoken clip at uneven intervals.
            clip = engine.synthesize_sentence("Wait.")
            active = np.flatnonzero(np.abs(clip) > np.max(np.abs(clip)) * 0.045)
            clip = clip[active[0]:active[-1] + 1]
            gap = np.zeros(SAMPLE_RATE // 5, np.float32)
            speech = np.concatenate([gap, clip, gap, clip, np.tile(gap, 6), clip, gap])
            repeat = segment_text("Wait wait wait.")[0]
            align_words_to_audio(repeat, speech)
            assert engine.aligner.align(repeat, speech, SAMPLE_RATE)
            expected = (2 * len(clip) + 8 * len(gap)) / SAMPLE_RATE
            assert repeat.words[2].start_s == pytest.approx(expected, abs=0.16)

        # Verify clean cancellation on second session
        segs2 = segment_text("First cancel check. Second cancel check. Third cancel check. Fourth cancel check.")
        rec2: list[int] = []
        sess2 = SynthesisSession(
            engine=engine,
            session_id=8,
            segments=segs2,
            on_segment_ready=lambda _sid, idx, _pcm: rec2.append(idx),
        )
        sess2.start()
        time.sleep(0.05)
        sess2.cancel()
        sess2._thread.join(timeout=5.0)
        assert not sess2._thread.is_alive()
    finally:
        engine.close()


# ---------------- 5. Offscreen Qt UI tests ----------------


def test_blob_and_overlay_ui_offscreen():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QApplication

    from velvi.ui.blob_widget import BlobWidget, _hsl_color
    from velvi.ui.reader_overlay import ReaderOverlayWidget
    from velvi.ui.settings_dialog import SettingsDialog

    app = QApplication.instance() or QApplication([])

    blob = BlobWidget()
    # Verify 5 circles exist and blue saturation strictly decreases down the stack
    sats = [c[1] for c in blob.BTN_COLORS]
    assert len(sats) == 5
    assert sats == sorted(sats, reverse=True) and len(set(sats)) == 5
    # Verify progressive QColor HSV/HSL saturation matches
    q_sats = [_hsl_color(*c).hslSaturationF() for c in blob.BTN_COLORS]
    assert all(q_sats[i] > q_sats[i + 1] for i in range(4))

    # Verify morph continuity at t=0.0, 0.5, 1.0
    for t in (0.0, 0.5, 1.0):
        pts = blob.scrubber_curve_points(t)
        assert len(pts) == 64
        assert all(np.isfinite(pt.x()) and np.isfinite(pt.y()) for pt in pts)

    p0_top = blob.scrubber_curve_points(0.0)[0]
    p1_bot = blob.scrubber_curve_points(1.0)[-1]
    assert p1_bot.y() > p0_top.y() + 250.0  # Unrolled downward past all 5 buttons

    # Compact -> expanded animation advances smoothly and preserves progress
    blob.set_state_snapshot(
        state="playing",
        elapsed_s=42.0,
        total_s=157.0,
        is_exact=True,
        progress=42.0 / 157.0,
        buffered_frac=0.8,
        volume=0.85,
        muted=False,
        speed=2.0,
        highlight_mode="word",
        auto_scroll=True,
        vis_rms=0.22,
        vis_bands=(0.4, 0.6, 0.3, 0.5, 0.2),
    )
    blob.set_expanded(True, instant=False)
    for _ in range(30):
        blob.tick(dt=0.02, cursor_global=QPointF(600, 400))
    assert blob._morph_t > 0.99

    # Button 2 (index 2, directly above Volume index 3) is Auto-Scroll
    c2, _, _ = blob.button_center(2)
    c3, _, _ = blob.button_center(3)
    assert c2.y() < c3.y()

    # Hover slider reveal flags
    blob.force_slider_reveal("volume", 1.0)
    assert blob._vol_hover_t == 1.0
    blob.grab()  # Ensure paintEvent completes cleanly with sliders open

    # Reader overlay word layout & click-to-seek hit-testing
    overlay = ReaderOverlayWidget()
    segs = segment_text("Click any word right here to jump immediately.")
    overlay.set_segments(segs)
    overlay.resize(480, 220)
    overlay._flow._relayout(460)
    clicked: list[tuple[int, int]] = []
    overlay.word_clicked.connect(lambda si, wi: clicked.append((si, wi)))
    target = overlay._flow._word_lookup[(0, 2)]
    hit = overlay._flow._hit_test(target.rect.center())
    assert hit is not None and (hit.seg_idx, hit.word_idx) == (0, 2)
    overlay.update_highlight("word", 0, 2, True)
    overlay.grab()

    # Verify Settings gear companion button emits settings_clicked
    settings_emitted = []
    blob.settings_clicked.connect(lambda: settings_emitted.append(True))
    blob._hovered_settings = True
    blob.settings_clicked.emit()
    assert settings_emitted == [True]
    blob._hovered_settings = False

    # Settings Studio instantiates all five tabs cleanly
    dlg = SettingsDialog(ReaderSettings(), ["anna", "alba"], normalizer_mode="GPU")
    assert dlg._tabs.count() == 5
    dlg.close()
    overlay.close()
    blob.close()
    app.processEvents()


# ---------------- 6. Windows startup registration ----------------


def test_windows_startup_registration():
    cmd = set_startup_enabled(True)
    assert cmd is not None
    assert "pythonw.exe" in cmd.lower()
    assert "launch_velvi.pyw" in cmd
    assert is_startup_enabled() is True
    assert VALUE_NAME == "Velvi"
    assert build_startup_command() == cmd
