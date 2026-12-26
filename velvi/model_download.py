"""Download pinned model files with byte counts and atomic cache updates."""

import hashlib
import os
from pathlib import Path
import time
from urllib.request import urlopen

from .config import (
    BUNDLE_REL_PATH, HF_REPO_ID, NORMALIZER_REL_PATH,
    VOICE_GEN_REFS_REL_PATH, VOICE_GEN_TRANSFORMS_REL_PATH,
)

BASE = f"https://huggingface.co/{HF_REPO_ID}/resolve/6f00ac82c9e6035f69c069e7031ad3013116f39a/"

READER_MODELS = (
    (BUNDLE_REL_PATH, "3c78da91e0905255b636d37ebad48955c543c8d163fd673e9404294e344c209c", "VelvetVoice  ·  Speech model", 278377469),
    (NORMALIZER_REL_PATH, "615e9b0e18cc2ba09a20ce627c1101c34d74e02bb0861da11f89429a9f2283bd", "VelvetVoice  ·  Text normalization", 233693152),
)
VOICE_MODELS = (
    (VOICE_GEN_REFS_REL_PATH, "c19f72840a62344943d91c765b40f301c91ef29aee3461daefdeb379c0d6d893", "Voice references", 15385047),
    (VOICE_GEN_TRANSFORMS_REL_PATH, "380f527c764d7d8876312dc2d2f2e5e43ec62511e64496e61e42199fb10ef70f", "Voice transforms", 3613835),
)


def download(url: str, target: Path, checksum: str, size: int, report, progress) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)

    if target.is_file():
        report("Checking the cached file…")
        with target.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() == checksum:
                return
        raise ValueError(f"Existing file differs from expected model. Move it aside and retry: {target}")
    partial = target.with_suffix(target.suffix + ".velvi-part")
    for attempt in range(3):
        try:
            h = hashlib.sha256()
            report(f"Connecting to the model server  ·  Attempt {attempt + 1} of 3")
            with urlopen(url, timeout=90) as response, partial.open("wb") as output:
                start = last = time.monotonic()
                while chunk := response.read(256 * 1024):
                    output.write(chunk)
                    h.update(chunk)
                    now = time.monotonic()
                    if now - last >= 0.15 or output.tell() == size:
                        rate = int(output.tell() / max(0.001, now - start))
                        progress(output.tell(), size, rate)
                        last = now
            if h.hexdigest() != checksum:
                raise ValueError("Checksum mismatch for " + target.name)
            os.replace(partial, target)
            return
        except (OSError, ValueError) as exc:
            report(str(exc))
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)
        finally:
            partial.unlink(missing_ok=True)


def prepare_voice_weights(on_status, on_progress) -> None:
    """Populate the Hub cache used by VoiceLibrary's encoder and codec."""
    from huggingface_hub import hf_hub_download, try_to_load_from_cache
    from tqdm import tqdm
    from velvet_tts.controls.search import CODEC, MODEL

    class ModelBar(tqdm):
        def __init__(self, *args, **kwargs):
            # Xet reports both file reconstruction and compressed network traffic.
            # Count only the reconstructed file, whose total size is known.
            name = kwargs.pop("name", "") or ""
            self.primary = not name.endswith(".transfer") and not str(kwargs.get("desc", "")).endswith("downloading bytes")
            kwargs.update(disable=False, mininterval=0.15, miniters=1)
            super().__init__(*args, **kwargs)

        def display(self, *args, **kwargs):
            if not self.primary or not self.total:
                return
            percent = min(100, int(100 * self.n / self.total))
            if on_progress:
                on_progress(percent)
            if on_status:
                rate = (self.n - self.initial) / max(0.001, time.time() - self.start_t) if hasattr(self, "start_t") else 0
                on_status(f"{title} · {percent}% · {self.n / 1e6:.1f} of {self.total / 1e6:.1f} MB · {rate / 1e6:.1f} MB/s")

    for repo, title in ((MODEL, "Voice search"), (CODEC, "Voice decoder")):
        if isinstance(try_to_load_from_cache(repo, "model.safetensors"), str):
            continue
        if on_progress:
            on_progress(-1)
        if on_status:
            on_status(f"Downloading {title.lower()}…")
        hf_hub_download(repo, "model.safetensors", tqdm_class=ModelBar)
