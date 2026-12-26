"""Configuration, locked engine specs, trigger labels, path discovery, and atomic settings persistence."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import os
import re
from pathlib import Path
import tempfile

# Default VelvetVoice engine specifications
SAMPLE_RATE = 48000
FLOW_GAIN = 0.9
CPU_THREADS = 3
CAPACITY = 2048
BUNDLE_NAME = "small"
CODEC = "48k"
NORMALIZER_CTX = 1024
DEFAULT_VOICE = "anna"

DEFAULT_READ_TRIGGER = "mouse:xbutton2"
DEFAULT_PAUSE_TRIGGER = "mouse:xbutton1"

HF_REPO_ID = "YatharthS/VelvetVoice"
BUNDLE_REL_PATH = Path("tts_backbone") / "velvet_small.pt"
NORMALIZER_REL_PATH = Path("text_normalizer") / "text_normalizer.gguf"
VOICE_GEN_REFS_REL_PATH = Path("voice_generator") / "references.pt"
VOICE_GEN_TRANSFORMS_REL_PATH = Path("voice_generator") / "transforms.pt"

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
HIGHLIGHT_STYLES = ("soft", "classic", "brush", "orbit", "wave")
DEFAULT_TINT = "#1c94ff"
VALID_FOLLOW_STYLES = ("on_screen", "popup")
VALID_SWALLOW_MODES = ("when_active", "always", "never")
VALID_CODECS = ("48k", "24k")

_VK_NAMES: dict[int, str] = {
    0x08: "Backspace",
    0x09: "Tab",
    0x0D: "Enter",
    0x13: "Pause",
    0x14: "CapsLock",
    0x1B: "Esc",
    0x20: "Space",
    0x21: "PageUp",
    0x22: "PageDown",
    0x23: "End",
    0x24: "Home",
    0x25: "Left",
    0x26: "Up",
    0x27: "Right",
    0x28: "Down",
    0x2D: "Insert",
    0x2E: "Delete",
    0xBA: ";",
    0xBB: "=",
    0xBC: ",",
    0xBD: "-",
    0xBE: ".",
    0xBF: "/",
    0xC0: "`",
    0xDB: "[",
    0xDC: "\\",
    0xDD: "]",
    0xDE: "'",
}
for _i in range(1, 25):
    _VK_NAMES[0x6F + _i] = f"F{_i}"
for _c in range(ord("A"), ord("Z") + 1):
    _VK_NAMES[_c] = chr(_c)
for _c in range(ord("0"), ord("9") + 1):
    _VK_NAMES[_c] = chr(_c)


def format_trigger_label(binding: str, short: bool = False) -> str:
    """Human-readable label for a mouse or keyboard trigger binding string."""
    b = (binding or "").strip().lower()
    if b == "mouse:xbutton1":
        return "MB4" if short else "MB4 (Side Back)"
    if b == "mouse:xbutton2":
        return "MB5" if short else "MB5 (Side Forward)"
    if b == "mouse:middle":
        return "Middle Click" if short else "Mouse Middle Button"
    if b.startswith("mouse:xbutton:"):
        num = b.split(":", 2)[2]
        return f"Mouse X{num}" if short else f"Mouse XButton {num}"
    if b.startswith("key:"):
        raw = b.split(":", 1)[1]
        try:
            vk = int(raw, 0)
            name = _VK_NAMES.get(vk, f"Key 0x{vk:02X}")
            return name
        except ValueError:
            return raw.upper()
    if not b or b == "none":
        return "Unbound"
    return binding


def is_valid_trigger(binding: str) -> bool:
    b = (binding or "").strip().lower()
    if b in ("mouse:xbutton1", "mouse:xbutton2", "mouse:middle", "none"):
        return True
    if b.startswith("mouse:xbutton:"):
        try:
            return int(b.split(":", 2)[2]) >= 1
        except ValueError:
            return False
    if b.startswith("key:"):
        try:
            vk = int(b.split(":", 1)[1], 0)
            return 1 <= vk <= 254
        except ValueError:
            return False
    return False


def resolve_voices_dir() -> Path:
    """Directory where user-imported, mic-recorded, and prompt-generated .wav clones are stored."""
    voices_dir = APP_DATA_DIR / "voices"
    voices_dir.mkdir(parents=True, exist_ok=True)
    return voices_dir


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
    soften_sibilance: bool = True
    highlight_mode: str = "word"
    highlight_style: str = "soft"
    hover_style: str = "soft"
    highlight_color: str = DEFAULT_TINT
    hover_color: str = DEFAULT_TINT
    follow_style: str = "on_screen"
    auto_scroll: bool = True
    earcons_enabled: bool = True
    read_trigger: str = DEFAULT_READ_TRIGGER
    pause_trigger: str = DEFAULT_PAUSE_TRIGGER
    read_swallow_mode: str = "when_active"
    reader_font_size: int = 12
    flow_gain: float = FLOW_GAIN
    cpu_threads: int = CPU_THREADS
    codec: str = CODEC
    dismiss_on_finish: bool = True
    start_with_windows: bool = True
    blob_pos: list[int] | None = None
    reader_rect: list[int] | None = None

    def sanitize(self) -> "ReaderSettings":
        self.speed = round(clamp_float(self.speed, 0.5, 2.5, 1.0), 2)
        self.volume = round(clamp_float(self.volume, 0.0, 1.0, 0.9), 2)
        self.muted = bool(self.muted)
        self.soften_sibilance = bool(self.soften_sibilance)
        if self.highlight_mode not in VALID_HIGHLIGHT_MODES:
            self.highlight_mode = "word"
        for field in ("highlight_style", "hover_style"):
            if getattr(self, field) == "spark":
                setattr(self, field, "classic")
            elif getattr(self, field) not in HIGHLIGHT_STYLES:
                setattr(self, field, "soft")
        for field in ("highlight_color", "hover_color"):
            value = getattr(self, field)
            valid = isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value)
            setattr(self, field, value.lower() if valid else DEFAULT_TINT)
        if self.follow_style not in VALID_FOLLOW_STYLES:
            self.follow_style = "on_screen"
        self.auto_scroll = bool(self.auto_scroll)
        self.earcons_enabled = bool(self.earcons_enabled)
        if not is_valid_trigger(self.read_trigger):
            self.read_trigger = DEFAULT_READ_TRIGGER
        if not is_valid_trigger(self.pause_trigger):
            self.pause_trigger = DEFAULT_PAUSE_TRIGGER
        if self.read_swallow_mode not in VALID_SWALLOW_MODES:
            self.read_swallow_mode = "when_active"
        try:
            self.reader_font_size = max(10, min(20, int(self.reader_font_size)))
        except (TypeError, ValueError):
            self.reader_font_size = 12
        self.flow_gain = round(clamp_float(self.flow_gain, 0.5, 1.5, FLOW_GAIN), 2)
        try:
            self.cpu_threads = max(1, min(8, int(self.cpu_threads)))
        except (TypeError, ValueError):
            self.cpu_threads = CPU_THREADS
        if self.codec not in VALID_CODECS:
            self.codec = CODEC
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
    """Load settings from JSON, migrating legacy v1.0 keys cleanly."""
    if not path.is_file():
        return ReaderSettings()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return ReaderSettings()

        # Migrate legacy v1.0 trigger keys if present
        if "read_swallow_mode" not in raw and "swallow_f6_when_active" in raw:
            raw["read_swallow_mode"] = "when_active" if raw["swallow_f6_when_active"] else "never"
        if "read_trigger" not in raw and raw.get("mouse_trigger") in ("xbutton1", "xbutton2"):
            raw["read_trigger"] = f"mouse:{raw['mouse_trigger']}"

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
