"""Regression coverage for page tracking and audible word timing."""

import ctypes
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QColor, QFont, QImage, QPainter
from PySide6.QtWidgets import QApplication

from velvi import screen_locator as locator
from velvi.audio_player import SegmentAudioPlayer
from velvi.scroll_tracker import PageFollow, ScrollTracker, WheelGlide
from velvi.text_capture import INPUT
from velvi.text_segments import align_words_to_audio, segment_text
from velvi.ui.highlight_overlay import InPlaceHighlightOverlay
from velvi.word_alignment import spoken_words


def test_wheel_and_clipboard_share_win32_signature(monkeypatch):
    # Use a typed stub. A plain mock would accept the incompatible pointer.
    signature = locator.user32.SendInput.argtypes
    assert signature[1] == ctypes.POINTER(INPUT)
    sent = []

    @ctypes.WINFUNCTYPE(ctypes.c_uint, *signature)
    def send(count, inputs, size):
        sent.append((count, ctypes.c_int32(inputs[0].mi.mouseData).value, size))
        return count

    monkeypatch.setattr(locator.user32, "SendInput", send)
    monkeypatch.setattr(locator.user32, "GetAsyncKeyState", lambda key: 0)
    monkeypatch.setattr(locator, "get_foreground_root_hwnd", lambda: 1)
    rect = QRectF(0, 0, 500, 500)
    assert locator.send_smooth_scroll(1, rect, -120, rect.center())
    assert not locator.send_smooth_scroll(2, rect, 120, rect.center())
    assert sent == [(1, -120, ctypes.sizeof(INPUT))]


def test_follow_targets_reading_pane_without_moving_pointer(monkeypatch):
    posted = []
    host = QRectF(-600, 20, 500, 400)
    monkeypatch.setattr(locator, "get_foreground_root_hwnd", lambda: 17)
    monkeypatch.setattr(locator, "get_window_logical_rect", lambda hwnd: (host, 1.5, (-900, 30)))
    monkeypatch.setattr(locator, "_reading_pane", lambda hwnd, point: 18)
    monkeypatch.setattr(locator.user32, "GetAncestor", lambda hwnd, flag: 17)
    monkeypatch.setattr(locator.user32, "GetAsyncKeyState", lambda key: 0)
    monkeypatch.setattr(locator.user32, "PostMessageW", lambda *args: posted.append(args) or 1)
    monkeypatch.setattr(locator.user32, "SendInput", lambda *args: pytest.fail("unexpected wheel injection"))
    assert locator.send_smooth_scroll(17, host, -120, QPointF(600, 10), host.center())
    assert posted == [(18, 0x020A, (-120 & 0xffff) << 16, (330 << 16) | (-525 & 0xffff))]
    monkeypatch.setattr(locator.user32, "GetAsyncKeyState", lambda key: 0x8000 if key == 17 else 0)
    assert not locator.send_smooth_scroll(17, host, -120, QPointF(), host.center())
    assert len(posted) == 1


def test_page_centering_and_bounded_recovery():
    follow = PageFollow()
    host = QRectF(20, 100, 700, 600)
    key = (0, 4)
    for y, expected in ((290, 120), (390, 0), (490, -120)):
        mapping = {key: QRectF(70, y, 50, 20)}
        assert follow.plan(host, mapping, key, 4, 4, 4) == expected
    follow.manual(-360)
    follow.manual(120)
    assert follow.plan(host, {}, key, 4, None, None) == 240
    follow.sent(240, recovering=True)
    assert follow.plan(host, {}, key, 4, None, None) == 0
    follow.manual(120)
    assert follow.plan(host, {}, key, 4, None, None) == -120
    follow.observe(mapping, None)
    assert follow.plan(host, {}, key, 4, None, None) == 0


