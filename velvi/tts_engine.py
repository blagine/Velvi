"""VelvetVoice hybrid engine (GPU normalizer + CPU 3-thread VelvetTTS + LavaSR 48 kHz) with priority streaming."""

from __future__ import annotations

import gc
import importlib.util
import logging
import os
from pathlib import Path
import sys
import threading
import time
from typing import Callable
import uuid

import numpy as np

from .config import (
    CAPACITY,
    CODEC,
    CPU_THREADS,
    DEFAULT_VOICE,
    FALLBACK_PRESETS,
    FLOW_GAIN,
    NORMALIZER_CTX,
    SAMPLE_RATE,
    VOICE_GEN_REFS_REL_PATH,
    VOICE_GEN_TRANSFORMS_REL_PATH,
    resolve_model_paths,
    resolve_voices_dir,
)
from .text_segments import TextSegment, align_words_to_audio
from .model_download import BASE, READER_MODELS, VOICE_MODELS, download, prepare_voice_weights
from .word_alignment import WordAligner, align_passage
from .speech_audio import prepare_speech
from .voices import slugify_voice_name

log = logging.getLogger("velvi.engine")

_TORCH_DLL_HANDLE = None


def _bootstrap_llama_cuda_runtime() -> None:
    """Friend-safe Windows shim: expose torch CUDA DLLs and dynamic ggml backends before velvet_tts import."""
    global _TORCH_DLL_HANDLE
    if sys.platform == "win32" and _TORCH_DLL_HANDLE is None:
        spec = importlib.util.find_spec("torch")
        if spec is not None and spec.origin is not None:
            lib_dir = os.path.join(os.path.dirname(spec.origin), "lib")
            if os.path.isdir(lib_dir):
                if lib_dir not in os.environ.get("PATH", "").split(os.pathsep):
                    os.environ["PATH"] = lib_dir + os.pathsep + os.environ.get("PATH", "")
                try:
                    _TORCH_DLL_HANDLE = os.add_dll_directory(lib_dir)
                except OSError:
                    pass

    import llama_cpp as lc

    if hasattr(lc, "ggml_backend_reg_count") and lc.ggml_backend_reg_count() == 0:
        if hasattr(lc, "ggml_backend_load_all_from_path"):
            llama_lib = os.path.join(os.path.dirname(lc.__file__), "lib")
            if os.path.isdir(llama_lib):
                lc.ggml_backend_load_all_from_path(llama_lib.encode())

    if not hasattr(lc, "llama_log_callback") and hasattr(lc, "ggml_log_callback"):
        lc.llama_log_callback = lc.ggml_log_callback


def is_custom_wav_path(voice: str) -> bool:
    p = Path(voice).expanduser()
    return p.is_file() or ("/" in voice or "\\" in voice or p.suffix.lower() in (".wav", ".wave"))


