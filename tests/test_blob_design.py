"""Visual geometry and interaction regressions for the floating player."""

import math

import pytest
from PySide6.QtCore import QAbstractAnimation, QEvent, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from velvi.ui.blob_widget import BlobWidget, _hsl_color


@pytest.fixture
def blob():
    app = QApplication.instance() or QApplication([])
    widget = BlobWidget()
    yield widget
    widget.close()
    app.processEvents()


def test_polished_palette_and_slanted_foot(blob):
    assert [_hsl_color(*c).name() for c in blob.BTN_COLORS] == [
        "#24b5fe", "#4bc1fa", "#6fccf8", "#8ed6f6", "#acdff4"
    ]
    blob.set_expanded(True, instant=True)
    image = blob.grab().toImage()
    scale = image.devicePixelRatio()

    def pixel(dx, dy):
        return image.pixelColor(round((blob.TRACK_X + dx) * scale), round((blob.TRACK_BOT_Y + dy) * scale))

    assert pixel(-4, 1).name() == "#414d6a"
    assert pixel(4, 1).alpha() == 0
    assert pixel(4, -11).name() == "#414d6a"


def test_blob_and_bars_render_the_specified_colors(blob):
    blob.set_expanded(True, instant=True)
    blob._progress = 0.5
    blob.force_slider_reveal("volume")
    blob.force_slider_reveal("speed")
    image = blob.grab().toImage()
    scale = image.devicePixelRatio()

    def pixel(x, y):
        return image.pixelColor(round(x * scale), round(y * scale)).name()

    assert pixel(blob.BLOB_CX, blob.BLOB_CY) == "#005fa3"
    assert pixel(blob.BLOB_CX - 20, blob.BLOB_CY) == "#03a0f0"
    assert pixel(blob.TRACK_X, 100) == "#979dff"
    for idx in (3, 4):
        rect = blob._slider_rect(idx)
        assert pixel(rect.left() + 10, rect.center().y()) == "#979dff"
        assert pixel(rect.right() - 7, rect.center().y()) == pixel(blob.TRACK_X, 300)


@pytest.mark.parametrize("expanded", [False, True])
def test_playhead_and_progress_contrast(blob, expanded):
    blob.set_expanded(expanded, instant=True)
    blob._progress = 0.5
    image = blob.grab().toImage()
    curve = blob.scrubber_curve_points()

    def sample(fraction):
        offset = (len(curve) - 1) * fraction
        start = int(offset)
        point = curve[start] + (curve[start + 1] - curve[start]) * (offset - start)
        return image.pixelColor((point * image.devicePixelRatio()).toPoint())

    def luminance(color):
        channels = [((v + .055) / 1.055) ** 2.4 for v in color.getRgbF()[:3]]
        return sum(x * y for x, y in zip(channels, (.2126, .7152, .0722)))

    assert (luminance(sample(.25)) + .05) / (luminance(sample(.75)) + .05) >= 3
    assert sample(.5).name() == blob.HEAD.name()


@pytest.mark.parametrize("elapsed,total,exact,expected", [
    (1.9, 4, True, "00:01/00:04"),
    (0, 0, False, "00:00/--:--"),
    (65.2, 6100, False, "01:05/~101:40"),
    (3.8, 3.8, True, "00:04/00:04"),
])
def test_timer_layout_in_both_modes(blob, elapsed, total, exact, expected):
    from unittest.mock import Mock
    from PySide6.QtGui import QFontMetricsF

    blob._elapsed_s, blob._total_s, blob._is_exact = elapsed, total, exact
    assert blob._timer_label() == expected
    painter = Mock()
    blob._paint_time(painter)
    painter.translate.assert_called_once_with(blob.BLOB_CX, blob.BLOB_CY)
    arc = painter.fillPath.call_args.args[0]
    for i in range(101):
        point = arc.pointAtPercent(i / 100)
        assert point.y() < 0
        assert blob.RING_R + 5 < math.hypot(*point.toTuple()) < blob.BLOB_CY - 8

    blob.set_expanded(True, instant=True)
    blob._paint_time(painter)
    rect, alignment, label = painter.drawText.call_args.args
    assert label == expected
    assert rect.left() > blob.TRACK_X and rect.right() <= blob.width()
    assert QFontMetricsF(painter.setFont.call_args.args[0]).horizontalAdvance(label) <= rect.width()


def test_seek_preview_keeps_total_and_restores_playback_timer(blob):
    blob._elapsed_s = 1.5
    blob._total_s = 4
    assert blob._timer_label(.75) == "00:03/00:04"
    assert blob._timer_label() == "00:01/00:04"


