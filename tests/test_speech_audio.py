from types import SimpleNamespace

import numpy as np
import pytest

from velvi.speech_audio import prepare_speech, soften_sibilance
from velvi.text_segments import segment_text
from velvi.tts_engine import SynthesisSession
from velvi.word_alignment import align_passage


@pytest.mark.parametrize("rate", [24000, 48000])
def test_tames_bright_consonants_without_ducking_following_speech(rate):
    t = np.arange(rate, dtype=np.float32) / rate
    x = 0.08 * np.sin(2 * np.pi * 440 * t)
    burst = slice(rate // 4, rate // 2)
    x[burst] = 0.16 * np.sin(2 * np.pi * 8200 * t[burst])
    original = x.copy()
    y = soften_sibilance(x, rate)
    np.testing.assert_array_equal(original, x)
    assert y.shape == x.shape and y.dtype == np.float32
    assert np.std(y[burst]) < 0.6 * np.std(x[burst])
    np.testing.assert_array_equal(y[3 * rate // 4:], x[3 * rate // 4:])
    np.testing.assert_allclose(soften_sibilance(x / 8, rate), y / 8, atol=1e-6)


def test_quiet_and_short_inputs():
    for length in (0, 1, 200, 4800):
        silence = np.zeros(length, np.float32)
        np.testing.assert_array_equal(soften_sibilance(silence, 48000), silence)
    assert soften_sibilance(np.array([0.1]), 48000).shape == (1,)
    with pytest.raises(ValueError):
        soften_sibilance(np.array([np.nan]), 48000)


def test_processing_preserves_alignment_and_bypass():
    x = np.random.default_rng(18).normal(0, 0.05, 48000).astype(np.float32)
    engine = SimpleNamespace(synthesize_sentence=lambda _, seed: x, sample_rate=48000, aligner=None)
    outputs, timings = [], []
    for enabled in [False, True]:
        segments = segment_text("Six soft sounds.")
        session = SynthesisSession(engine, 1, segments, lambda sid, idx, pcm: outputs.append(pcm), smooth_speech=enabled)
        session._synthesize_one(0)
        timings.append([(w.start_s, w.end_s) for w in segments[0].words])
    assert timings[0] == timings[1]
    np.testing.assert_array_equal(outputs[0], x)
    assert np.std(outputs[1]) < np.std(outputs[0])


@pytest.mark.parametrize("rate", [24000, 48000])
def test_quiet_edges_denoise_without_cutting_internal_pauses(rate):
    # Two voiced regions separated by a deliberate 200 ms pause.
    x = np.random.default_rng(10).normal(0, 0.002, 2 * rate).astype(np.float32)
    tone = 0.1 * np.sin(2 * np.pi * 340 * np.arange(rate) / rate)
    tick = rate // 10
    x[5*tick:10*tick] += tone[:5*tick]
    x[12*tick:15*tick] += tone[:3*tick]
    y = prepare_speech(x, rate, lead_ms=100, tail_ms=200)
    assert len(y) == 13 * tick
    assert np.std(y[6*tick:8*tick]) < 0.001
    for i in [2, 9]:
        voiced = y[i*tick:(i+1)*tick]
        source = x[(i+4)*tick:(i+5)*tick]
        assert np.corrcoef(voiced, source)[0, 1] > 0.99
        assert np.std(voiced) == pytest.approx(np.std(source), rel=0.01)


def test_padding_does_not_eat_edge_speech_or_amplify_silence():
    tone = np.sin(2 * np.pi * 400 * np.arange(48000) / 48000).astype(np.float32)
    for x in [tone, np.zeros_like(tone), tone[:70]]:
        np.testing.assert_array_equal(prepare_speech(x, 48000), x)
    paragraph = prepare_speech(tone, 48000, paragraph=True)
    np.testing.assert_array_equal(paragraph, np.pad(tone, (14400, 0)))


def test_sentence_padding_is_applied_before_timing_and_keeps_paragraph_break():
    rate = 48000
    tone = np.sin(2 * np.pi * 400 * np.arange(rate) / rate).astype(np.float32)
    x = np.pad(tone, rate // 2)
    engine = SimpleNamespace(synthesize_sentence=lambda _, seed: x, sample_rate=rate, aligner=None)
    segments = segment_text("First line. Next line.\n\nNew paragraph.")
    clips = []
    job = SynthesisSession(engine, 1, segments, lambda sid, idx, pcm: clips.append(pcm), smooth_speech=True)
    for seg in segments:
        job._synthesize_one(seg.index)
        assert seg.duration_s == pytest.approx(len(clips[-1]) / rate)
        assert seg.words[-1].end_s <= seg.duration_s
    assert segments[0].words[0].start_s < segments[1].words[0].start_s
    assert segments[2].words[0].start_s > segments[1].words[0].start_s + 0.15


def test_short_intro_prioritizes_next_sentence_before_normalizing_the_rest():
    batches = []
    engine = SimpleNamespace(
        synthesize_sentence=lambda _, seed: np.zeros(24000, np.float32),
        sample_rate=48000, aligner=None, normalizer_is_gpu=True,
        normalize_texts=lambda lines: batches.append(lines) or lines,
    )
    segments = segment_text("Wait. Did you hear that? It was the wind. Keep walking.")
    job = SynthesisSession(engine, 1, segments, lambda *args: None)
    job._run()
    assert batches == [["Wait."], ["Did you hear that?"], ["It was the wind.", "Keep walking."]]


def test_joint_performance_keeps_samples_word_seeking_and_replay(monkeypatch):
    from velvi.audio_player import SegmentAudioPlayer

    rate = 48000
    x = np.zeros(rate * 2, np.float32)
    x[:40000] = 0.1
    x[rate:] = -0.2
    segments = segment_text("First line. Second line.")

    def align(segment, pcm, sample_rate):
        assert segment.normalized_text == "First line. Second line."
        for i, word in enumerate(segment.words):
            word.start_s, word.end_s = i * 0.5, (i + 1) * 0.5
        return True

    clips = align_passage(SimpleNamespace(align=align), segments, x, rate)
    np.testing.assert_array_equal(np.concatenate(clips), x)
    assert segments[0].duration_s + segments[1].words[0].start_s == pytest.approx(1.0)
    assert segments[0].words[-1].end_s <= segments[0].duration_s

    monkeypatch.setattr(SegmentAudioPlayer, "_ensure_stream", lambda self: None)
    player = SegmentAudioPlayer(sample_rate=rate)
    try:
        player.start_session(segments, 1)
        for i, clip in enumerate(clips):
            player.add_segment_audio(1, i, clip)
        player.seek_to_word(1, 1)
        assert player.get_timeline()["elapsed_s"] == pytest.approx(1.5)
        out = np.zeros((rate, 1), np.float32)
        player._audio_callback(out, rate, None, None)
        assert player.get_timeline()["state"] == "finished"
        assert player.toggle_pause() == "playing"
        assert player.get_timeline()["elapsed_s"] == 0
    finally:
        player.close()


@pytest.mark.parametrize("ok", [True, False])
def test_context_respects_paragraphs_and_falls_back_on_uncertain_alignment(ok):
    grouped, singles, delivered = [], [], []
    segments = segment_text("Wait. Is it raining?\n\nTake a coat.")
    x = np.full(48000, 0.1, dtype=np.float32)

    def render(lines, seed):
        grouped.append(lines)
        return x, len(lines)

    def single(line, seed):
        singles.append((line, seed))
        return x

    engine = SimpleNamespace(
        sample_rate=48000, synthesize_passage=render, synthesize_sentence=single,
        aligner=SimpleNamespace(align=lambda *args: ok),
        normalizer_is_gpu=True, normalize_texts=lambda texts: texts,
    )
    job = SynthesisSession(engine, 1, segments, lambda sid, i, clip: delivered.append(i), smooth_speech=True)
    job._run()
    assert grouped == [["Wait.", "Is it raining?"]]
    assert delivered == [0, 1, 2]
    assert singles[-1] == ("Take a coat.", 103)
    assert len(singles) == (1 if ok else 3)


def test_context_never_resynthesizes_an_already_delivered_seek():
    segments = segment_text("One. Two. Three. Four.")
    job = SynthesisSession(None, 1, segments, None)
    job._done.add(2)
    assert job._passage(0) == segments[:2]