class SynthesisSession:
    """Priority-aware background sentence synthesis & GPU normalization queue."""

    def __init__(
        self,
        engine: "VelvetEngine",
        session_id: int,
        segments: list[TextSegment],
        on_segment_ready: Callable[[int, int, np.ndarray], None],
        on_status: Callable[[str], None] | None = None,
        on_error: Callable[[int, str], None] | None = None,
        smooth_speech: bool = False,
    ):
        self.engine = engine
        self.session_id = session_id
        self.segments = segments
        self._on_segment_ready = on_segment_ready
        self._smooth_speech = smooth_speech
        self._on_status = on_status
        self._on_error = on_error

        self.cancel_event = threading.Event()
        self._lock = threading.Lock()
        self._priority_index: int | None = None
        self._done: set[int] = set()
        self._normalized: set[int] = set()
        self._thread = threading.Thread(
            target=self._run,
            name=f"VelviSynth-{session_id}",
            daemon=True,
        )

    def start(self) -> None:
        self._thread.start()

    def cancel(self) -> None:
        self.cancel_event.set()

    def prioritize(self, seg_idx: int) -> None:
        with self._lock:
            if 0 <= seg_idx < len(self.segments) and seg_idx not in self._done:
                self._priority_index = seg_idx

    def _next_segment(self, cursor_hint: int) -> int | None:
        with self._lock:
            if len(self._done) >= len(self.segments):
                return None
            if self._priority_index is not None and self._priority_index not in self._done:
                idx = self._priority_index
                self._priority_index = None
                return idx
            for i in range(cursor_hint, len(self.segments)):
                if i not in self._done:
                    return i
            for i in range(0, cursor_hint):
                if i not in self._done:
                    return i
            return None

    def _ensure_normalized_batch(self, indices: list[int]) -> None:
        to_norm = [i for i in indices if i not in self._normalized]
        if not to_norm or self.cancel_event.is_set():
            return
        texts = [self.segments[i].speak_text for i in to_norm]
        normed = self.engine.normalize_texts(texts)
        for i, n_text in zip(to_norm, normed):
            self.segments[i].normalized_text = n_text or self.segments[i].speak_text
            self._normalized.add(i)

    def _run(self) -> None:
        if not self.segments:
            return
        try:
            cursor = self._next_segment(0)
            if cursor is not None and not self.cancel_event.is_set():
                self._ensure_normalized_batch([cursor])
                if not self.cancel_event.is_set():
                    self._synthesize_next(cursor)
                    cursor = cursor + 1

            # Normalize just ahead of playback. A long selection must not
            # delay sentence two or cause a seek to speak unnormalized text.
            batch_size = 8 if self.engine.normalizer_is_gpu else 1
            while not self.cancel_event.is_set():
                nxt = self._next_segment(cursor or 0)
                if nxt is None:
                    break
                if nxt not in self._normalized:
                    # A short opening like "Wait." can run out before a full
                    # batch finishes. Prepare its successor on its own first.
                    short_intro = nxt == 1 and self.segments[0].duration_s < 1.2
                    stop = min(nxt + (1 if short_intro else batch_size), len(self.segments))
                    self._ensure_normalized_batch(list(range(nxt, stop)))
                if self.cancel_event.is_set():
                    return
                self._synthesize_next(nxt)
                cursor = nxt + 1
        except Exception as exc:
            if not self.cancel_event.is_set():
                log.exception("Synthesis session %d failed: %s", self.session_id, exc)
                if self._on_error:
                    self._on_error(self.session_id, str(exc))

    def _passage(self, idx: int) -> list[TextSegment]:
        # Avoid waiting for a long passage at startup or right after a
        # very short opener. Never read across a paragraph or a prior seek.
        opening = idx == 0 or (idx == 1 and self.segments[0].duration_s < 1.2)
        limit = 11 if opening else 32
        group = []
        words = 0
        for s in self.segments[idx:idx + 3]:
            words += len(s.words)
            if s.index in self._done or (group and s.paragraph_break_before) or words > limit:
                break
            if not s.display_text.rstrip("’”\"')]").endswith((".", "!", "?")):
                break
            group.append(s)
        return group

    def _synthesize_next(self, idx: int) -> None:
        group = self._passage(idx) if self._smooth_speech and self.engine.aligner is not None else []
        if len(group) < 2:
            self._synthesize_one(idx)
            return
        self._ensure_normalized_batch([s.index for s in group])
        if self.cancel_event.is_set():
            return
        clips = None
        try:
            lines = [s.normalized_text or s.speak_text for s in group]
            result = self.engine.synthesize_passage(lines, seed=101 + idx)
            if self.cancel_event.is_set():
                return
            if result is not None:
                pcm, count = result
                group = group[:count]
                rate = self.engine.sample_rate
                pcm = prepare_speech(
                    pcm, rate, lead_ms=110 if idx else 70,
                    tail_ms=205 if idx + count < len(self.segments) else 150,
                    paragraph=group[0].paragraph_break_before,
                )
                clips = align_passage(self.engine.aligner, group, pcm, rate)
        except Exception as exc:
            log.warning("Falling back to sentence speech at %d: %s", idx, exc)
        if clips is not None:
            for s, clip in zip(group, clips):
                self._deliver(s.index, clip)
        elif not self.cancel_event.is_set():
            self._synthesize_one(idx)

    def _synthesize_one(self, idx: int) -> None:
        seg = self.segments[idx]
        text = (seg.normalized_text or seg.speak_text).strip() or seg.speak_text.strip()
        t0 = time.perf_counter()
        # Distinct but repeatable takes stop the voice resetting to exactly
        # the same delivery on each sentence. Replays reuse the cached audio.
        pcm = self.engine.synthesize_sentence(text, seed=101 + idx if self._smooth_speech else 101)
        if self.cancel_event.is_set():
            return
        if self._smooth_speech:
            # Independent generations each include a lead-in and a tail.
            # Retain more space at paragraph boundaries than between clauses.
            tail = 205 if idx + 1 < len(self.segments) else 150
            if seg.display_text.endswith((",", ";", ":", "—", "–")):
                tail = 120
            pcm = prepare_speech(
                pcm, self.engine.sample_rate, lead_ms=110 if idx else 70,
                tail_ms=tail, paragraph=seg.paragraph_break_before,
            )
        align_words_to_audio(seg, pcm, sample_rate=self.engine.sample_rate)
        aligner = self.engine.aligner
        if aligner is not None:
            try:
                aligner.align(seg, pcm, self.engine.sample_rate)
            except Exception as exc:
                log.warning("Using estimated timing for segment %d: %s", idx, exc)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        log.debug("Segment %d ready: %.2fs audio in %.0f ms", idx, len(pcm) / self.engine.sample_rate, dt_ms)
        self._deliver(idx, pcm)

    def _deliver(self, idx, pcm):
        if self.cancel_event.is_set():
            return
        with self._lock:
            self._done.add(idx)
        # The playback stream is always 48 kHz, including in the lighter codec mode.
        if self.engine.sample_rate != SAMPLE_RATE:
            import torch
            from torchaudio.functional import resample
            pcm = resample(torch.from_numpy(pcm), self.engine.sample_rate, SAMPLE_RATE).numpy()
        self._on_segment_ready(self.session_id, idx, pcm)