def test_hover_click_and_reset(blob):
    center = QPointF(blob.BLOB_CX, blob.BLOB_CY)
    blob._update_hover_state(center)
    blob.tick(.04, center + blob.pos())
    assert 0 < blob._face_hover < 1
    QTest.mouseClick(blob, Qt.LeftButton, pos=center.toPoint())
    assert blob._expanded and blob._face_press and blob._rebound
    assert blob.SETTINGS_R > blob.DISMISS_R
    blob.set_expanded(False, instant=True)
    assert blob._face_hover == blob._face_press == blob._rebound == 0


@pytest.fixture
def player(blob):
    blob.setAttribute(Qt.WA_DontShowOnScreen)
    blob._hint.setAttribute(Qt.WA_DontShowOnScreen)
    blob.set_expanded(True, instant=True)
    blob._state = "playing"
    blob.show()
    return blob


def test_player_labels_without_native_tooltip_events(player):
    player.set_trigger_labels("MB5", "F9")
    pause = player.button_center(0)[0]
    cursor = pause + player.pos()
    hint = player._hint
    player._update_hover_state(pause)
    player.tick(.30, cursor)
    assert not hint.isVisible()
    player._update_hover_state(pause + QPointF(1, 1))
    player.tick(.39, cursor)
    assert not hint.isVisible()
    player.tick(.01, cursor)
    assert hint.isVisible() and hint.title.text() == "Pause reading"
    assert hint.shortcut.isVisible() and hint.shortcut.text() == "F9"
    assert hint.windowFlags() & Qt.WindowTransparentForInput
    assert hint.testAttribute(Qt.WA_ShowWithoutActivating)
    assert hint.grab().toImage().pixelColor(9, 9).alpha() == 255
    player._state = "paused"
    player.tick(.02, cursor)
    assert hint.title.text() == "Resume reading"
    player._state = "finished"
    player.tick(.02, cursor)
    assert hint.title.text() == "Replay from start"
    QTest.mouseClick(player, Qt.LeftButton, pos=pause.toPoint())
    assert not hint.isVisible()
    player.tick(.4, cursor)
    assert not hint.isVisible()
    player.tick(.30, cursor)
    assert hint.isVisible()
    QApplication.sendEvent(player, QEvent(QEvent.Leave))
    player.tick(2, cursor)
    assert not hint.isVisible()


def test_busy_eye_hint_tracks_status_after_700_ms(player):
    center = QPointF(player.BLOB_CX, player.BLOB_CY)
    player.set_expanded(False, instant=True)
    player._state = "preparing"
    player._update_hover_state(center)
    player.tick(.699, center + player.pos())
    assert not player._hint.isVisible()
    player.tick(.001, center + player.pos())
    assert player._hint.isVisible() and player._hint.title.text() == "Preparing speech…"
    player._state = "buffering"
    player.tick(.016, center + player.pos())
    assert player._hint.title.text() == "Buffering…"
    player._state = "playing"
    player.tick(.016, center + player.pos())
    assert player._hint.title.text() == "Expand player"


def test_spinner_changes_length_without_moving_the_outer_ring(player):
    player._state = "preparing"
    player.set_expanded(False, instant=True)
    def ink_at(t):
        player._last_tick = t
        image = player.grab().toImage()
        scale = image.devicePixelRatio()
        count = 0
        for x in range(-18, 19):
            for y in range(-18, 19):
                color = image.pixelColor(round((player.BLOB_CX+x)*scale), round((player.BLOB_CY+y)*scale))
                count += color.green() < 115
        edge = image.pixelColor(round((player.BLOB_CX + player.RING_R)*scale), round(player.BLOB_CY*scale))
        assert edge == player.TRACK
        return count
    short = ink_at(0)
    assert ink_at(.5) > short * 1.35
    assert ink_at(1) == short


def test_player_labels_switch_and_fit_at_screen_edge(player):
    geo = player.screen().availableGeometry()
    player.clamp_to_screen((geo.left() - 200, geo.top()))
    hint = player._hint
    for index, title in enumerate(("Pause reading", "Word highlighting", "Auto-scroll on",
                                   "Volume  90%", "Reading speed  1x")):
        point = player.button_center(index)[0]
        player._update_hover_state(point)
        assert not hint.isVisible()
        player.tick(2, point + player.pos())
        assert hint.isVisible() and hint.title.text() == title
        assert geo.contains(hint.geometry())
        assert hint.x() > player.x() + player.TRACK_X
    player.set_expanded(False, instant=True)
    assert not hint.isVisible()
    face = QPointF(player.BLOB_CX, player.BLOB_CY)
    player._update_hover_state(face)
    player.tick(2, face + player.pos())
    assert hint.isVisible() and hint.title.text() == "Expand player"
    player.hide()
    assert not hint.isVisible()


