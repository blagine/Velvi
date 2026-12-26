"""Cache verified speech weights and exercise Velvi before installing shortcuts."""

import hashlib
import os
from pathlib import Path
import shutil
import tempfile

from velvi.config import resolve_models_dir
from velvi.model_download import BASE, READER_MODELS, download


def model_sources():
    """Look next to Setup and its source checkout, never scan the drive."""
    source = os.getenv("VELVI_MODEL_SOURCE")
    if source:
        yield Path(source).expanduser()
    folder = os.getenv("VELVI_SETUP_DIR")
    if folder:
        base = Path(folder)
        yield base / "velvet_models"
        for parent in (base, *base.parents[:2]):
            if (parent / "launch_velvi.pyw").is_file() and (parent / "pyproject.toml").is_file():
                yield parent / "velvet_models"
                yield parent.parent / "velvet_models"
                break


def copy_verified(source, target, digest, size):
    """Keep installed weights independent from editable source files."""
    try:
        if not source.is_file() or source.stat().st_size != size:
            return False
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as staging:
            copy = Path(staging) / target.name
            print("DETAIL Copying a local model and checking its contents…", flush=True)
            shutil.copyfile(source, copy)
            with copy.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                    print("DETAIL Local model differs from the required version.", flush=True)
                    return False
            if target.exists():
                return False
            copy.rename(target)
        print(f"DETAIL Reusing verified local model  ·  {size / 1e6:.1f} MB", flush=True)
        return True
    except OSError as exc:
        print(f"DETAIL Skipping unavailable local model ({exc.strerror}).", flush=True)
        return False


def prepare(url, target, digest, title, size, offline, sources=()):
    print("STEP " + title, flush=True)
    if not target.exists() and any(copy_verified(p, target, digest, size) for p in sources):
        return
    if offline and not target.is_file():
        raise FileNotFoundError(target)
    download(url, target, digest, size,
             lambda message: print("DETAIL", message, flush=True),
             lambda done, total, rate: print("BYTES", done, total, rate, flush=True))


def prepare_models(offline=False):
    """Download before importing the engine, which can stay idle for over an hour."""
    models = resolve_models_dir()
    for name, digest, title, size in READER_MODELS:
        prepare(BASE + name.as_posix(), models / name, digest, title, size, offline,
                (folder / name for folder in dict.fromkeys(model_sources())))

    # Mirror torch.hub's default cache path and check it against Torch below.
    cache = Path(os.getenv("XDG_CACHE_HOME", "~/.cache"))
    home = Path(os.getenv("TORCH_HOME", cache / "torch")).expanduser()
    name = "wav2vec2_fairseq_base_ls960_asr_ls960.pth"
    target = home / "hub/checkpoints" / name
    prepare("https://download.pytorch.org/torchaudio/models/" + name, target,
            "488fd4f16de84438ffc945334278c1b9fb9b7159a806c1080b16111a958c945d",
            "Wav2Vec2  ·  Word timing", 377664473, offline)
    return target


def main():
    target = prepare_models(offline=os.getenv("VELVI_SETUP_OFFLINE") == "1")
    print("STEP Testing the reader and audio", flush=True)
    from velvi.__main__ import QApplication
    from velvi.tts_engine import VelvetEngine
    from velvi.ui.settings_dialog import SettingsDialog
    from velvi.config import ReaderSettings
    import torch
    import torchaudio

    name = Path(torchaudio.pipelines.WAV2VEC2_ASR_BASE_960H._path).name
    if target != Path(torch.hub.get_dir()) / "checkpoints" / name:
        raise RuntimeError("Unexpected word timing model path.")

    app = QApplication([])
    engine = VelvetEngine()
    try:
        engine.load("anna")
        if engine.aligner is None:
            raise RuntimeError("The word alignment model could not load.")
        samples = engine.synthesize_sentence("Velvi is ready.")
        if len(samples) < 1000 or max(abs(samples)) < 0.001:
            raise RuntimeError("Speech check failed.")
        dialog = SettingsDialog(ReaderSettings(), engine.presets, engine=engine)
        if dialog.grab().isNull():
            raise RuntimeError("Could not render Settings.")
        dialog.close()
        app.processEvents()
        print(f"Verified settings, word timing and {len(samples)} audio samples at {engine.sample_rate} Hz.")
    finally:
        engine.close()


if __name__ == "__main__":
    main()
