"""Voice library management: custom clone scanning, file import, mic recording, and safe deletion."""

from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path
import re
import threading
import time
import uuid

import numpy as np
import sounddevice as sd
import soundfile as sf

from .config import APP_DATA_DIR, PROJECT_ROOT, SAMPLE_RATE, resolve_voices_dir

log = logging.getLogger("velvi.voices")


@dataclass
class VoiceEntry:
    name: str
    label: str
    source: str
    kind: str  # "custom" | "preset"
    duration_s: float | None = None
    size_kb: float | None = None
    managed: bool = False


def slugify_voice_name(name: str, fallback: str = "voice") -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", (name or "").strip().lower()).strip("_")
    return slug[:36] or fallback


def _inspect_wav(path: Path, managed: bool) -> VoiceEntry | None:
    if not path.is_file():
        return None
    dur: float | None = None
    try:
        info = sf.info(str(path))
        dur = float(info.duration)
    except Exception:
        pass
    size_kb = round(path.stat().st_size / 1024.0, 1)
    return VoiceEntry(
        name=path.stem,
        label=path.stem,
        source=str(path.resolve()),
        kind="custom",
        duration_s=dur,
        size_kb=size_kb,
        managed=managed,
    )


def list_custom_voices(extra_dirs: list[Path] | None = None) -> list[VoiceEntry]:
    """Only source checkouts auto-discover sibling VelvetVoice recordings."""
    managed_dir = resolve_voices_dir().resolve()
    scan_dirs: list[tuple[Path, bool]] = [(managed_dir, True)]
    if extra_dirs is not None:
        for d in extra_dirs:
            scan_dirs.append((d.resolve(), False))
    elif APP_DATA_DIR == PROJECT_ROOT:
        sibling = PROJECT_ROOT.parent / "outputs" / "voices"
        if sibling.is_dir():
            scan_dirs.append((sibling.resolve(), False))

    seen: set[str] = set()
    entries: list[VoiceEntry] = []
    for folder, managed in scan_dirs:
        if not folder.is_dir():
            continue
        files = sorted(
            [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in (".wav", ".wave")],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for p in files:
            key = str(p.resolve()).lower()
            if key in seen:
                continue
            seen.add(key)
            entry = _inspect_wav(p, managed=managed)
            if entry is not None:
                entries.append(entry)
    return entries


def import_voice_file(
    src_path: str | Path,
    voice_name: str = "",
    voices_dir: Path | None = None,
) -> VoiceEntry:
    """Decode any supported audio file into mono PCM_16 .wav inside the managed voices directory."""
    src = Path(src_path).expanduser().resolve(strict=True)
    audio, sr = sf.read(str(src), dtype="float32", always_2d=False)
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    audio = np.ascontiguousarray(audio, dtype=np.float32)
    duration = len(audio) / float(sr)
    if duration < 0.5:
        raise ValueError("Reference audio is too short (< 0.5s). Use at least 3 seconds for good cloning.")

    peak = float(np.max(np.abs(audio))) if audio.size else 0.0
    if not np.isfinite(peak) or peak < 0.0001:
        raise ValueError("No usable audio in this clip. Choose a recording with clear speech.")
    if peak > 0.98:
        audio *= 0.95 / peak

    target_dir = (voices_dir or resolve_voices_dir()).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    stem = slugify_voice_name(voice_name or src.stem, fallback="clone")
    out_path = target_dir / f"{stem}_{uuid.uuid4().hex[:6]}.wav"
    sf.write(str(out_path), audio, int(sr), subtype="PCM_16")
    entry = _inspect_wav(out_path, managed=True)
    assert entry is not None
    log.info("Imported custom voice: %s (%.2fs, %.1f KB)", out_path.name, duration, entry.size_kb or 0.0)
    return entry


def save_recorded_voice(
    pcm: np.ndarray,
    sample_rate: int,
    voice_name: str = "",
    voices_dir: Path | None = None,
) -> VoiceEntry:
    """Validate and save microphone recording to the managed voices directory."""
    arr = np.asarray(pcm, dtype=np.float32).reshape(-1)
    duration = len(arr) / float(sample_rate)
    if duration < 0.5:
        raise ValueError("Recording is too short (< 0.5s). Record at least 3 seconds for best voice cloning.")

    peak = float(np.max(np.abs(arr))) if arr.size else 0.0
    if not np.isfinite(peak) or peak < 0.0001:
        raise ValueError("No usable audio recorded. Check your microphone and try again.")
    if peak > 0.01:
        # Gentle normalization for clean reference cloning
        target_peak = 0.85 if peak < 0.5 or peak > 0.95 else peak
        arr = arr * (target_peak / peak)

    target_dir = (voices_dir or resolve_voices_dir()).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    stem = slugify_voice_name(voice_name or "mic_clone", fallback="mic_clone")
    out_path = target_dir / f"{stem}_{uuid.uuid4().hex[:6]}.wav"
    sf.write(str(out_path), arr, int(sample_rate), subtype="PCM_16")
    entry = _inspect_wav(out_path, managed=True)
    assert entry is not None
    log.info("Saved recorded voice: %s (%.2fs)", out_path.name, duration)
    return entry


def delete_managed_voice(path: str | Path, voices_dir: Path | None = None) -> bool:
    """Delete a voice file strictly inside the managed voices directory."""
    target_dir = (voices_dir or resolve_voices_dir()).resolve()
    candidate = Path(path).expanduser().resolve()
    if candidate.parent != target_dir:
        raise PermissionError("Only voices stored in Velvi's managed voices folder can be deleted here.")
    if not candidate.is_file():
        return False
    candidate.unlink()
    log.info("Deleted managed voice: %s", candidate.name)
    return True


class MicRecorder:
    """Lightweight 48 kHz mono microphone recorder with live RMS level meter."""

    def __init__(self, sample_rate: int = SAMPLE_RATE):
        self.sample_rate = sample_rate
        self._lock = threading.Lock()
        self._chunks: list[np.ndarray] = []
        self._stream: sd.InputStream | None = None
        self._started_at: float = 0.0
        self._rms: float = 0.0
        self.recording: bool = False

    def _callback(self, indata: np.ndarray, _frames: int, _time_info, _status) -> None:
        chunk = np.array(indata[:, 0], dtype=np.float32, copy=True)
        rms = float(np.sqrt(np.mean(chunk * chunk))) if chunk.size else 0.0
        with self._lock:
            self._chunks.append(chunk)
            self._rms = rms

    @property
    def rms(self) -> float:
        with self._lock:
            return self._rms

    @property
    def elapsed_s(self) -> float:
        if not self.recording:
            return 0.0
        return max(0.0, time.monotonic() - self._started_at)

    def start(self) -> None:
        if self.recording:
            return
        with self._lock:
            self._chunks.clear()
            self._rms = 0.0
        self._stream = sd.InputStream(
            samplerate=self.sample_rate,
            channels=1,
            dtype="float32",
            blocksize=1024,
            callback=self._callback,
        )
        self._stream.start()
        self._started_at = time.monotonic()
        self.recording = True

    def stop(self) -> np.ndarray:
        if not self.recording:
            return np.zeros(0, dtype=np.float32)
        self.recording = False
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        with self._lock:
            if not self._chunks:
                return np.zeros(0, dtype=np.float32)
            out = np.concatenate(self._chunks, axis=0)
            self._chunks.clear()
            self._rms = 0.0
            return out
