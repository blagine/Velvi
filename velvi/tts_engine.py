"""VelvetVoice hybrid engine (GPU normalizer + CPU 3-thread VelvetTTS + LavaSR 48 kHz) with priority streaming."""

from __future__ import annotations

import importlib.util
import logging
import os
from pathlib import Path
import sys
import threading
import time
from typing import Callable

import numpy as np

from .config import (
    BUNDLE_REL_PATH,
    CAPACITY,
    CODEC,
    CPU_THREADS,
    DEFAULT_VOICE,
    FALLBACK_PRESETS,
    FLOW_GAIN,
    HF_REPO_ID,
    NORMALIZER_CTX,
    NORMALIZER_REL_PATH,
    SAMPLE_RATE,
    resolve_model_paths,
)
from .text_segments import TextSegment, align_words_to_audio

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


def _is_custom_wav_path(voice: str) -> bool:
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
    ):
        self.engine = engine
        self.session_id = session_id
        self.segments = segments
        self._on_segment_ready = on_segment_ready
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
            # Continue forward from last synthesized index first
            for i in range(cursor_hint, len(self.segments)):
                if i not in self._done:
                    return i
            # Back-fill any earlier skipped segments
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
            # 1. Immediately normalize & synthesize segment 0 (or prioritized) for fastest TTFA
            cursor = self._next_segment(0)
            if cursor is not None and not self.cancel_event.is_set():
                self._ensure_normalized_batch([cursor])
                if not self.cancel_event.is_set():
                    self._synthesize_one(cursor)
                    cursor = cursor + 1

            # 2. Batch-normalize remaining segments (8 at a time on GPU; 1-by-1 on CPU fallback)
            remaining = [i for i in range(len(self.segments)) if i not in self._normalized]
            batch_size = 8 if self.engine.normalizer_is_gpu else 1
            for start in range(0, len(remaining), batch_size):
                if self.cancel_event.is_set():
                    return
                self._ensure_normalized_batch(remaining[start : start + batch_size])
                # If a user jumped ahead while normalizing, synthesize prioritized segment immediately
                with self._lock:
                    has_prio = self._priority_index is not None and self._priority_index not in self._done
                if has_prio:
                    nxt = self._next_segment(cursor or 0)
                    if nxt is not None and not self.cancel_event.is_set():
                        self._synthesize_one(nxt)
                        cursor = nxt + 1

            # 3. Synthesize all remaining segments in priority order
            while not self.cancel_event.is_set():
                nxt = self._next_segment(cursor or 0)
                if nxt is None:
                    break
                if nxt not in self._normalized:
                    self._ensure_normalized_batch([nxt])
                if self.cancel_event.is_set():
                    return
                self._synthesize_one(nxt)
                cursor = nxt + 1
        except Exception as exc:
            if not self.cancel_event.is_set():
                log.exception("Synthesis session %d failed: %s", self.session_id, exc)
                if self._on_error:
                    self._on_error(self.session_id, str(exc))

    def _synthesize_one(self, idx: int) -> None:
        seg = self.segments[idx]
        text = (seg.normalized_text or seg.speak_text).strip()
        if not text:
            text = seg.speak_text.strip()
        t0 = time.perf_counter()
        pcm = self.engine.synthesize_sentence(text)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        if self.cancel_event.is_set():
            return
        align_words_to_audio(seg, pcm, sample_rate=SAMPLE_RATE)
        with self._lock:
            self._done.add(idx)
        log.debug("Segment %d ready: %.2fs audio in %.0f ms", idx, len(pcm) / SAMPLE_RATE, dt_ms)
        self._on_segment_ready(self.session_id, idx, pcm)


