"""Sample-level checks for speech fades without opening an output device."""

import numpy as np
import pytest

from velvi.audio_player import SegmentAudioPlayer
from velvi.text_segments import segment_text


@pytest.fixture
def player(monkeypatch):
    monkeypatch.setattr(SegmentAudioPlayer, "_ensure_stream", lambda self: None)
    reader = SegmentAudioPlayer(volume=1.0)
    try:
        yield reader
    finally:
        reader.close()


def render(player, *sizes):
    blocks = []
    for size in sizes:
        out = np.full((size, 1), np.nan, np.float32)
        player._audio_callback(out, size, None, None)
        blocks.append(out[:, 0])
    return np.concatenate(blocks)


def start(player, samples, split=None):
    segments = segment_text("First sentence. Second sentence." if split else "One sentence.")
    player.start_session(segments, 1)
    player.add_segment_audio(1, 0, samples[:split])
    if split:
        player.add_segment_audio(1, 1, samples[split:])
    render(player, 1024)


def test_pause_and_resume_across_sentence_consumes_only_faded_samples(player):
    # A nonconstant, positive signal allows recovery of the applied gain and
    # makes even a single skipped or repeated sample visible after resuming.
    samples = np.random.default_rng(32).uniform(.2, .9, 12000).astype(np.float32)
    start(player, samples, split=2200)
    pause_n = round(.056 * player.sample_rate)
    resume_n = round(.038 * player.sample_rate)
    player.pause()
    output = render(player, 1024, 1024, 1024)
    cursor = 1024 + pause_n
    gain = output[:pause_n] / samples[1024:cursor]
    assert gain[0] > .999 and gain[-1] == 0
    assert np.all(np.diff(gain) <= 1e-6)
    assert not output[pause_n:].any()
    assert player.get_timeline()["state"] == "paused"
    assert not render(player, 1024).any()

    player.resume()
    output = render(player, 512, 1024, 1024)
    gain = output[:resume_n] / samples[cursor:cursor + resume_n]
    assert gain[0] < .001 and gain[-1] == pytest.approx(1)
    assert np.all(np.diff(gain) >= -1e-6)
    np.testing.assert_array_equal(output[resume_n:], samples[cursor + resume_n:cursor + len(output)])


def test_toggle_during_pause_rises_from_current_gain(player):
    start(player, np.ones(10000, np.float32))
    assert player.toggle_pause() == "paused"
    down = render(player, 1024)
    assert 0 < down[-1] < .9
    assert player.toggle_pause() == "playing"
    up = render(player, 1024, 1024)
    assert up[0] == pytest.approx(down[-1], abs=1e-5)
    assert np.all(np.diff(up) >= 0)
    assert up[-1] == 1


def test_seek_during_fade_keeps_pause(player):
    start(player, np.ones(24000, np.float32))
    player.pause()
    render(player, 512)
    player.seek_to_fraction(.5)
    assert player.get_timeline()["state"] == "paused"
    assert not render(player, 1024).any()
    player.resume()
    assert render(player, 2048)[-1] == 1


def test_pause_at_unavailable_boundary_does_not_auto_resume(player):
    player.start_session(segment_text("First sentence. Second sentence."), 1)
    player.add_segment_audio(1, 0, np.ones(1200, np.float32))
    render(player, 1024)
    player.pause()
    tail = render(player, 1024)
    assert tail[0] > .99 and tail[175] == 0 and not tail[176:].any()
    player.add_segment_audio(1, 1, np.ones(12000, np.float32))
    assert not render(player, 1024).any()
    assert player.get_timeline()["state"] == "paused"


def test_stop_during_pause_completes_existing_fade(player):
    start(player, np.ones(10000, np.float32))
    player.pause()
    first = render(player, 1024)
    player.stop()
    assert player.get_timeline()["state"] == "idle"
    output = np.concatenate((first, render(player, 512, 1024, 1024)))
    end = round(.056 * player.sample_rate)
    assert np.all(np.diff(output) <= 0)
    assert output[end - 2] > 0 and not output[end - 1:].any()


@pytest.mark.parametrize("restart", [False, True])
def test_stop_tail_crosses_ready_sentence_and_never_leaks_into_restart(player, restart):
    start(player, np.ones(10000, np.float32), split=1300)
    player.stop()
    first = render(player, 1024)
    assert first[0] > .999 and first[-1] > .5
    if restart:
        player.start_session(segment_text("New session."), 2)
        assert not render(player, 256).any()
        player.add_segment_audio(2, 0, np.full(4096, -.5, np.float32))
        assert render(player, 1024)[-1] == -.5
    else:
        output = np.concatenate((first, render(player, 1024, 1024, 1024)))
        end = round(.072 * player.sample_rate)
        assert np.all(np.diff(output) <= 0)
        assert output[end - 2] > 0 and not output[end - 1:].any()