def test_slider_hint_stays_clear_and_hides_on_drag(player):
    geo = player.screen().availableGeometry()
    player.clamp_to_screen((geo.right() - player.width() - 20, geo.top() + 20))
    button = player.button_center(3)[0]
    player._update_hover_state(button)
    player.tick(2, button + player.pos())
    slider = player._slider_rect(3)
    point = slider.center()
    player._update_hover_state(point)
    assert player._hint.isVisible()
    assert player._hint.geometry().right() < player.x() + slider.left()
    QTest.mousePress(player, Qt.LeftButton, pos=point.toPoint())
    player.tick(2, point + player.pos())
    assert not player._hint.isVisible()
    QTest.mouseRelease(player, Qt.LeftButton, pos=point.toPoint())


@pytest.mark.parametrize("expanded", [False, True])
def test_dismiss_tucks_away_and_ignores_clicks(player, expanded):
    player.set_expanded(expanded, instant=True)
    clicks = []
    player.play_pause_clicked.connect(lambda: clicks.append(True))
    player.dismiss()
    anim = player._exit_motion
    anim.setCurrentTime(70)
    if expanded:
        assert 0 < player._morph_t < 1
    QTest.mouseClick(player, Qt.LeftButton, pos=player.button_center(0)[0].toPoint())
    assert not clicks
    anim.setCurrentTime(anim.duration() - 180)
    assert player.isVisible() and player._morph_t == 0 and 0 < player._exit_t < 1
    assert not player.grab().isNull()
    anim.setCurrentTime(anim.duration())
    assert not player.isVisible() and not player._hint.isVisible()
    assert not player.testAttribute(Qt.WA_TransparentForMouseEvents)


def test_restart_during_dismiss_cancels_pending_hide(player):
    player.dismiss()
    player._exit_motion.setCurrentTime(410)
    player.set_expanded(False, instant=True)
    player.show()
    assert player._exit_motion.state() == QAbstractAnimation.State.Stopped
    assert player._exit_t == 0 and not player.testAttribute(Qt.WA_TransparentForMouseEvents)
    QTest.mouseClick(player, Qt.LeftButton, pos=QPointF(player.BLOB_CX, player.BLOB_CY).toPoint())
    assert player.expanded and player.isVisible()


def test_popup_follows_start_sound_clock_without_advancing_the_text(player, monkeypatch):
    import numpy as np
    from types import SimpleNamespace
    import velvi.audio_player as audio
    import velvi.ui.blob_widget as ui
    from velvi.text_segments import segment_text

    now = [100.0]
    clock = SimpleNamespace(monotonic=lambda: now[0])
    monkeypatch.setattr(audio, "time", clock)
    monkeypatch.setattr(ui, "time", clock)
    cues = audio.EarconPlayer()
    reader = audio.SegmentAudioPlayer()
    monkeypatch.setattr(reader, "_ensure_stream", lambda: None)
    try:
        reader.start_session(segment_text("Ready."), 1, start_cue=cues.start_pcm)
        player.set_expanded(False, instant=True)
        player.popup(cues.pop_times)
        dac = SimpleNamespace(outputBufferDacTime=1.08, currentTime=1.)
        out = np.zeros((1024, 1), np.float32)
        reader._audio_callback(out, len(out), dac, None)
        np.testing.assert_array_equal(out[:, 0], cues.start_pcm[:1024])
        assert reader.cue_start == pytest.approx(100.08)
        assert reader.get_timeline()["elapsed_s"] == 0
        assert reader.get_visualizer_frame()[0] == 0
        center = QPointF(player.BLOB_CX, player.BLOB_CY)
        def sample(ms, dx):
            now[0] = reader.cue_start + ms / 1000
            player.tick(.016, center + player.pos(), cue_start=reader.cue_start)
            image = player.grab().toImage()
            point = (center + QPointF(dx, 0)) * image.devicePixelRatio()
            return image.pixelColor(point.toPoint()).alpha()
        assert sample(-20, 0) == 0
        assert sample(65, 12) == 255
        assert sample(65, 32) == 0
        assert sample(170, 35) > 100
        assert sample(390, 32) > 100 and player._pop_times is None
        player.popup(cues.pop_times)
        player.set_expanded(True)
        assert player._pop_times is None
    finally:
        reader.close()


