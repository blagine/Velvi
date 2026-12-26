"""Configuration, locked engine specs, path discovery, and atomic settings persistence."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import tempfile

# Locked-in VelvetVoice engine specifications
SAMPLE_RATE = 48000
FLOW_GAIN = 0.9
CPU_THREADS = 3
CAPACITY = 2048
BUNDLE_NAME = "small"
CODEC = "48k"
NORMALIZER_CTX = 1024
DEFAULT_VOICE = "anna"

HF_REPO_ID = "YatharthS/VelvetVoice"
BUNDLE_REL_PATH = Path("tts_backbone") / "velvet_small.pt"
NORMALIZER_REL_PATH = Path("text_normalizer") / "text_normalizer.gguf"

# Repository / package roots
PACKAGE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE_DIR.parent


def _resolve_app_data_dir() -> Path:
    """Use project root when running from source checkout; %LOCALAPPDATA% otherwise."""
    if (PROJECT_ROOT / "pyproject.toml").is_file() and (PROJECT_ROOT / "launch_velvi.pyw").is_file():
        return PROJECT_ROOT
    local_app_data = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    data_dir = Path(local_app_data) / "Velvi"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


APP_DATA_DIR = _resolve_app_data_dir()
SETTINGS_PATH = APP_DATA_DIR / "settings.json"
LOG_PATH = APP_DATA_DIR / "velvi.log"

FALLBACK_PRESETS = [
    "anna",
    "alba",
    "charles",
    "eve",
    "fantine",
    "george",
    "jane",
    "michael",
]

VALID_HIGHLIGHT_MODES = ("word", "sentence", "off")
VALID_MOUSE_TRIGGERS = ("none", "xbutton1", "xbutton2")


def resolve_models_dir() -> Path:
    """Locate existing VelvetVoice model directory or default to %LOCALAPPDATA%\\Velvi\\models."""
    env_dir = os.environ.get("VELVET_MODELS_DIR")
    if env_dir:
        candidate = Path(env_dir).expanduser().resolve()
        candidate.mkdir(parents=True, exist_ok=True)
        return candidate

    candidates = [
        PROJECT_ROOT / "velvet_models",
        PROJECT_ROOT.parent / "velvet_models",
        Path.cwd() / "velvet_models",
    ]
    for candidate in candidates:
        if (candidate / BUNDLE_REL_PATH).is_file() or (candidate / NORMALIZER_REL_PATH).is_file():
            return candidate.resolve()

    local_app_data = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    default_dir = Path(local_app_data) / "Velvi" / "models"
    default_dir.mkdir(parents=True, exist_ok=True)
    return default_dir


def resolve_model_paths() -> tuple[Path, Path, Path]:
    """Return (models_dir, bundle_path, normalizer_path)."""
    models_dir = resolve_models_dir()
    return (
        models_dir,
        models_dir / BUNDLE_REL_PATH,
        models_dir / NORMALIZER_REL_PATH,
    )


def clamp_float(value: float, low: float, high: float, default: float) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    if v != v:  # NaN
        return default
    return max(low, min(high, v))


@dataclass
class ReaderSettings:
    voice: str = DEFAULT_VOICE
    speed: float = 1.0
    volume: float = 0.9
    muted: bool = False
    highlight_mode: str = "word"
    auto_scroll: bool = True
    earcons_enabled: bool = True
    swallow_f6_when_active: bool = True
    mouse_trigger: str = "none"
    dismiss_on_finish: bool = False
    start_with_windows: bool = True
    blob_pos: list[int] | None = None
    reader_rect: list[int] | None = None

    def sanitize(self) -> "ReaderSettings":
        self.speed = round(clamp_float(self.speed, 0.5, 2.5, 1.0), 2)
        self.volume = round(clamp_float(self.volume, 0.0, 1.0, 0.9), 2)
        self.muted = bool(self.muted)
        if self.highlight_mode not in VALID_HIGHLIGHT_MODES:
            self.highlight_mode = "word"
        self.auto_scroll = bool(self.auto_scroll)
        self.earcons_enabled = bool(self.earcons_enabled)
        self.swallow_f6_when_active = bool(self.swallow_f6_when_active)
        if self.mouse_trigger not in VALID_MOUSE_TRIGGERS:
            self.mouse_trigger = "none"
        self.dismiss_on_finish = bool(self.dismiss_on_finish)
        self.start_with_windows = bool(self.start_with_windows)
        if not isinstance(self.voice, str) or not self.voice.strip():
            self.voice = DEFAULT_VOICE
        if isinstance(self.blob_pos, list) and len(self.blob_pos) == 2:
            try:
                self.blob_pos = [int(self.blob_pos[0]), int(self.blob_pos[1])]
            except (TypeError, ValueError):
                self.blob_pos = None
        else:
            self.blob_pos = None
        if isinstance(self.reader_rect, list) and len(self.reader_rect) == 4:
            try:
                self.reader_rect = [int(x) for x in self.reader_rect]
            except (TypeError, ValueError):
                self.reader_rect = None
        else:
            self.reader_rect = None
        return self


def load_settings(path: Path = SETTINGS_PATH) -> ReaderSettings:
    """Load settings from JSON, falling back safely to defaults on missing/corrupt files."""
    if not path.is_file():
        return ReaderSettings()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return ReaderSettings()
        valid_keys = set(ReaderSettings.__dataclass_fields__.keys())
        filtered = {k: v for k, v in raw.items() if k in valid_keys}
        return ReaderSettings(**filtered).sanitize()
    except Exception:
        return ReaderSettings()


def save_settings(settings: ReaderSettings, path: Path = SETTINGS_PATH) -> None:
    """Atomically write settings JSON to disk."""
    settings.sanitize()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(asdict(settings), indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix=".settings_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
