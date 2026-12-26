"""Audio earcons and gapless 48 kHz segment audio player with pitch-preserving speed and visualizer FFT."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from itertools import accumulate
import io
import logging
from pathlib import Path
import threading
import time
import wave
from typing import Callable

import numpy as np
import pedalboard
import sounddevice as sd

from .config import SAMPLE_RATE
from .text_segments import TextSegment

log = logging.getLogger("velvi.audio")

try:
    import winsound
except ImportError:
    winsound = None


def _load_cue(name: str) -> bytes:
    try:
        return (Path(__file__).parent / "sounds" / name).read_bytes()
    except OSError as exc:
        log.warning("Cannot load %s, skipping this sound: %s", name, exc)
        return b""


class EarconPlayer:
    """Zero-latency non-blocking start/stop earcons."""

    def __init__(self, enabled: bool = True):
        self.enabled = enabled
        self._start_wav = _load_cue("start.wav")
        self._stop_wav = _load_cue("stop.wav")
        self.start_pcm = np.empty(0, np.float32)
        self.pop_times = (.018, .112)
        if self._start_wav:
            with wave.open(io.BytesIO(self._start_wav), "rb") as wav:
                raw = wav.readframes(wav.getnframes())
            self.start_pcm = np.frombuffer(raw, "<i2").astype(np.float32) / 32768
            # Follow the two strongest bursts of energy, ignoring the fine
            # oscillations inside each bubble. Analyze once, off the audio thread.
            width = round(.008 * SAMPLE_RATE)
            power = np.convolve(self.start_pcm ** 2, np.ones(width), mode="same")
            first = int(power.argmax())
            gap = round(.060 * SAMPLE_RATE)
            power[max(0, first - gap):first + gap] = 0
            if power.max() > 0:
                a, b = sorted((first, int(power.argmax())))
                self.pop_times = (a / SAMPLE_RATE, b / SAMPLE_RATE)

    def _play_async(self, wav_bytes: bytes) -> None:
        if not self.enabled or winsound is None or not wav_bytes:
            return

        def _worker() -> None:
            try:
                winsound.PlaySound(wav_bytes, winsound.SND_MEMORY)
            except Exception as exc:
                log.warning("Earcon playback skipped: %s", exc)

        threading.Thread(target=_worker, name="VelviEarcon", daemon=True).start()

    def play_start(self) -> None:
        self._play_async(self._start_wav)

    def play_stop(self) -> None:
        self._play_async(self._stop_wav)


@dataclass(frozen=True)
class _OutputSpan:
    start: float  # monotonic time the first sample reaches the device
    end: float
    segment: int
    source_start: float
    source_end: float


class SegmentAudioPlayer:
    """Low-latency 48 kHz mono streaming player with cached pedalboard time-stretching and live FFT."""

    PAUSE_S = .056
    RESUME_S = .038
    STOP_S = .072

    def __init__(
        self,
        sample_rate: int = SAMPLE_RATE,
        volume: float = 0.9,
        muted: bool = False,
        speed: float = 1.0,
        on_need_segment: Callable[[int], None] | None = None,
        on_finished: Callable[[], None] | None = None,
    ):
        self.sample_rate = sample_rate
        self._lock = threading.Lock()
        self._volume = max(0.0, min(1.0, float(volume)))
        self._muted = bool(muted)
        self._speed = round(max(0.5, min(2.5, float(speed))), 2)
        self._on_need_segment = on_need_segment
        self._on_finished = on_finished

        self._segments: list[TextSegment] = []
        self._offsets: list[float] = []
        self._raw_pcm: dict[int, np.ndarray] = {}
        self._stretched_cache: dict[tuple[int, float], np.ndarray] = {}
        self._stretch_inflight: set[tuple[int, float]] = set()
        self._stretch_event = threading.Event()
        self._stretch_stop = threading.Event()
        self._stretch_queue: list[tuple[int, float]] = []

        self._state: str = "idle"  # idle | preparing | playing | paused | buffering | finished | error
        self._error_text: str = ""
        self._active_seg: int = 0
        self._sample_cursor: int = 0
        self._output: deque[_OutputSpan] = deque(maxlen=256)
        self._pending_word: int | None = None
        self._fade_gain = 0.0
        self._attack = self._ramp(0, 1, round(.005 * sample_rate))
        self._fade = self._attack
        self._stop_tail = np.empty(0, dtype=np.float32)
        self._cue = np.empty(0, dtype=np.float32)
        self.cue_start: float | None = None
        self._pause_pending: bool = False
        self._session_id: int = 0

        # Audio callbacks run ahead of the speakers. Timestamp each envelope
        # with the same output clock used by the word highlighter.
        self._vis_window = np.hanning(1024).astype(np.float32)
        self._vis_frames: deque[tuple[float, float, tuple[float, ...]]] = deque(maxlen=160)
        self._finished_emitted: bool = False

        self._stream: sd.OutputStream | None = None
        self._stretch_thread = threading.Thread(target=self._stretch_worker, name="VelviStretch", daemon=True)
        self._stretch_thread.start()

    def _ensure_stream(self) -> None:
        if self._stream is not None:
            return
        try:
            self._stream = sd.OutputStream(
                samplerate=self.sample_rate,
                channels=1,
                dtype="float32",
                blocksize=1024,
                callback=self._audio_callback,
            )
            self._stream.start()
        except Exception as exc:
            log.exception("Failed to open sounddevice OutputStream: %s", exc)
            self._close_stream()
            self._state = "error"
            self._error_text = f"Audio error: {exc}"

    def _clear_output_locked(self) -> None:
        self._output.clear()
        self._vis_frames.clear()

    @staticmethod
    def _ramp(start: float, end: float, samples: int) -> np.ndarray:
        """Smooth at both ends. The first sample follows the last gain sent."""
        t = np.arange(1, samples + 1, dtype=np.float32) / max(samples, 1)
        return start + (end - start) * (t * t * (3 - 2 * t))

    def _ready_tail_locked(self, seconds: float) -> list[np.ndarray]:
        """Only fade audio already available at the current playback speed."""
        remaining = round(seconds * self.sample_rate)
        parts = []
        for idx in range(self._active_seg, len(self._segments)):
            pcm = (self._raw_pcm.get(idx) if self._speed == 1.0
                   else self._stretched_cache.get((idx, self._speed)))
            if pcm is None:
                break
            start = self._sample_cursor if idx == self._active_seg else 0
            part = pcm[start:start + remaining]
            if part.size:
                parts.append(part)
                remaining -= part.size
            if not remaining:
                break
        return parts

    def _attack_locked(self):
        self._fade_gain = 0.0
        self._fade = self._attack

    def start_session(self, segments: list[TextSegment], session_id: int,
                      *, start_cue: np.ndarray | None = None, resume_from: dict | None = None) -> None:
        with self._lock:
            self._session_id = session_id
            self._segments = segments
            self._offsets.clear()
            self._clear_output_locked()
            self._pending_word = None
            self._raw_pcm.clear()
            self._stretched_cache.clear()
            self._stretch_inflight.clear()
            self._stretch_queue.clear()
            self._active_seg = 0
            self._sample_cursor = 0
            if resume_from is None:
                self._stop_tail = np.empty(0, dtype=np.float32)
            self._cue = start_cue if start_cue is not None else np.empty(0, dtype=np.float32)
            self.cue_start = None if self._cue.size else time.monotonic()
            self._attack_locked()
            self._pause_pending = False
            self._finished_emitted = False
            self._error_text = ""
            self._state = "preparing" if segments else "idle"
            if resume_from and segments:
                # Keep the audible word, not a sample offset from the old voice.
                self._active_seg = max(0, min(resume_from["active_seg"], len(segments) - 1))
                word = resume_from["active_word"]
                if 0 <= word < len(segments[self._active_seg].words):
                    self._pending_word = word
                if resume_from["state"] == "finished":
                    self._state = "finished"
                    self._active_seg = len(segments)
                    self._pending_word = None
                elif resume_from["state"] == "paused" or resume_from.get("pause_pending"):
                    self._state = "paused"
                else:
                    self._state = "buffering"
        self._ensure_stream()

    def stop(self) -> None:
        with self._lock:
            # Release the session and overlays immediately. The callback drains
            # just this short copy, without holding on to the old document.
            if self._state == "playing" and self._fade_gain and not self._muted:
                parts = self._ready_tail_locked(self.STOP_S)
                if parts:
                    tail = np.concatenate(parts)
                    if self._pause_pending:
                        tail = tail[:len(self._fade)] * self._fade[:len(tail)]
                    else:
                        tail *= self._ramp(self._fade_gain, 0, len(tail))
                    self._stop_tail = tail
            self._session_id += 1
            self._cue = np.empty(0, dtype=np.float32)
            self._segments = []
            self._offsets.clear()
            self._clear_output_locked()
            self._pending_word = None
            self._raw_pcm.clear()
            self._stretched_cache.clear()
            self._stretch_inflight.clear()
            self._stretch_queue.clear()
            self._active_seg = 0
            self._sample_cursor = 0
            self._state = "idle"
            self._attack_locked()
            self._error_text = ""
            self._pause_pending = False

    def set_error(self, message: str) -> None:
        with self._lock:
            self._state = "error"
            self._error_text = message

    def add_segment_audio(self, session_id: int, seg_idx: int, pcm_48k: np.ndarray) -> None:
        """Register a newly synthesized 48 kHz mono float32 segment buffer."""
        pcm = np.ascontiguousarray(pcm_48k, dtype=np.float32)
        speed_to_prepare = 1.0
        with self._lock:
            if session_id != self._session_id:
                return
            self._raw_pcm[seg_idx] = pcm
            self._offsets.clear()  # Arrival replaces an estimated duration.
            speed_to_prepare = self._speed
            if abs(speed_to_prepare - 1.0) <= 1e-3:
                if self._state in ("preparing", "buffering") and seg_idx == self._active_seg:
                    self._state = "playing"
                    self._attack_locked()
            elif self._active_seg <= seg_idx <= self._active_seg + 2:
                self._enqueue_stretch_locked(seg_idx, speed_to_prepare)

    def _enqueue_stretch_locked(self, seg_idx: int, speed: float) -> None:
        key = (seg_idx, speed)
        if key in self._stretched_cache or key in self._stretch_inflight:
            return
        if seg_idx not in self._raw_pcm:
            return
        self._stretch_inflight.add(key)
        # Prioritize active segment at front of queue
        if seg_idx == self._active_seg:
            self._stretch_queue.insert(0, key)
        else:
            self._stretch_queue.append(key)
        self._stretch_event.set()

    def _stretch_worker(self) -> None:
        while not self._stretch_stop.is_set():
            self._stretch_event.wait()
            self._stretch_event.clear()
            while not self._stretch_stop.is_set():
                with self._lock:
                    if not self._stretch_queue:
                        break
                    seg_idx, speed = self._stretch_queue.pop(0)
                    session_id = self._session_id
                    raw = self._raw_pcm.get(seg_idx)
                    if raw is None:
                        self._stretch_inflight.discard((seg_idx, speed))
                        continue
                try:
                    if abs(speed - 1.0) <= 1e-3:
                        stretched = raw
                    else:
                        out = pedalboard.time_stretch(
                            raw[None, :],
                            self.sample_rate,
                            stretch_factor=float(speed),
                            high_quality=True,
                            preserve_formants=True,
                        )
                        stretched = np.ascontiguousarray(out[0], dtype=np.float32)
                except Exception as exc:
                    log.exception("time_stretch failed (seg=%d, speed=%.2f): %s", seg_idx, speed, exc)
                    stretched = raw
                with self._lock:
                    if session_id != self._session_id:
                        continue
                    self._stretch_inflight.discard((seg_idx, speed))
                    if speed != self._speed:
                        continue
                    self._stretched_cache[(seg_idx, speed)] = stretched
                    # Originals remain seekable. Keep only a few stretched
                    # copies and never evict the current or next sentence.
                    if len(self._stretched_cache) > 8:
                        oldest = next(k for k in self._stretched_cache
                                      if k[0] not in (self._active_seg, self._active_seg + 1))
                        del self._stretched_cache[oldest]
                    if (
                        self._state in ("preparing", "buffering")
                        and seg_idx == self._active_seg
                        and abs(speed - self._speed) <= 1e-3
                    ):
                        self._state = "playing"
                        self._attack_locked()

    def _get_pcm_locked(self, seg_idx: int) -> np.ndarray | None:
        raw = self._raw_pcm.get(seg_idx)
        if raw is None:
            return None
        if abs(self._speed - 1.0) <= 1e-3:
            return raw
        key = (seg_idx, self._speed)
        cached = self._stretched_cache.get(key)
        if cached is not None:
            return cached
        self._enqueue_stretch_locked(seg_idx, self._speed)
        return None

    def _audio_callback(self, outdata: np.ndarray, frames: int, _time_info, _status) -> None:
        out = outdata[:, 0]
        out.fill(0.0)
        notify_need: int | None = None
        notify_done = False
        delay = 0.0
        if _time_info is not None:
            delay = _time_info.outputBufferDacTime - _time_info.currentTime
            if not 0 <= delay < 3 or not _time_info.outputBufferDacTime:
                delay = getattr(self._stream, "latency", 0.0)
        dac_start = time.monotonic() + delay

        with self._lock:
            state = self._state
            if self._stop_tail.size:
                n = min(frames, self._stop_tail.size)
                if not self._muted:
                    out[:n] = self._stop_tail[:n] * self._volume
                self._stop_tail = self._stop_tail[n:]
                return
            cue = self._cue
            if cue.size:
                # The animation uses the time the first sample reaches the DAC.
                # Keep the cue out of the speech visualizer and word timeline.
                if self.cue_start is None:
                    self.cue_start = dac_start
                cue = cue[:frames]
                self._cue = self._cue[len(cue):]
            if state != "playing" and not self._pause_pending:
                out[:len(cue)] = cue
                return

            gain = 0.0 if self._muted else self._volume
            written = 0
            # Only consume the samples actually played during a pause fade.
            limit = min(frames, len(self._fade)) if self._pause_pending else frames
            while written < limit:
                if self._active_seg >= len(self._segments):
                    if self._pause_pending:
                        break
                    # Don't dismiss the reader while the last words are queued.
                    if self._output and time.monotonic() < self._output[-1].end:
                        break
                    self._state = "finished"
                    self._pause_pending = False
                    if not self._finished_emitted:
                        self._finished_emitted = True
                        notify_done = True
                    break

                pcm = self._get_pcm_locked(self._active_seg)
                if pcm is None:
                    if self._pause_pending:
                        break
                    if self._active_seg not in self._raw_pcm:
                        notify_need = self._active_seg
                    self._state = "buffering"
                    self._pause_pending = False
                    break

                # Pre-stretch next segment in the background for gapless handoff
                if self._active_seg + 1 < len(self._segments) and abs(self._speed - 1.0) > 1e-3:
                    self._enqueue_stretch_locked(self._active_seg + 1, self._speed)

                if self._pending_word is not None:
                    seg = self._segments[self._active_seg]
                    start = seg.words[self._pending_word].start_s
                    self._sample_cursor = round(len(pcm) * start / max(seg.duration_s, 1e-6))
                    self._pending_word = None
                avail = int(pcm.shape[0]) - self._sample_cursor
                if avail <= 0:
                    self._active_seg += 1
                    self._sample_cursor = 0
                    continue

                take = min(limit - written, avail)
                if _time_info is not None:
                    # Save both sides of a sentence boundary, even within a single
                    # block. Already queued audio retains its original stretch.
                    seconds = self._segments[self._active_seg].duration_s / len(pcm)
                    self._output.append(_OutputSpan(
                        dac_start + written / self.sample_rate,
                        dac_start + (written + take) / self.sample_rate,
                        self._active_seg,
                        self._sample_cursor * seconds,
                        (self._sample_cursor + take) * seconds,
                    ))
                chunk = pcm[self._sample_cursor : self._sample_cursor + take]
                out[written : written + take] = chunk
                self._sample_cursor += take
                written += take
                # A pause fade may end exactly on the final sample. Mark the
                # boundary even when there is no room for another loop pass.
                if self._sample_cursor == len(pcm) and self._active_seg == len(self._segments) - 1:
                    self._active_seg += 1
                    self._sample_cursor = 0

            # Keep one envelope across callback and sentence boundaries.
            n = min(written, len(self._fade))
            if n:
                out[:n] *= self._fade[:n]
                self._fade_gain = float(self._fade[n - 1])
                self._fade = self._fade[n:]
            if self._pause_pending and (not self._fade.size or written < limit):
                self._fade_gain = 0.0
                self._pause_pending = False
                self._state = "paused"

            # Compute visualizer telemetry BEFORE applying user volume so creature stays expressive
            rms = float(np.sqrt(np.mean(out * out))) if out.size else 0.0
            bands = [0.0] * 5
            if rms > 0.003 and out.shape == self._vis_window.shape:
                spec = np.abs(np.fft.rfft(out * self._vis_window))
                # 5 perceptual frequency bands spanning speech range (~80 Hz – 8 kHz)
                b_edges = (2, 7, 16, 36, 80, 175)
                for i in range(5):
                    seg = spec[b_edges[i] : b_edges[i + 1]]
                    val = float(np.mean(seg)) / 26.0 if seg.size else 0.0
                    bands[i] = min(1.0, val)
            self._vis_frames.append((dac_start, rms, tuple(bands)))

            out *= gain
            if cue.size:
                out[:len(cue)] += cue
                np.clip(out, -1, 1, out=out)

        if notify_need is not None and self._on_need_segment is not None:
            self._on_need_segment(notify_need)
        if notify_done and self._on_finished is not None:
            self._on_finished()

    def _pause_locked(self) -> None:
        if self._pause_pending:
            return
        if self._state == "playing" and self._fade_gain:
            count = sum(len(chunk) for chunk in self._ready_tail_locked(self.PAUSE_S))
            if count:
                self._fade = self._ramp(self._fade_gain, 0, count)
                self._pause_pending = True
                return
        if self._state in ("playing", "buffering"):
            self._state = "paused"
            self._fade_gain = 0.0

    def pause(self) -> None:
        with self._lock:
            self._pause_locked()

    def _resume_locked(self) -> None:
        if self._pause_pending:
            self._pause_pending = False
        elif self._state in ("paused", "finished"):
            if self._state == "finished" or self._active_seg >= len(self._segments):
                self._clear_output_locked()
                self._active_seg = 0
                self._sample_cursor = 0
                self._finished_emitted = False
            self._fade_gain = 0.0
        else:
            return
        self._fade = self._ramp(self._fade_gain, 1, round(self.RESUME_S * self.sample_rate))
        self._state = "playing"

    def resume(self) -> None:
        with self._lock:
            self._resume_locked()

    def toggle_pause(self) -> str:
        with self._lock:
            if self._state in ("playing", "buffering") and not self._pause_pending:
                self._pause_locked()
                return "paused"
            self._resume_locked()
            return self._state

    def set_volume(self, volume: float) -> None:
        with self._lock:
            self._volume = max(0.0, min(1.0, float(volume)))

    def set_muted(self, muted: bool) -> None:
        with self._lock:
            self._muted = bool(muted)

    def set_speed(self, speed: float) -> None:
        new_speed = round(max(0.5, min(2.5, float(speed))), 2)
        with self._lock:
            if abs(new_speed - self._speed) <= 1e-3:
                return
            # A speed change can invalidate buffered audio. Keep a pending
            # pause intact instead of letting the stretch worker resume it.
            if self._pause_pending and (self._active_seg, new_speed) not in self._stretched_cache and new_speed != 1:
                self._pause_pending = False
                self._state = "paused"
                self._fade_gain = 0.0
            # Preserve exact fractional position inside the active segment
            old_pcm = (
                self._raw_pcm.get(self._active_seg)
                if abs(self._speed - 1.0) <= 1e-3
                else self._stretched_cache.get((self._active_seg, self._speed))
            )
            ratio = 0.0
            if old_pcm is not None and old_pcm.shape[0] > 0:
                ratio = max(0.0, min(1.0, self._sample_cursor / float(old_pcm.shape[0])))
            elif self._active_seg in self._raw_pcm:
                raw_len = self._raw_pcm[self._active_seg].shape[0]
                est_len = max(1.0, raw_len / self._speed)
                ratio = max(0.0, min(1.0, self._sample_cursor / est_len))

            self._speed = new_speed
            for key in self._stretch_queue:
                self._stretch_inflight.discard(key)
            self._stretch_queue.clear()
            self._stretched_cache.clear()
            if self._active_seg in self._raw_pcm:
                raw_len = self._raw_pcm[self._active_seg].shape[0]
                new_len = int(round(raw_len / new_speed)) if abs(new_speed - 1.0) > 1e-3 else raw_len
                self._sample_cursor = int(round(ratio * max(0, new_len - 1)))
                if abs(new_speed - 1.0) > 1e-3:
                    self._enqueue_stretch_locked(self._active_seg, new_speed)
                    if self._active_seg + 1 < len(self._segments):
                        self._enqueue_stretch_locked(self._active_seg + 1, new_speed)
                    if self._state == "playing" and (self._active_seg, new_speed) not in self._stretched_cache:
                        self._state = "buffering"
                if self._state == "buffering" and self._get_pcm_locked(self._active_seg) is not None:
                    self._state = "playing"

    def _timeline_offsets_locked(self) -> list[float]:
        # Many display ticks share one set of timings, even across a seek.
        if not self._offsets:
            self._offsets = list(accumulate((s.duration_s for s in self._segments), initial=0.0))
            self._exact = all(s.actual_duration_s is not None for s in self._segments)
            self._buffered = sum(self._segments[i].duration_s for i in self._raw_pcm)
        return self._offsets

    def seek_to_time(self, target_s: float) -> None:
        """Seek to a timestamp (in displayed/speed-adjusted seconds)."""
        need_seg: int | None = None
        with self._lock:
            if not self._segments:
                return
            speed = self._speed
            clamped = max(0.0, target_s)
            acc = 0.0
            chosen_idx = len(self._segments) - 1
            local_base_s = 0.0
            for seg in self._segments:
                seg_disp_dur = seg.duration_s / speed
                if clamped <= acc + seg_disp_dur or seg.index == len(self._segments) - 1:
                    chosen_idx = seg.index
                    frac = (clamped - acc) / max(seg_disp_dur, 1e-6)
                    local_base_s = max(0.0, min(1.0, frac)) * seg.duration_s
                    break
                acc += seg_disp_dur
            need_seg = self._jump_locked(chosen_idx, local_base_s)
        if need_seg is not None and self._on_need_segment is not None:
            self._on_need_segment(need_seg)

    def seek_to_fraction(self, frac: float) -> None:
        with self._lock:
            if not self._segments:
                return
            total_s = self._timeline_offsets_locked()[-1] / self._speed
        self.seek_to_time(max(0.0, min(1.0, frac)) * total_s)

    def seek_to_word(self, seg_idx: int, word_idx: int) -> None:
        need_seg: int | None = None
        with self._lock:
            if not (0 <= seg_idx < len(self._segments)):
                return
            seg = self._segments[seg_idx]
            if 0 <= word_idx < len(seg.words):
                local_base_s = seg.words[word_idx].start_s
            else:
                local_base_s = 0.0
            need_seg = self._jump_locked(seg_idx, local_base_s)
            if 0 <= word_idx < len(seg.words):
                # Resolve against actual word timings and stretched length once ready.
                self._pending_word = word_idx
        if need_seg is not None and self._on_need_segment is not None:
            self._on_need_segment(need_seg)

    def _jump_locked(self, seg_idx: int, local_base_s: float) -> int | None:
        self._clear_output_locked()
        self._pending_word = None
        self._active_seg = seg_idx
        self._finished_emitted = False
        if self._pause_pending:
            self._state = "paused"
        self._pause_pending = False
        self._attack_locked()
        target_ratio = local_base_s / max(self._segments[seg_idx].duration_s, 1e-6)
        pcm = self._get_pcm_locked(seg_idx)
        if pcm is not None:
            self._sample_cursor = int(max(0, min(pcm.shape[0] - 1, round(target_ratio * pcm.shape[0]))))
            if self._state != "paused":
                self._state = "playing"
            return None
        est_len = int(round((self._segments[seg_idx].duration_s / self._speed) * self.sample_rate))
        self._sample_cursor = int(max(0, round(target_ratio * est_len)))
        if self._state != "paused":
            self._state = "buffering"
        if seg_idx not in self._raw_pcm:
            return seg_idx
        return None

    def get_visualizer_frame(self) -> tuple[float, tuple[float, ...]]:
        with self._lock:
            now = time.monotonic()
            while len(self._vis_frames) > 1 and self._vis_frames[1][0] <= now:
                self._vis_frames.popleft()
            if self._vis_frames:
                start, rms, bands = self._vis_frames[0]
                if start <= now < start + len(self._vis_window) / self.sample_rate + 0.01:
                    return rms, bands
            return 0.0, (0.0,) * 5

    def get_timeline(self) -> dict:
        """Return a consistent snapshot of playback timeline, buffering, and active word."""
        with self._lock:
            segs = self._segments
            speed = self._speed
            state = self._state
            err = self._error_text
            if not segs:
                return {
                    "state": state,
                    "error": err,
                    "elapsed_s": 0.0,
                    "total_s": 0.0,
                    "is_exact": True,
                    "progress": 0.0,
                    "buffered_frac": 0.0,
                    "active_seg": -1,
                    "speech_started": False,
                    "at_end": False,
                    "active_word": -1,
                    "speed": speed,
                    "volume": self._volume,
                    "muted": self._muted,
                }

            offsets = self._timeline_offsets_locked()
            total_base_s = offsets[-1]
            is_exact = self._exact
            total_s = total_base_s / speed

            buffered_frac = self._buffered / max(total_base_s, 1e-6)

            now = time.monotonic()
            while len(self._output) > 1 and self._output[1].start <= now:
                self._output.popleft()
            audible = self._output[0] if self._output else None
            active_seg = audible.segment if audible else min(self._active_seg, len(segs) - 1)
            elapsed_base_s = offsets[active_seg]
            seg = segs[active_seg]
            local_base_s = 0.0

            if state == "finished":
                elapsed_base_s = total_base_s
                local_base_s = seg.duration_s
            elif audible is not None:
                fraction = max(0.0, min(1.0, (now - audible.start) / max(1e-9, audible.end - audible.start)))
                local_base_s = audible.source_start + fraction * (audible.source_end - audible.source_start)
                elapsed_base_s += local_base_s
            elif self._pending_word is not None:
                local_base_s = seg.words[self._pending_word].start_s
                elapsed_base_s += local_base_s
            else:
                pcm = (
                    self._raw_pcm.get(active_seg)
                    if abs(speed - 1.0) <= 1e-3
                    else self._stretched_cache.get((active_seg, speed))
                )
                if pcm is not None and pcm.shape[0] > 0:
                    frac = max(0.0, min(1.0, self._sample_cursor / float(pcm.shape[0])))
                    local_base_s = frac * seg.duration_s
                else:
                    local_base_s = (self._sample_cursor / float(self.sample_rate)) * speed
                elapsed_base_s += local_base_s

            elapsed_s = min(total_s, elapsed_base_s / speed)
            progress = elapsed_s / max(total_s, 1e-6)

            active_word = -1
            for idx, w in enumerate(seg.words):
                if local_base_s + 1e-5 < w.start_s:
                    break
                if w.end_s > w.start_s:
                    active_word = idx

            return {
                "state": state,
                "error": err,
                "elapsed_s": elapsed_s,
                "total_s": total_s,
                "is_exact": is_exact,
                "progress": max(0.0, min(1.0, progress)),
                "buffered_frac": max(0.0, min(1.0, buffered_frac)),
                "active_seg": active_seg,
                "speech_started": audible is not None and audible.start <= now,
                "at_end": self._active_seg >= len(segs),
                "pause_pending": self._pause_pending,
                "active_word": active_word,
                "speed": speed,
                "volume": self._volume,
                "muted": self._muted,
            }

    def release_idle_stream(self) -> None:
        # Called on the GUI thread, like start_session. Do not hold the
        # callback lock while PortAudio waits for the last block.
        with self._lock:
            if self._state != "idle":
                return
        self._close_stream()

    def _close_stream(self) -> None:
        if self._stream is not None:
            try:
                self._stream.close()
            except Exception:
                log.warning("Could not close the audio stream", exc_info=True)
            self._stream = None

    def close(self) -> None:
        self.stop()
        self._stretch_stop.set()
        self._stretch_event.set()
        self._close_stream()
        if self._stretch_thread.is_alive():
            self._stretch_thread.join(timeout=1.0)