@pytest.mark.parametrize("state", ["preparing", "loading", "buffering"])
def test_loading_eye_centers_then_resumes_following(blob, state):
    center = QPointF(blob.BLOB_CX, blob.BLOB_CY) + blob.pos()
    blob.tick(.3, center + QPointF(220, 0))
    before = blob._eye_offset.x()
    blob._state = state
    blob.tick(.04, center + QPointF(-220, 220))
    assert 0 < blob._eye_offset.x() < before and blob._eye_offset.y() == 0
    blob.tick(.5, center + QPointF(0, 220))
    assert blob._eye_offset.isNull()
    blob._state = "playing"
    blob.tick(.04, center + QPointF(-220, 0))
    assert -before < blob._eye_offset.x() < 0


def test_eye_follows_cursor_and_deforms_with_speech(blob):
    center = QPointF(blob.BLOB_CX, blob.BLOB_CY) + QPointF(blob.pos())
    blob._state = "playing"
    blob.tick(0.2, center)
    quiet = blob._eye_path().boundingRect()
    blob._vis_rms = 0.22
    blob._vis_bands = [0.8, 0.2, 0.4, 0.1, 1.0]
    blob.tick(0.2, center)
    assert blob._eye_path().boundingRect().width() > quiet.width() + 3
    for direction in (1, -1):
        blob.tick(0.3, center + QPointF(220 * direction, 0))
        assert blob._eye_offset.x() * direction > 5
        path = blob._eye_path()
        assert path.contains(QPointF())
        for i in range(100):
            point = path.pointAtPercent(i / 100) + blob._eye_offset
            assert math.hypot(*point.toTuple()) < blob.BLOB_R - 1


def test_gaze_eases_out_and_foreshortens_only_along_cursor_direction(blob):
    center = QPointF(blob.BLOB_CX, blob.BLOB_CY) + blob.pos()
    distances = []
    for x in (0, 180, 360, 540):
        blob.tick(1, center + QPointF(x, 0))
        distances.append(blob._eye_offset.x())
    a, b, c, d = distances
    assert b - a > c - b > d - c > 0
    assert 13 < d < blob._EYE_REACH
    edge = blob._eye_path().boundingRect()
    assert 12 < edge.width() < 14
    assert edge.height() == pytest.approx(15)
    blob.tick(1, center + QPointF(0, -540))
    vertical = blob._eye_path().boundingRect()
    assert vertical.height() == pytest.approx(edge.width())
    assert vertical.width() == pytest.approx(edge.height())


def test_loud_tips_can_cross_the_face_but_leave_the_ring_clear(blob):
    blob._voice_energy = 1
    blob._vis_bands = [1] * 5
    farthest = 0
    for i in range(32):
        angle = i * math.tau / 32
        blob._eye_offset = QPointF(math.cos(angle), math.sin(angle)) * blob._EYE_REACH
        path = blob._eye_path()
        assert path.contains(QPointF())
        for j in range(100):
            point = path.pointAtPercent(j / 100) + blob._eye_offset
            farthest = max(farthest, math.hypot(*point.toTuple()))
    assert blob.BLOB_R < farthest < blob.RING_R - 4


def test_eye_is_circular_in_silence_and_responds_on_first_frame(blob):
    cursor = QPointF(blob.BLOB_CX, blob.BLOB_CY)
    circle = blob._eye_path()
    assert circle.boundingRect().size().toTuple() == (15, 15)
    for state in ("preparing", "buffering", "paused", "playing"):
        blob._state = state
        blob._vis_rms = 0.001
        blob.tick(0.016, cursor)
        assert blob._eye_path() == circle
    blob._vis_rms = 0.075
    blob.tick(0.016, cursor)
    assert blob._eye_path().boundingRect().width() > 18
    blob._vis_rms = 0
    for _ in range(15):
        blob.tick(0.016, cursor)
    assert blob._eye_path() == circle


def test_visualizer_uses_the_audible_block(monkeypatch):
    from types import SimpleNamespace
    import numpy as np

    import velvi.audio_player as audio
    from velvi.text_segments import segment_text

    player = audio.SegmentAudioPlayer(volume=1.0)
    clock = SimpleNamespace(monotonic=lambda: 10.0)
    monkeypatch.setattr(audio, "time", clock)
    monkeypatch.setattr(player, "_ensure_stream", lambda: None)
    try:
        player.start_session(segment_text("Hello"), 1)
        player.add_segment_audio(1, 0, np.full(4096, 0.1, dtype=np.float32))
        timing = SimpleNamespace(outputBufferDacTime=1.08, currentTime=1.0)
        out = np.zeros((1024, 1), np.float32)
        player._audio_callback(out, 1024, timing, None)
        assert player.get_visualizer_frame()[0] == 0.0
        assert not player.get_timeline()["speech_started"]
        clock.monotonic = lambda: 10.085
        assert player.get_timeline()["speech_started"]
        # Include the short fade-in applied by the player on startup.
        assert np.max(out) > 0
        assert player.get_visualizer_frame()[0] == pytest.approx(np.sqrt(np.mean(out ** 2)))
        player.seek_to_word(0, 0)
        assert player.get_visualizer_frame()[0] == 0.0
    finally:
        player.close()


