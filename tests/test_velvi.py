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
    path = tmp_path / "settings.json"
    s = ReaderSettings(speed=9.9, volume=-0.5, highlight_mode="bogus", mouse_trigger="invalid", auto_scroll=False)
    save_settings(s, path)
    loaded = load_settings(path)
    assert loaded.speed == 2.5
    assert loaded.volume == 0.0
    assert loaded.highlight_mode == "word"
    assert loaded.mouse_trigger == "none"
    assert loaded.auto_scroll is False


# ---------------- 3. Audio player (no hardware output required for state/stretch tests) ----------------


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


def test_velvet_engine_hybrid_gpu_norm_cpu_48k_lavasr():
    voice_path = ROOT.parent / "outputs" / "voices" / "clone_eye_0ba87a.wav"
    if not voice_path.is_file():
        pytest.skip("User reference voice file not present in this checkout.")

    engine = VelvetEngine()
    try:
        engine.load(voice=str(voice_path))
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

    # Settings dialog instantiates cleanly
    dlg = SettingsDialog(ReaderSettings(), ["anna", "alba"], normalizer_mode="GPU")
    assert dlg is not None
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
