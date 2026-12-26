from importlib.metadata import distributions
from pathlib import Path

import pytest

from installer.check_runtime import check_packages, requirements
from installer import prepare


def test_local_models_are_copied_only_after_verification(tmp_path, monkeypatch):
    from hashlib import sha256

    repo = tmp_path / "Velvi"
    setup = repo / "build" / "setup-test"
    setup.mkdir(parents=True)
    for marker in ("launch_velvi.pyw", "pyproject.toml"):
        (repo / marker).touch()
    monkeypatch.setenv("VELVI_SETUP_DIR", str(setup))
    monkeypatch.delenv("VELVI_MODEL_SOURCE", raising=False)
    name = Path("tts_backbone/velvet_small.pt")
    sources = [p / name for p in prepare.model_sources()]
    assert sources[-1] == tmp_path / "velvet_models" / name
    target = tmp_path / "installed" / name
    digest = sha256(b"good").hexdigest()
    sources[0].parent.mkdir(parents=True)
    sources[0].write_bytes(b"fake")
    with pytest.raises(FileNotFoundError):
        prepare.prepare("", target, digest, "speech", 4, True, sources)
    assert not target.exists()
    sources[-1].parent.mkdir(parents=True)
    sources[-1].write_bytes(b"good")
    prepare.prepare("", target, digest, "speech", 4, True, sources)
    assert target.read_bytes() == b"good"
    assert not target.samefile(sources[-1])
    assert sources[0].read_bytes() == b"fake"
    target.write_bytes(b"user")
    with pytest.raises(ValueError, match="Existing file"):
        prepare.prepare("", target, digest, "speech", 4, True, sources)
    assert target.read_bytes() == b"user"
    assert sources[-1].read_bytes() == b"good"


def test_reader_lock_is_understood():
    pins = requirements((Path(__file__).parents[1] / "installer/windows.lock").read_text())
    assert len(pins) == 96
    assert pins["torch"][1].endswith("cpu-cp312-cp312-win_amd64.whl")


def test_check_packages(tmp_path):
    info = tmp_path / "some_name-1.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Name: Some_Name\nVersion: 1\n")
    (info / "RECORD").write_text("sample.py,,3\n")
    (info / "direct_url.json").write_text('{"url":"https://example.org/pinned.zip"}')
    installed = list(distributions(path=[str(tmp_path)]))
    module = tmp_path / "sample.py"
    module.write_bytes(b"abc")
    lock = "some-name==1"
    check_packages(lock, installed)
    check_packages("some-name @ https://example.org/pinned.zip", installed)
    for wrong in ("some-name==2", "some-name @ https://example.org/other.zip", lock + "\nmissing==1"):
        with pytest.raises(ValueError):
            check_packages(wrong, installed)
    with pytest.raises(ValueError, match="duplicate"):
        check_packages(lock, installed * 2)
    module.write_bytes(b"a")
    with pytest.raises(ValueError, match="Damaged"):
        check_packages(lock, installed)
    module.unlink()
    with pytest.raises(FileNotFoundError):
        check_packages(lock, installed)