def test_ring_opens_clockwise_and_pays_out_a_straight_right_edge(blob):
    center = QPointF(blob.BLOB_CX, blob.BLOB_CY)
    previous = -math.pi / 2
    last_y = 0
    for step in range(101):
        pts = blob.scrubber_curve_points(step / 100)
        x, y = (pts[0] - center).toTuple()
        angle = math.atan2(y, x)
        if angle < -math.pi / 2 - 1e-6:
            angle += math.tau
        assert angle >= previous - 1e-6
        previous = angle
        if step == 0:
            assert pts[0] == pts[-1]
        elif step == 20:
            # Both ends are in the upper-right quadrant when the seam opens.
            assert pts[-1].x() > center.x()
            assert pts[-1].y() < pts[0].y() < center.y()
        elif step == 35:
            assert abs(x) < 6 and y > 30
        elif step == 50:
            assert x < -30 and abs(y) < 6
        elif step == 60:
            assert x < 0 and y < 0
        if step >= 32:
            assert pts[-1].y() >= last_y - 1e-6
            last_y = pts[-1].y()
            # Walk up from the foot. The other end of the ring can still
            # occupy the lower-right quadrant until it passes six o'clock.
            for pt in reversed(pts):
                if pt.y() <= center.y():
                    break
                assert pt.x() == pytest.approx(blob.TRACK_X)
    assert last_y == pytest.approx(blob.TRACK_BOT_Y)


@pytest.mark.parametrize("steps", [20, 54, 100])
def test_unroll_clears_face_and_reverses_without_jumping(blob, steps):
    center = QPointF(blob.BLOB_CX, blob.BLOB_CY)
    blob.set_expanded(True)
    frames = []
    for _ in range(steps):
        blob.tick(blob._morph_duration / 100, center)
        points = blob.scrubber_curve_points()
        assert all(math.hypot(*(p - center).toTuple()) > blob.BLOB_R + 4 for p in points)
        frames.append((points, [blob.button_center(i) for i in range(5)]))
    blob.set_expanded(False)
    for points, buttons in reversed(frames):
        assert blob.scrubber_curve_points() == points
        for i, (pos, radius, alpha) in enumerate(buttons):
            actual, r, a = blob.button_center(i)
            assert actual == pos
            assert (r, a) == pytest.approx((radius, alpha))
        blob.tick(blob._morph_duration / 100, center)


def test_seek_matches_hook_and_straight_section(blob):
    blob.set_expanded(True, instant=True)
    points = blob.scrubber_curve_points()
    assert points[0].x() < blob.BLOB_CX - 8
    centers, sides = blob._scrubber_profile(1.0, 160)
    for p, side in zip(centers, sides):
        if p.y() < blob.BLOB_CY:
            inner = p - side
            gap = math.hypot(inner.x() - blob.BLOB_CX, inner.y() - blob.BLOB_CY) - blob.BLOB_R
            assert gap == pytest.approx(7.2)
    for i, p in enumerate(points):
        assert blob._scrubber_hit_frac(p) == pytest.approx(i / (len(points) - 1))
    seeks = []
    blob.seek_requested.connect(seeks.append)
    QTest.mouseClick(blob, Qt.LeftButton, pos=points[5].toPoint())
    assert seeks[-1] == pytest.approx(5 / 63, abs=0.004)
    QTest.mouseClick(blob, Qt.LeftButton, pos=QPointF(blob.BLOB_CX, blob.BLOB_CY).toPoint())
    assert not blob.expanded
    assert blob._scrubber_hit_frac(points[5]) is None


def test_slider_stays_open_under_stationary_pointer(blob):
    blob.set_expanded(True, instant=True)
    blob.force_slider_reveal("volume")
    center = blob._slider_rect(3).center()
    for _ in range(60):
        blob.tick(1 / 60, center + QPointF(blob.pos()))
    assert blob._vol_hover_t == 1.0
    values = []
    blob.volume_changed.connect(values.append)
    QTest.mouseClick(blob, Qt.LeftButton, pos=center.toPoint())
    assert values == [0.5]