@pytest.mark.parametrize("total,whole", [(960, False), (-661, False), (19, False), (-720, True)])
def test_glide_is_monotonic_and_delivers_exact_wheel_total(total, whole):
    glide = WheelGlide(total, 0.0, True, False, whole)
    changes = []
    for t in np.arange(0, 1.3, 0.017):
        change = glide.advance(t)
        glide.delivered += change
        if change:
            changes.append(change)
    assert len(changes) > 2
    assert sum(changes) == total
    assert all(change * total > 0 for change in changes)
    if whole:
        assert all(change % 120 == 0 for change in changes)


def test_glide_uses_measured_distance_only_once():
    glide = WheelGlide(180, 0, False, False, False, delivered=180)
    assert glide.finish_centering(0.3, 90, 45)
    assert 0 < glide.total < 90 and glide.prior == 180
    glide.delivered += glide.advance(0.6)
    assert not glide.finish_centering(0.6, 100, 35)


def _find_passage(text, screen, original=None, hint=None):
    words = []
    for line, sentence in enumerate(screen):
        y = 20 + line * 28
        for i, token in enumerate(sentence.split()):
            rect = QRectF(i * 56, y, 50, 19)
            words.append(locator.OcrWord(token, locator.normalize_token(token), rect, rect.getRect(), line))
    return locator.align_segments_to_ocr_words(
        segment_text(text), words, QRectF(0, 0, 1200, 400), original=original, cursor_hint=hint
    )


def test_scroll_rejects_repeated_pair_and_scattered_votes():
    text = "The reader waits for 2 seconds before following the selected passage again."
    first = _find_passage(text, [text])
    assert first.context
    for other in ("Next update in 2 seconds", "The time for 2 seconds of the show again"):
        assert not _find_passage(text, [other], first.context).word_rects
    partial = _find_passage(text, ["before following the selected passage again"], first.context)
    assert len(partial.word_rects) == 6


def test_short_selection_uses_original_neighbors_even_if_cursor_favors_copy():
    original = "The reader waits 2 seconds before following the selection"
    copy = "An alarm takes 2 seconds to sound when ready"
    first = _find_passage("2 seconds", [original])
    assert first.context
    assert not _find_passage("2 seconds", [copy], first.context).word_rects
    restored = _find_passage("2 seconds", [copy, original], first.context, QPointF(180, 27))
    assert len(restored.word_rects) == 2
    assert all(rect.top() == 48 for rect in restored.word_rects.values())


def test_repeated_phrase_and_punctuation_indices():
    host = QRectF(0, 0, 500, 300)
    words = [
        locator.OcrWord(word, word, QRectF(i * 70, y, 60, 15), (i * 70, y, 60, 15), y)
        for y in (20, 120) for i, word in enumerate(["over", "again"])
    ]
    res = locator.align_segments_to_ocr_words(
        segment_text("over — again"), words, host, cursor_hint=QPointF(96, 126)
    )
    assert res.min_flat_idx == 0 and res.max_flat_idx == 2
    assert res.word_rects[(0, 0)].y() == res.word_rects[(0, 2)].y() == 120
    res = locator.align_segments_to_ocr_words(
        segment_text("over again over again"), words[:2], host, expected_flat_idx=3
    )
    assert (res.min_flat_idx, res.max_flat_idx) == (2, 3)


def test_overlay_wrap_and_missing_word():
    app = QApplication.instance() or QApplication([])
    overlay = InPlaceHighlightOverlay()
    overlay.set_active("word", 0, 0)
    overlay.set_word_rects(
        {(0, 0): QRectF(420, 50, 50, 17), (0, 1): QRectF(40, 71, 40, 17)},
        QRectF(0, 0, 500, 200),
    )
    overlay.set_active("word", 0, 1)
    assert overlay._anim_rect == overlay._target_rect
    overlay.set_active("word", 0, 2)
    assert overlay._anim_rect is None
    overlay.close()


