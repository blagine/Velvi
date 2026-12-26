"""Visual geometry and interaction regressions for the floating player."""

import math

import pytest
from PySide6.QtCore import QPointF, Qt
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

    assert pixel(-4, 1).name() == "#59647c"
    assert pixel(4, 1).alpha() == 0
    assert pixel(4, -11).name() == "#59647c"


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
    assert pixel(blob.TRACK_X, 100) == "#657fe1"
    for idx in (3, 4):
        rect = blob._slider_rect(idx)
        assert pixel(rect.left() + 10, rect.center().y()) == "#657fe1"
        assert pixel(rect.right() - 7, rect.center().y()) == pixel(blob.TRACK_X, 300)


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
        clock.monotonic = lambda: 10.085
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