class VelvetEngine:
    """Direct hybrid VelvetVoice runtime: GPU normalizer + CPU N-thread VelvetTTS + LavaSR 48 kHz."""

    def __init__(self):
        self._lock = threading.Lock()
        self.normalizer = None
        self.tts = None
        self.normalizer_is_gpu: bool = False
        self.voice_source: str = DEFAULT_VOICE
        self.presets: list[str] = list(FALLBACK_PRESETS)
        self.flow_gain: float = FLOW_GAIN
        self.cpu_threads: int = CPU_THREADS
        self.codec: str = CODEC
        self.sample_rate: int = SAMPLE_RATE
        self.ready: bool = False
        self.aligner: WordAligner | None = None

    def _ensure_models(self, on_status=None, on_progress=None) -> tuple[Path, Path]:
        models_dir, bundle_path, norm_path = resolve_model_paths()
        self._download_missing(models_dir, READER_MODELS, on_status, on_progress)
        return bundle_path, norm_path

    @staticmethod
    def _download_missing(directory, models, on_status, on_progress=None):
        for name, digest, title, size in models:
            if (directory / name).is_file():
                continue

            def report(message):
                if on_status:
                    on_status(f"{title} · {message}")

            def progress(done, total, rate):
                percent = min(100, 100 * done // total)
                report(f"{percent}% · {done / 1e6:.1f} of {total / 1e6:.1f} MB · {rate / 1e6:.1f} MB/s")
                if on_progress:
                    on_progress(percent)

            if on_progress:
                on_progress(-1)
            download(BASE + name.as_posix(), directory / name, digest, size, report, progress)

    def _resolve_voice(self, voice: str) -> tuple[str, bool]:
        if is_custom_wav_path(voice):
            p = Path(voice).expanduser()
            if p.is_file():
                return str(p.resolve()), True
            log.warning("Custom voice file not found (%s); falling back to '%s'.", voice, DEFAULT_VOICE)
            return DEFAULT_VOICE, False
        return voice.strip() or DEFAULT_VOICE, False

    def load(
        self,
        voice: str,
        *,
        flow_gain: float = FLOW_GAIN,
        cpu_threads: int = CPU_THREADS,
        codec: str = CODEC,
        on_status: Callable[[str], None] | None = None,
        on_progress: Callable[[int], None] | None = None,
    ) -> None:
        with self._lock:
            t_start = time.perf_counter()
            self.ready = False
            self.flow_gain = float(flow_gain)
            self.cpu_threads = int(cpu_threads)
            self.codec = codec if codec in ("48k", "24k") else CODEC
            self.sample_rate = 48000 if self.codec == "48k" else 24000

            if self.normalizer is not None:
                try:
                    self.normalizer.close()
                except Exception:
                    pass
                self.normalizer = None

            if on_status:
                on_status("Checking models...")
            bundle_path, norm_path = self._ensure_models(on_status, on_progress)
            if on_progress:
                on_progress(-1)

            if on_status:
                on_status("Starting the speech engine…")
            _bootstrap_llama_cuda_runtime()

            import llama_cpp as lc
            from velvet_tts.engine import VelvetTTS
            from velvet_tts.text_normalizer.model_cpp import SpeechTextNormalizer

            gpu_ok = bool(lc.llama_supports_gpu_offload())
            n_gpu_layers = -1 if gpu_ok else 0

            if on_status:
                on_status("Preparing text for speech…")
            try:
                self.normalizer = SpeechTextNormalizer(
                    norm_path,
                    n_ctx=NORMALIZER_CTX,
                    n_gpu_layers=n_gpu_layers,
                )
                self.normalizer_is_gpu = gpu_ok
            except Exception as exc:
                if gpu_ok:
                    log.warning("GPU normalizer failed (%s); falling back to CPU.", exc)
                    self.normalizer = SpeechTextNormalizer(
                        norm_path,
                        n_ctx=NORMALIZER_CTX,
                        n_gpu_layers=0,
                    )
                    self.normalizer_is_gpu = False
                else:
                    raise

            voice_src, truncate = self._resolve_voice(voice)
            if on_status:
                on_status("Loading your voice…")
            self.tts = None  # Release the previous model before allocating its replacement.
            self.tts = VelvetTTS(
                bundle=bundle_path,
                device="cpu",
                batch_size=1,
                capacity=CAPACITY,
                cpu_threads=self.cpu_threads,
                codec=self.codec,
                flow_gain=self.flow_gain,
                voice="alba" if truncate else voice_src,
            )
            if truncate:
                self.tts.use_voice(voice_src, truncate=True)
            self.voice_source = voice_src

            if getattr(self.tts, "_bundle_data", None) and "voices" in self.tts._bundle_data:
                self.presets = sorted(self.tts._bundle_data["voices"].keys())

            if on_status:
                on_status("Warming up your voice…")
            _ = self.normalizer.normalize("Hi.")
            _ = self.tts.generate(["Hi."])
            if self.aligner is None:
                if on_status:
                    on_status("Preparing word highlighting…")
                self.aligner = WordAligner.from_cache()
                log.info("Word timing: %s", "local Wav2Vec2" if self.aligner else "estimated")
            self.ready = True
            log.info(
                "Engine ready in %.2fs | norm=%s | voice=%s | bundle=small | %s LavaSR(CPU %dt) | flow_gain=%.2f",
                time.perf_counter() - t_start,
                "GPU" if self.normalizer_is_gpu else "CPU",
                Path(voice_src).name if is_custom_wav_path(voice_src) else voice_src,
                self.codec,
                self.cpu_threads,
                self.flow_gain,
            )

    def switch_voice(self, voice: str) -> str:
        with self._lock:
            if self.tts is None:
                self.voice_source = voice
                return voice
            voice_src, truncate = self._resolve_voice(voice)
            self.tts.use_voice(voice_src, truncate=truncate)
            self.voice_source = voice_src
            log.info("Switched voice to: %s", voice_src)
            return voice_src

    def preview_voice(self, voice: str, text: str = "Hi, this is a quick preview of my voice in Velvi.") -> tuple[np.ndarray, int]:
        """Synthesize new speech for both presets and voice clips without switching the reader."""
        with self._lock:
            if self.tts is None:
                raise RuntimeError("Engine is still loading.")
            prev_voice = self.voice_source
            changed = voice != prev_voice
            try:
                if changed:
                    self.tts.use_voice(voice, truncate=is_custom_wav_path(voice))
                return self._synthesize_locked(text), self.sample_rate
            finally:
                if changed:
                    source, truncate = self._resolve_voice(prev_voice)
                    self.tts.use_voice(source, truncate=truncate)
                    self.voice_source = source

    def generate_prompt_voice(
        self,
        *,
        description: str,
        name: str = "",
        emotion: str | None = None,
        gender: str | None = None,
        speed: float | None = None,
        pitch: float | None = None,
        on_status: Callable[[str], None] | None = None,
        on_progress: Callable[[int], None] | None = None,
    ) -> Path:
        """Lazy-load VelvetVoice VoiceLibrary on-demand to create a text-prompted .wav clone, then unload it."""
        _bootstrap_llama_cuda_runtime()
        import torch
        from velvet_tts import controls as control

        models_dir, _, _ = resolve_model_paths()
        refs_path = models_dir / VOICE_GEN_REFS_REL_PATH
        trans_path = models_dir / VOICE_GEN_TRANSFORMS_REL_PATH
        self._download_missing(models_dir, VOICE_MODELS, on_status, on_progress)
        prepare_voice_weights(on_status, on_progress)
        if on_progress:
            on_progress(-1)
        if on_status:
            on_status("Generating voice from prompt…")

        lib = control.VoiceLibrary(
            device="cpu",
            index_path=str(refs_path),
            models_path=str(trans_path),
        )
        try:
            kwargs = {
                k: v
                for k, v in {
                    "emotion": emotion or None,
                    "gender": gender or None,
                    "speed": speed,
                    "pitch": pitch,
                }.items()
                if v is not None
            }
            with torch.no_grad():
                result = lib.generate(description, **kwargs)
            voices_dir = resolve_voices_dir()
            stem = slugify_voice_name(name or description, fallback="prompt_voice")
            out_path = voices_dir / f"{stem}_{uuid.uuid4().hex[:6]}.wav"
            result.save(str(out_path))
            log.info("Generated prompt voice: %s", out_path.name)
            return out_path
        finally:
            del lib
            gc.collect()

    def normalize_texts(self, texts: list[str]) -> list[str]:
        if not texts:
            return []
        with self._lock:
            if self.normalizer is None:
                return list(texts)
            try:
                if self.normalizer_is_gpu and len(texts) > 1:
                    return self.normalizer.normalize_batch(texts)
                return [self.normalizer.normalize(t) for t in texts]
            except ValueError as exc:
                log.warning("Batch normalize fallback (%s)", exc)
                results: list[str] = []
                for t in texts:
                    try:
                        results.append(self.normalizer.normalize(t))
                    except Exception:
                        results.append(self._normalize_split_fallback(t))
                return results
            except Exception as exc:
                log.exception("Normalizer error (%s); using cleaned input text.", exc)
                return list(texts)

    def _normalize_split_fallback(self, text: str) -> str:
        words = text.split()
        if len(words) <= 6:
            return text
        mid = len(words) // 2
        try:
            return f"{self.normalizer.normalize(' '.join(words[:mid]))} {self.normalizer.normalize(' '.join(words[mid:]))}"
        except Exception:
            return text

    def synthesize_passage(self, lines: list[str], *, seed: int) -> tuple[np.ndarray, int] | None:
        """Use the longest prefix that Velvet can speak in one model call."""
        with self._lock:
            split = getattr(self.tts, "_split", None)
            if split is None:
                return None
            for count in range(len(lines), 1, -1):
                text = " ".join(lines[:count])
                if len(split(text)) == 1:
                    return self._synthesize_locked(text, seed=seed), count
        return None

    def synthesize_sentence(self, text: str, *, seed: int = 101) -> np.ndarray:
        with self._lock:
            return self._synthesize_locked(text, seed=seed)

    def _synthesize_locked(self, text: str, *, seed: int = 101) -> np.ndarray:
        if self.tts is None:
            raise RuntimeError("VelvetEngine is not loaded.")
        res = self.tts.generate([text], profile=False, seed=seed)
        wave = res.waveforms[0]
        arr = wave.detach().cpu().float().numpy() if hasattr(wave, "detach") else np.asarray(wave, dtype=np.float32)
        return np.ascontiguousarray(arr, dtype=np.float32)

    def close(self) -> None:
        with self._lock:
            self.ready = False
            if self.normalizer is not None:
                try:
                    self.normalizer.close()
                except Exception:
                    pass
                self.normalizer = None
            self.tts = None
            self.aligner = None
