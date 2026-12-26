"""Clean up synthesized speech on the worker, before word timing and playback."""

import numpy as np
import pedalboard


def _smooth(values, radius, axis):
    padding = [(0, 0)] * values.ndim
    padding[axis] = (radius, radius)
    padded = np.pad(values, padding, mode="edge")
    windows = np.lib.stride_tricks.sliding_window_view(padded, 2 * radius + 1, axis=axis)
    return windows.mean(axis=-1)


def _reduce_hiss(x, hop, quiet):
    """Estimate steady noise from the padding, staying clear of speech onsets."""
    if np.count_nonzero(quiet) < 8:
        return x
    # Periodic Hann windows sum to one at 50% overlap. Pad both ends so
    # reconstruction leaves sample zero and the last partial frame in place.
    window = np.hanning(2 * hop + 1)[:-1].astype(np.float32)
    padded = np.pad(x, (hop, hop + (-len(x) % hop)))
    frames = np.lib.stride_tricks.sliding_window_view(padded, 2 * hop)[::hop]
    spectrum = np.fft.rfft(frames * window)
    power = np.abs(spectrum) ** 2
    noise = _smooth(power[quiet].mean(axis=0), 3, 0)
    local = _smooth(_smooth(power, 1, 0), 2, 1)
    # A soft floor and smoothing in both dimensions avoid isolated ringing bins.
    mask = np.clip(1 - 1.65 * noise / (local + 1e-14), 0.15, 1)
    restored = np.fft.irfft(spectrum * _smooth(_smooth(mask, 2, 0), 2, 1))
    joined = restored[:-1, hop:] + restored[1:, :hop]
    return joined.reshape(-1)[:len(x)].astype(np.float32)


def prepare_speech(samples, rate, *, lead_ms=70, tail_ms=150, paragraph=False):
    """Limit excess padding at the ends only. Never shorten pauses within a line."""
    x = soften_sibilance(samples, rate)
    hop = round(rate * 0.01)
    if rate < 22050 or len(x) < 20 * hop:
        return x
    blocks = x[:len(x) // hop * hop].reshape(-1, hop)
    rms = np.sqrt(np.mean(blocks * blocks, axis=1))
    peak = rms.max()
    if peak < 1e-5:
        return x

    def edge(levels):
        # Each end can have a different noise floor. Bound the threshold to
        # protect soft consonants when a clip starts immediately with speech.
        floor = np.percentile(levels[:25], 20)
        threshold = np.clip(2.4 * floor, peak * 0.016, peak * 0.075)
        return int(np.argmax(levels >= threshold)) * hop

    first, last = edge(rms), len(x) - edge(rms[::-1])
    if last - first < 8 * hop:
        return x
    # Ignore clean padding, loud breaths and frames adjacent to the voice.
    centers = np.arange(1 + (len(x) + hop - 1) // hop) * hop
    quiet = (centers < first - 6 * hop) | (centers > last + 8 * hop)
    levels = rms[np.minimum(centers // hop, len(rms) - 1)]
    quiet &= (centers > 0) & (centers < len(x) - hop)
    quiet &= (levels > peak * 0.006) & (levels < peak * 0.055)
    x = _reduce_hiss(x, hop, quiet)

    lead = round(rate * (300 if paragraph else lead_ms) / 1000)
    start = max(0, first - lead)
    end = min(len(x), last + round(rate * tail_ms / 1000))
    y = x[start:end].copy()
    attack = min(first - start, 8 * hop)
    release = min(end - last, 13 * hop)
    if attack:
        y[:attack] *= np.linspace(0, 1, attack)
    if release:
        y[-release:] *= np.linspace(1, 0, release)
    if paragraph and first < lead:
        y = np.pad(y, (lead - first, 0))
    return y


def soften_sibilance(samples: np.ndarray, rate: int) -> np.ndarray:
    """Tame sharp consonants without adjusting the voice level or word timing."""
    x = np.ascontiguousarray(samples, dtype=np.float32)
    if not x.size or rate < 22050:
        return x
    if not np.isfinite(x).all():
        raise ValueError("The speech engine returned invalid audio.")
    peak = float(np.max(np.abs(x)))
    if peak < 1e-5:
        return x

    # Compare energy above 6.6 kHz with speech energy in the same 5 ms.
    # A relative gate keeps the detector independent of clone and player volume.
    block = round(rate * 0.005)

    def power(signal):
        data = np.pad(signal, (0, -len(signal) % block)).reshape(-1, block)
        return np.mean(data * data, axis=1)

    high = pedalboard.HighpassFilter(cutoff_frequency_hz=6600)(x, rate)
    high = pedalboard.HighpassFilter(cutoff_frequency_hz=6600)(high, rate)
    ratio = power(high) / (power(x) + peak**2 * 0.0001)
    amount = np.clip((ratio - 0.035) / 0.30, 0, 1)
    if not amount.any():
        return x

    # Smooth the envelope across 25 ms, then interpolate between block centers.
    # Only the upper band changes, with no makeup gain or added latency.
    envelope = np.convolve(np.pad(amount, (2, 2), mode="edge"), [0.1, 0.2, 0.4, 0.2, 0.1], mode="valid")
    centers = (np.arange(len(envelope)) + 0.5) * block
    blend = np.interp(np.arange(len(x)), centers, envelope).astype(np.float32)
    soft = pedalboard.HighShelfFilter(cutoff_frequency_hz=5750, gain_db=-10)(x, rate)
    return x + blend * (soft - x)
