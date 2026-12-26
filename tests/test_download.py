"""Offline coverage of the same model downloader used by setup and Settings."""

import hashlib
from io import BytesIO
import sys
from types import SimpleNamespace

import pytest

from velvi import model_download
from velvi.tts_engine import VelvetEngine


def test_download_reports_bytes_retries_and_reuses_verified_file(tmp_path, monkeypatch):
    payload = b"full model"
    digest = hashlib.sha256(payload).hexdigest()
    target = tmp_path / "test.pt"
    responses = iter([b"partial", payload])
    monkeypatch.setattr(model_download, "urlopen", lambda *a, **kw: BytesIO(next(responses)))
    monkeypatch.setattr(model_download.time, "sleep", lambda _: None)
    messages, progress = [], []
    model = [(target.relative_to(tmp_path), digest, "Sample", len(payload))]
    VelvetEngine._download_missing(tmp_path, model, messages.append, progress.append)
    assert progress == [-1, 100]
    assert "Sample · 100%" in messages[-1] and "MB/s" in messages[-1]
    assert any("Attempt 2" in msg for msg in messages)
    assert target.read_bytes() == payload
    model_download.download("unused", target, digest, len(payload), messages.append, None)
    assert not list(tmp_path.glob("*.velvi-part"))


def test_corrupt_download_never_replaces_a_model(tmp_path, monkeypatch):
    target = tmp_path / "test.pt"
    monkeypatch.setattr(model_download, "urlopen", lambda *a, **kw: BytesIO(b"bad"))
    monkeypatch.setattr(model_download.time, "sleep", lambda _: None)
    with pytest.raises(ValueError, match="Checksum"):
        model_download.download("unused", target, "invalid", 5, lambda msg: None, lambda *args: None)
    assert not list(tmp_path.iterdir())


def test_voice_weight_progress_ignores_compressed_transfer(monkeypatch):
    import huggingface_hub as hub

    def fetch(repo, filename, tqdm_class):
        assert repo == "decoder" and filename == "model.safetensors"
        with tqdm_class(total=90, desc="decoder: downloading bytes") as transfer:
            transfer.update(90)
        with tqdm_class(total=100, desc="decoder: reconstructing file") as bar:
            bar.update(50)
            bar.refresh()
            bar.update(50)

    monkeypatch.setitem(sys.modules, "velvet_tts.controls.search", SimpleNamespace(CODEC="decoder", MODEL="encoder"))
    monkeypatch.setattr(hub, "try_to_load_from_cache", lambda repo, file: "cached" if repo == "encoder" else None)
    monkeypatch.setattr(hub, "hf_hub_download", fetch)
    messages, progress = [], []
    model_download.prepare_voice_weights(messages.append, progress.append)
    assert progress[0] == -1 and progress[-1] == 100
    assert 50 in progress and progress == sorted(progress)
    assert "Voice decoder · 100%" in messages[-1]
