"""Offline coverage of the same model downloader used by setup and Settings."""

import hashlib
from io import BytesIO
import sys
from types import SimpleNamespace
from urllib.error import HTTPError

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
        model_download.download("unused", target, "invalid", 3, lambda msg: None, lambda *args: None)
    assert not list(tmp_path.iterdir())


def response(data, content_range=None):
    stream = BytesIO(data)
    stream.status = 206 if content_range else 200
    stream.headers = {"Content-Range": content_range}
    return stream


@pytest.fixture
def transfer(tmp_path, monkeypatch):
    monkeypatch.setattr(model_download.time, "sleep", lambda _: None)
    target = tmp_path / "speech.pt"
    partial = tmp_path / "speech.pt.velvi-part"
    progress = []

    def run(fetch):
        monkeypatch.setattr(model_download, "urlopen", fetch)
        model_download.download("https://example.org/test", target, hashlib.sha256(b"abcdef").hexdigest(),
                                6, lambda _: None, lambda *data: progress.append(data))
    return target, partial, progress, run


def test_resume_on_another_launch_after_network_failure(transfer):
    target, partial, progress, run = transfer

    def interrupt(request, timeout):
        if isinstance(request, str):
            return response(b"abc")
        raise TimeoutError()

    with pytest.raises(TimeoutError):
        run(interrupt)
    assert partial.read_bytes() == b"abc" and not target.exists()

    def resume(request, timeout):
        assert request.get_header("Range") == "bytes=3-"
        return response(b"def", "bytes 3-5/6")

    run(resume)
    assert target.read_bytes() == b"abcdef" and not partial.exists()
    assert progress[-1][:2] == (6, 6)


@pytest.mark.parametrize("case", ["ignored", "invalid", "unsatisfiable", "corrupt", "oversized"])
def test_bad_resume_can_recover_with_full_download(transfer, case):
    target, partial, progress, run = transfer
    partial.write_bytes(b"abcdefg" if case == "oversized" else b"abc")

    def fetch(request, timeout):
        if isinstance(request, str) or case == "ignored":
            return response(b"abcdef")
        if case == "unsatisfiable":
            raise HTTPError(request.full_url, 416, "range", {}, None)
        if case == "invalid":
            return response(b"cdef", "bytes 2-5/6")
        return response(b"bad", "bytes 3-5/6")

    run(fetch)
    assert target.read_bytes() == b"abcdef" and not partial.exists()
    assert sum(done == 6 for done, _, _ in progress) == 1


def test_complete_partial_is_verified_offline(transfer):
    target, partial, _, run = transfer
    partial.write_bytes(b"abcdef")
    run(lambda *a, **k: pytest.fail("shouldn't connect"))
    assert target.read_bytes() == b"abcdef" and not partial.exists()


def test_existing_different_model_is_preserved(transfer):
    target, _, _, run = transfer
    target.write_bytes(b"private")
    with pytest.raises(ValueError, match="Existing file"):
        run(lambda *a, **k: pytest.fail("shouldn't connect"))
    assert target.read_bytes() == b"private"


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
