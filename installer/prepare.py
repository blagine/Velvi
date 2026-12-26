"""Cache verified speech weights and exercise Velvi before installing shortcuts."""

from pathlib import Path

from velvi.config import resolve_models_dir
from velvi.model_download import BASE, READER_MODELS, download


def prepare(url, target, digest, title, size):
    print("STEP " + title, flush=True)
    download(url, target, digest, size,
             lambda message: print("DETAIL", message, flush=True),
             lambda done, total, rate: print("BYTES", done, total, rate, flush=True))


def main():
    models = resolve_models_dir()
    for name, digest, title, size in READER_MODELS:
        prepare(BASE + name.as_posix(), models / name, digest, title, size)

    from velvi.__main__ import QApplication
    from velvi.tts_engine import VelvetEngine
    from velvi.ui.settings_dialog import SettingsDialog
    from velvi.config import ReaderSettings
    import torch
    import torchaudio

    name = Path(torchaudio.pipelines.WAV2VEC2_ASR_BASE_960H._path).name
    target = Path(torch.hub.get_dir()) / "checkpoints" / name
    prepare("https://download.pytorch.org/torchaudio/models/" + name, target,
             "488fd4f16de84438ffc945334278c1b9fb9b7159a806c1080b16111a958c945d",
             "Wav2Vec2  ·  Word timing", 377664473)

    print("STEP Testing the reader and audio", flush=True)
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
