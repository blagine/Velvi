"""Download pinned model files with byte counts and atomic cache updates."""

import hashlib
from http.client import HTTPException
import os
from pathlib import Path
import re
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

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


def _receive(url, partial, offset, size, report, progress):
    request = url
    if offset:
        request = Request(url, headers={"Range": f"bytes={offset}-", "Accept-Encoding": "identity"})
    try:
        response = urlopen(request, timeout=90)
    except HTTPError as exc:
        if offset and exc.code == 416:
            partial.unlink(missing_ok=True)
        exc.close()
        raise

    with response:
        status = getattr(response, "status", 200)
        if status == 206:
            header = response.headers.get("Content-Range", "")
            if not re.fullmatch(fr"bytes {offset}-{size - 1}/{size}", header, re.IGNORECASE):
                partial.unlink(missing_ok=True)
                raise ValueError("Invalid download range. Restarting this file.")
        elif status == 200:
            # A server may ignore Range and return the entire file.
            offset = 0
        else:
            raise OSError(f"Unexpected model server response ({status})")

        if offset:
            report(f"Resuming from {offset / 1e6:.1f} MB")
        with partial.open("ab" if offset else "wb") as output:
            start = last = time.monotonic()
            while chunk := response.read(64 * 1024):
                if output.tell() + len(chunk) > size:
                    raise ValueError("Model exceeds the expected size.")
                output.write(chunk)
                now = time.monotonic()
                if now - last >= 0.15 and output.tell() < size:
                    rate = int((output.tell() - offset) / max(0.001, now - start))
                    progress(output.tell(), size, rate)
                    last = now
    if partial.stat().st_size != size:
        raise OSError("Download interrupted. Keeping the partial file.")
    return int((size - offset) / max(0.001, time.monotonic() - start))


def download(url: str, target: Path, checksum: str, size: int, report, progress) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)

    if target.is_file():
        report("Checking the cached file…")
        with target.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() == checksum:
                report(f"Reusing verified file  ·  {size / 1e6:.1f} MB")
                return
        raise ValueError(f"Existing file differs from expected model. Move it aside and retry: {target}")
    partial = target.with_suffix(target.suffix + ".velvi-part")
    if partial.is_symlink() or (partial.exists() and partial.stat().st_nlink != 1):
        raise ValueError(f"Unexpected link at {partial}")
    for attempt in range(3):
        try:
            offset = partial.stat().st_size if partial.exists() else 0
            if offset > size:
                partial.unlink()
                offset = 0
            rate = 0
            if offset < size:
                report(f"Connecting to the model server  ·  Attempt {attempt + 1} of 3")
                rate = _receive(url, partial, offset, size, report, progress)
            with partial.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != checksum:
                    raise ValueError("Checksum mismatch for " + target.name)
            os.replace(partial, target)
        except (OSError, HTTPException, ValueError) as exc:
            if isinstance(exc, ValueError):
                partial.unlink(missing_ok=True)
            report(str(exc))
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)
        else:
            if progress:
                progress(size, size, rate)
            return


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