class VelvetEngine:
    """Direct hybrid VelvetVoice runtime: GPU normalizer + CPU 3-thread VelvetTTS + LavaSR 48 kHz."""

    def __init__(self):
        self._lock = threading.Lock()
        self.normalizer = None
        self.tts = None
        self.normalizer_is_gpu: bool = False
        self.voice_source: str = DEFAULT_VOICE
        self.presets: list[str] = list(FALLBACK_PRESETS)
        self.ready: bool = False

    def _ensure_models(self, on_status: Callable[[str], None] | None = None) -> tuple[Path, Path]:
        from huggingface_hub import hf_hub_download

        models_dir, bundle_path, norm_path = resolve_model_paths()
        if not bundle_path.is_file():
            if on_status:
                on_status("Downloading VelvetVoice small model...")
            log.info("Downloading %s into %s", BUNDLE_REL_PATH, models_dir)
            hf_hub_download(
                repo_id=HF_REPO_ID,
                filename=BUNDLE_REL_PATH.as_posix(),
                local_dir=str(models_dir),
            )
        if not norm_path.is_file():
            if on_status:
                on_status("Downloading text normalizer...")
            log.info("Downloading %s into %s", NORMALIZER_REL_PATH, models_dir)
            hf_hub_download(
                repo_id=HF_REPO_ID,
                filename=NORMALIZER_REL_PATH.as_posix(),
                local_dir=str(models_dir),
            )
        return bundle_path, norm_path

    def _resolve_voice(self, voice: str) -> tuple[str, bool]:
        """Return (resolved_voice_source, truncate). Falls back cleanly to 'anna' if custom file missing."""
        if _is_custom_wav_path(voice):
            p = Path(voice).expanduser()
            if p.is_file():
                return str(p.resolve()), True
            log.warning("Custom voice file not found (%s); falling back to '%s'.", voice, DEFAULT_VOICE)
            return DEFAULT_VOICE, False
        return voice.strip() or DEFAULT_VOICE, False

    def load(self, voice: str, on_status: Callable[[str], None] | None = None) -> None:
        with self._lock:
            t_start = time.perf_counter()
            if on_status:
                on_status("Checking models...")
            bundle_path, norm_path = self._ensure_models(on_status=on_status)

            if on_status:
                on_status("Initializing runtime...")
            _bootstrap_llama_cuda_runtime()

            import llama_cpp as lc
            from velvet_tts.engine import VelvetTTS
            from velvet_tts.text_normalizer.model_cpp import SpeechTextNormalizer

            gpu_ok = bool(lc.llama_supports_gpu_offload())
            n_gpu_layers = -1 if gpu_ok else 0

            if on_status:
                on_status(f"Loading normalizer ({'GPU' if gpu_ok else 'CPU'})...")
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
                on_status("Loading VelvetTTS (CPU 3t, 48 kHz)...")
            self.tts = VelvetTTS(
                bundle=bundle_path,
                device="cpu",
                batch_size=1,
                capacity=CAPACITY,
                cpu_threads=CPU_THREADS,
                codec=CODEC,
                flow_gain=FLOW_GAIN,
            )
            self.tts.use_voice(voice_src, truncate=truncate)
            self.voice_source = voice_src

            # Populate bundled preset voice names dynamically
            if getattr(self.tts, "_bundle_data", None) and "voices" in self.tts._bundle_data:
                self.presets = sorted(self.tts._bundle_data["voices"].keys())

            # Tiny warmup so first F6 trigger feels instantaneous
            if on_status:
                on_status("Warming up...")
            _ = self.normalizer.normalize("Hi.")
            _ = self.tts.generate(["Hi."])
            self.ready = True
            log.info(
                "Engine ready in %.2fs | norm=%s | voice=%s | bundle=small | 48kHz LavaSR(CPU 3t) | flow_gain=%.1f",
                time.perf_counter() - t_start,
                "GPU" if self.normalizer_is_gpu else "CPU",
                Path(voice_src).name if _is_custom_wav_path(voice_src) else voice_src,
                FLOW_GAIN,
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
                # Context length fallback: normalize one-by-one and split if still too long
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
        left = " ".join(words[:mid])
        right = " ".join(words[mid:])
        try:
            return f"{self.normalizer.normalize(left)} {self.normalizer.normalize(right)}"
        except Exception:
            return text

    def synthesize_sentence(self, text: str) -> np.ndarray:
        """Synthesize a single normalized sentence into 48 kHz LavaSR-enhanced mono float32 PCM."""
        with self._lock:
            if self.tts is None:
                raise RuntimeError("VelvetEngine is not loaded.")
            res = self.tts.generate([text], profile=False)
            wave = res.waveforms[0]
            if hasattr(wave, "detach"):
                arr = wave.detach().cpu().float().numpy()
            else:
                arr = np.asarray(wave, dtype=np.float32)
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