def test_windows_ocr_scroll_motion_and_hit_targets():
    app = QApplication.instance() or QApplication([])
    lines = [
        "The quick brown fox jumps past the old barn.",
        "Gentle breezes carry the sound across the water.",
        "Bright stars illuminate the evening sky.",
        "The final story ends beside the lighthouse.",
    ]
    host = QRectF(-640, 40, 640, 240)

    def capture(offset, blank=False):
        img = QImage(960, 360, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(QColor("#171820"))
        p = QPainter(img)
        font = QFont("Segoe UI")
        font.setPixelSize(28)
        p.setFont(font)
        p.setPen(QColor("white"))
        if not blank:
            for i, line in enumerate(lines):
                y = 68 + i * 72 + offset
                p.fillRect(25, y - 30, 720, 40, QColor("#2959aa"))
                p.drawText(30, y, line)
        p.end()
        return bytes(img.constBits()), 960, 360, host, 1.5, (-960, 60)

    frame = capture(0)
    result = locator.locate_segments_in_image(segment_text(" ".join(lines)), *frame[:5], phys_origin=frame[5])
    assert len(result.word_rects) >= 26
    tracker = ScrollTracker(result, frame)
    for dy in (0, -14, -57, -110, -51, 12, 0):
        assert tracker.measure(capture(dy)) == dy
        moved = tracker.translated(dy)
        key = (2, 1)
        assert moved.word_rects[key].y() == pytest.approx(result.word_rects[key].y() + dy / 1.5)
        assert moved.word_rects_phys[key][1] == result.word_rects_phys[key][1] + dy
        if dy == -110:
            assert (0, 0) not in moved.word_rects
    assert tracker.measure(capture(0, blank=True)) is None


def test_normalized_words_retain_display_indices():
    seg = segment_text("In 2026, flow_gain = 0.9 runs at 48 kHz.")[0]
    seg.normalized_text = "In twenty twenty six, flow gain equals zero point nine runs at forty eight kHz."
    assert [i for i, _ in spoken_words(seg)] == [0, 1, 1, 1, 2, 2, 3, 4, 4, 4, 5, 6, 7, 7, 8]


def test_dac_time_across_segments_and_finish(monkeypatch):
    now = [100.]
    monkeypatch.setattr("velvi.audio_player.time.monotonic", lambda: now[0])
    monkeypatch.setattr(SegmentAudioPlayer, "_ensure_stream", lambda self: None)
    finished = []
    player = SegmentAudioPlayer(sample_rate=1000, on_finished=lambda: finished.append(True))
    try:
        segments = segment_text("One two. Three four.")
        player.start_session(segments, 1)
        for i, segment in enumerate(segments):
            pcm = np.ones(100, dtype=np.float32)
            align_words_to_audio(segment, pcm, 1000)
            player.add_segment_audio(1, i, pcm)
        times = SimpleNamespace(outputBufferDacTime=1.2, currentTime=1.)
        out = np.zeros((256, 1), np.float32)
        player._audio_callback(out, len(out), times, None)
        assert not finished
        for delay, seg, word in [(0, 0, 0), (.27, 0, 1), (.31, 1, 0), (.39, 1, 1)]:
            now[0] = 100 + delay
            snap = player.get_timeline()
            assert (snap["active_seg"], snap["active_word"]) == (seg, word)
        now[0] = 100.41
        player._audio_callback(out, len(out), times, None)
        assert finished == [True]
        player.seek_to_word(0, 1)
        assert player.get_timeline()["active_seg"] == 0
    finally:
        player.close()


@pytest.mark.parametrize("samples", [100, 256 + round(1000 * SegmentAudioPlayer.PAUSE_S)])
def test_pause_on_last_queued_block_can_replay(monkeypatch, samples):
    monkeypatch.setattr(SegmentAudioPlayer, "_ensure_stream", lambda self: None)
    player = SegmentAudioPlayer(sample_rate=1000)
    try:
        player.start_session(segment_text("One."), 1)
        player.add_segment_audio(1, 0, np.ones(samples, np.float32))
        out = np.zeros((256, 1), np.float32)
        times = SimpleNamespace(outputBufferDacTime=1.2, currentTime=1.)
        player._audio_callback(out, len(out), times, None)
        player.toggle_pause()
        player._audio_callback(out, len(out), times, None)
        assert player.get_timeline()["state"] == "paused"
        assert player.toggle_pause() == "playing"
        assert player.get_timeline()["elapsed_s"] == 0
        player._audio_callback(out, len(out), times, None)
        assert np.any(out)
    finally:
        player.close()


def test_slider_save_retries_with_latest_values(monkeypatch, tmp_path):
    from velvi import controller
    from velvi.config import load_settings, save_settings

    app = QApplication.instance() or QApplication([])
    path = tmp_path / "settings.json"
    monkeypatch.setattr(controller, "set_startup_enabled", lambda _: None)
    monkeypatch.setattr(controller, "load_settings", controller.ReaderSettings)
    attempts = []

    def save(settings):
        attempts.append(settings.volume)
        if len(attempts) == 1:
            raise PermissionError("File busy")
        save_settings(settings, path)

    monkeypatch.setattr(controller, "save_settings", save)
    reader = controller.ReaderController(app)
    try:
        reader._set_volume(.25)
        reader._set_volume(.66)
        assert reader.player.get_timeline()["volume"] == .66 and not attempts
        timer = reader._slider_save
        assert timer.isActive()
        timer.stop()
        timer.timeout.emit()
        assert timer.isActive() and attempts == [.66]
        reader._set_volume(.82)
        reader._set_speed(1.25)
        timer.stop()
        timer.timeout.emit()
        saved = load_settings(path)
        assert (saved.volume, saved.speed) == (.82, 1.25)
        assert attempts == [.66, .82] and not timer.isActive()
    finally:
        reader._slider_save.stop()
        reader.player.close()
        reader.inplace_overlay.close()
        reader.blob.close()
        reader.popup_overlay.close()


@pytest.mark.parametrize("seek", [False, True])
def test_settings_and_replay_reject_stale_word_boxes(monkeypatch, seek):
    from velvi import controller
    from PySide6.QtCore import Qt

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(controller, "set_startup_enabled", lambda _: None)
    monkeypatch.setattr(controller, "get_foreground_root_hwnd", lambda: 17)
    monkeypatch.setattr(controller, "load_settings", lambda: controller.ReaderSettings(dismiss_on_finish=False))
    reader = controller.ReaderController(app)
    try:
        reader._host_hwnd = 17
        reader._ui_active = True
        reader._selection_hint = QPointF(32, 27)
        reader._active_segments = segment_text("One two.")
        snap = dict(state="playing", active_seg=0, active_word=1)
        reader.player.get_timeline = lambda: snap
        old = locator.LocateResult({(0, 1): QRectF(25, 20, 40, 13)}, {(0, 1): (25, 20, 40, 13)},
                                   1, 1, QRectF(0, 0, 500, 300), 0)
        seq = reader._locate_seq
        reader._apply_mapping(old)
        assert reader._hit_enabled
        dlg = controller.SettingsDialog(reader.settings, ["anna"])
        dlg.setAttribute(Qt.WA_DontShowOnScreen)
        monkeypatch.setattr(controller, "SettingsDialog", lambda *a, **kw: dlg)
        reader.inplace_overlay.setAttribute(Qt.WA_DontShowOnScreen)
        reader._open_settings()
        reader._on_locate_done(reader._session_counter, seq, (old, None))
        assert not reader._hit_enabled and not reader.inplace_overlay._word_rects
        snap["state"] = "finished"
        dlg.reject()
        reader._on_playback_finished()
        assert not reader.inplace_overlay.isVisible() and not reader.popup_overlay.isVisible()
        reader._fruitless_auto_scrolls = 3
        requests = []
        reader._trigger_relocate = lambda: requests.append(reader._pending_cursor)
        if seek:
            reader.player.seek_to_fraction = lambda _: snap.update(state="playing")
            reader.blob.seek_requested.emit(.2)
        else:
            reader.player.toggle_pause = lambda: snap.update(state="playing") or "playing"
            reader._toggle_pause()
        reader._on_playback_finished()  # late notification from the previous pass
        assert reader._ui_active and reader.inplace_overlay.isVisible()
        assert requests == [reader._selection_hint] and not reader._fruitless_auto_scrolls
        assert not reader._hit_enabled and not reader.inplace_overlay._word_rects
    finally:
        reader._relocate_timer.stop()
        reader.player.close()
        reader.inplace_overlay.close()
        reader.blob.close()
        reader.popup_overlay.close()


def test_seek_before_synthesis_resolves_actual_word(monkeypatch):
    monkeypatch.setattr(SegmentAudioPlayer, "_ensure_stream", lambda self: None)
    player = SegmentAudioPlayer(sample_rate=1000)
    try:
        seg = segment_text("Ready now.")[0]
        player.start_session([seg], 1)
        player.seek_to_word(0, 1)
        pcm = np.ones(2000, dtype=np.float32)
        align_words_to_audio(seg, pcm, 1000)
        seg.words[1].start_s = 1.45
        player.add_segment_audio(1, 0, pcm)
        player._audio_callback(np.zeros((10, 1), np.float32), 10, None, None)
        assert player.get_timeline()["elapsed_s"] == pytest.approx(1.46)
    finally:
        player.close()

def test_scroll_rejects_late_ocr_and_clears_stale_clicks(monkeypatch):
    from velvi import controller

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(controller, "set_startup_enabled", lambda _enabled: None)
    monkeypatch.setattr(controller, "get_foreground_root_hwnd", lambda: 17)
    monkeypatch.setattr(controller, "load_settings", lambda: controller.ReaderSettings())
    reader = controller.ReaderController(app)
    try:
        reader._host_hwnd = 17
        reader._ui_active = True
        reader._session_counter = 1
        reader._locating = True
        seq = reader._locate_seq
        rects = {(0, 0): QRectF(25, 20, 40, 13)}
        old = locator.LocateResult(rects, {(0, 0): (25, 20, 40, 13)}, 0, 0, QRectF(0, 0, 500, 300), 0)
        reader.player.get_timeline = lambda: {"active_seg": 0, "active_word": 0}
        reader.inplace_overlay.set_active("word", 0, 0)
        reader._apply_mapping(old)
        reader.inplace_overlay.set_hovered((0, 0))
        reader._tracker = SimpleNamespace(samples=[1], measure=lambda cap: 0)
        assert reader.inplace_overlay._anim_rect is not None
        reader._follow.manual(-960)
        reader._glide = WheelGlide(960, 0, True, False, False, delivered=240)
        reader._on_manual_scroll(-120)
        assert reader._glide is None
        assert reader._follow.return_delta == 840
        assert reader.inplace_overlay._anim_rect is None
        assert reader.inplace_overlay._hovered_key is None
        assert not reader.inplace_overlay._word_rects
        reader._on_locate_done(1, seq, (old, None))
        assert not reader._word_rects_logical
        assert not reader._hit_enabled
        assert not reader._locating
        assert reader._relocate_timer.isActive()
        # The wheel is quiet but inertia moved the text since the OCR frame.
        monkeypatch.setattr(controller, "capture_window_image", lambda hwnd: (True,))
        reader._relocate_timer.stop()
        moving = SimpleNamespace(samples=[1], measure=lambda cap: -42)
        reader._on_locate_done(1, reader._locate_seq, (old, moving))
        assert not reader._hit_enabled
        assert not reader.inplace_overlay._word_rects
        assert reader._relocate_timer.isActive()
        # A stable fresh frame should resume on the word now being spoken.
        reader._relocate_timer.stop()
        reader.player.get_timeline = lambda: {"active_seg": 0, "active_word": 1}
        steady = SimpleNamespace(samples=[1], measure=lambda cap: 0)
        fresh = locator.LocateResult({(0, 1): QRectF(50, 80, 40, 14)}, {(0, 1): (50, 80, 40, 14)},
                                     1, 1, old.host_rect, 0)
        monkeypatch.setattr(reader.inplace_overlay, "show", lambda: None)
        reader._on_locate_done(1, reader._locate_seq, (fresh, steady))
        assert reader._hit_enabled
        assert reader.inplace_overlay._active_word == 1
        assert reader.inplace_overlay._word_rects == fresh.word_rects
    finally:
        reader._relocate_timer.stop()
        reader.player.close()
        reader.inplace_overlay.close()
        reader.blob.close()
        reader.popup_overlay.close()

def test_capture_clears_only_successful_selection_in_same_window(monkeypatch):
    from velvi import text_capture as capture

    foreground = [23]
    sent = []

    def record(count, events, size):
        sent.extend((ev.ki.wVk, ev.ki.dwFlags, ev.ki.dwExtraInfo) for ev in events)
        return count

    monkeypatch.setattr(capture.user32, "GetForegroundWindow", lambda: foreground[0])
    monkeypatch.setattr(capture.user32, "SendInput", record)
    monkeypatch.setattr(capture, "_key_pressed", lambda vk: False)
    monkeypatch.setattr(capture, "_capture_via_uia", lambda source, expected=None: ("", False))
    monkeypatch.setattr(capture, "_capture_via_clipboard", lambda source: "")
    assert not capture.capture_selected_text(23)
    assert not sent

    monkeypatch.setattr(capture, "_capture_via_clipboard", lambda source: "selected")
    assert capture.capture_selected_text(23) == "selected"
    assert sent == [(0x27, 1, locator.VELVI_INJECTED_TAG), (0x27, 3, locator.VELVI_INJECTED_TAG)]
    sent.clear()

    def delayed_range(source, expected=None):
        return (expected, True) if expected else ("", False)

    monkeypatch.setattr(capture, "_capture_via_uia", delayed_range)
    assert capture.capture_selected_text(23) == "selected"
    assert not sent

    def switch_window(source):
        foreground[0] = 99
        return "already captured"

    monkeypatch.setattr(capture, "_capture_via_clipboard", switch_window)
    assert capture.capture_selected_text(23) == "already captured"
    assert not sent

    monkeypatch.setattr(capture, "_capture_via_uia", lambda source: ("already cleared", True))
    assert capture.capture_selected_text(99) == "already cleared"
    assert not sent
    monkeypatch.setattr(capture, "_capture_via_uia", lambda source: ("still selected", False))
    monkeypatch.setattr(capture, "_key_pressed", lambda vk: vk == capture.VK_SHIFT)
    assert capture.capture_selected_text(99) == "still selected"
    assert not sent


def test_popup_hides_highlight_during_manual_scroll():
    from velvi.ui.reader_overlay import ReaderOverlayWidget

    app = QApplication.instance() or QApplication([])
    popup = ReaderOverlayWidget()
    popup.set_segments(segment_text("We keep speaking while scrolling."))
    popup.update_highlight("word", 0, 0, True)
    popup._manual_scroll()
    popup.update_highlight("word", 0, 1, True)
    assert popup._flow._highlight_mode == "off"
    popup._scroll_quiet.stop()
    popup.update_highlight("word", 0, 2, True)
    assert popup._flow._highlight_mode == "word"
    assert popup._flow._active_word == 2
    popup.close()


def test_popup_returns_even_if_the_word_has_not_changed(monkeypatch):
    from velvi.ui import reader_overlay

    app = QApplication.instance() or QApplication([])
    popup = reader_overlay.ReaderOverlayWidget()
    popup.set_segments(segment_text("Follow this sentence."))
    popup._flow.appearance.scroll_return_delay = 3.5
    clock = SimpleNamespace(now=1.0)
    monkeypatch.setattr(reader_overlay, "time", SimpleNamespace(monotonic=lambda: clock.now))
    popup.update_highlight("word", 0, 0, True)
    popup._manual_scroll()
    clock.now = 3.0
    popup._manual_scroll()
    popup._scroll_quiet.stop()
    clock.now = 6.4
    popup.update_highlight("word", 0, 0, True)
    assert popup._user_scrolled_away
    clock.now = 6.5
    popup.update_highlight("word", 0, 0, True)
    assert not popup._user_scrolled_away
    assert popup._target_scroll_y is not None
    popup.close()


def test_nested_document_deselection_waits_for_provider(monkeypatch):
    from velvi import text_capture as capture

    state = {"value": "the selected passage", "pending": False, "polls": 0}

    class Selection:
        def __init__(self):
            self.text = state["value"]

        def GetText(self, limit):
            return self.text if limit < 0 else self.text[:limit]

        def MoveEndpointByRange(self, start, other, end, waitTime):
            assert (start, end) == (0, 1) and other is self
            self.text = ""

        def Select(self, waitTime):
            state["pending"] = True

    def get_selection():
        if state["pending"]:
            state["polls"] += 1
            if state["polls"] >= 3:
                state["value"] = ""
        return [Selection()]

    pattern = SimpleNamespace(GetSelection=get_selection)
    node = SimpleNamespace(GetPattern=lambda pid: pattern, NativeWindowHandle=0)
    for _ in range(16):
        node = SimpleNamespace(GetPattern=lambda pid: None, NativeWindowHandle=0, GetParentControl=lambda n=node: n)
    monkeypatch.setattr(capture.user32, "GetForegroundWindow", lambda: 17)
    found, selected, text = capture._selected_range(node, 17, 42)
    assert text == "the selected passage"
    assert capture._clear_range(17, found, selected)
    assert state["polls"] == 3
    assert not state["value"]


def test_spoken_and_hover_word_tints_have_no_border_or_double_paint():
    app = QApplication.instance() or QApplication([])
    overlay = InPlaceHighlightOverlay()
    overlay.set_word_rects(
        {(0, 0): QRectF(20, 15, 60, 18), (0, 1): QRectF(110, 15, 60, 18)},
        QRectF(0, 0, 190, 50),
    )
    overlay.set_active("word", 0, 0)
    overlay.set_hovered((0, 1))

    def render():
        image = QImage(190, 50, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(0)
        overlay.render(image)
        return image

    image = render()
    for x, alpha in [(50, 92), (140, 54)]:
        assert image.pixelColor(x, 24).alpha() == alpha
        # All four corners of the word are inside the tint. The fade lives
        # in the extra padding, leaving a clear margin around the text.
        for edge_x in (x - 30, x + 29):
            for edge_y in (15, 32):
                assert image.pixelColor(edge_x, edge_y).alpha() >= alpha * 0.85
        assert 0 < image.pixelColor(x, 12).alpha() < alpha
        assert 0 < image.pixelColor(x - 34, 24).alpha() < alpha
        assert image.pixelColor(x - 34, 12).alpha() < image.pixelColor(x, 12).alpha()
        assert image.pixelColor(x, 8).alpha() == 0
        assert max(image.pixelColor(x, y).alpha() for y in range(50)) == alpha
    overlay.set_hovered((0, 0))
    assert render().pixelColor(50, 24).alpha() == 92
    overlay.close()


def test_all_highlight_styles_render_separate_spoken_and_hover_colors():
    from velvi.config import HIGHLIGHT_STYLES, ReaderSettings

    app = QApplication.instance() or QApplication([])
    overlay = InPlaceHighlightOverlay()
    overlay.set_word_rects(
        {(0, 0): QRectF(20, 15, 60, 18), (1, 0): QRectF(110, 15, 60, 18)},
        QRectF(0, 0, 190, 50),
    )
    overlay.set_hovered((1, 0))
    for mode in ("word", "sentence"):
        overlay.set_active(mode, 0, 0)
        shapes = set()
        for style in HIGHLIGHT_STYLES:
            overlay.set_appearance(ReaderSettings(highlight_style=style, hover_style=style,
                                                  highlight_color="#ff0000", hover_color="#00ff00"))
            image = QImage(190, 50, QImage.Format_RGBA8888)
            image.fill(0)
            overlay.render(image)
            pixels = np.frombuffer(image.constBits(), np.uint8).reshape(50, 190, 4)
            assert pixels[:, :95, 0].any() and not pixels[:, :95, 1].any()
            assert pixels[:, 95:, 1].any() and not pixels[:, 95:, 0].any()
            shapes.add(pixels[:, :, 3].tobytes())
        assert len(shapes) == 5
    overlay.close()
