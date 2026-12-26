# Contributing to Velvi

Thanks for helping make **Velvi** better!

## Local Setup

1. Clone the repository:
   ```powershell
   git clone https://github.com/blagine/Velvi.git
   cd Velvi
   ```
2. Install into a Python 3.12 virtual environment using [`uv`](https://github.com/astral-sh/uv):
   ```powershell
   uv venv --python 3.12 .venv
   uv pip install --python .venv\Scripts\python.exe -e . pytest
   ```
   *(For NVIDIA GPU normalization on Windows, install CUDA PyTorch before `-e .`: `uv pip install --python .venv\Scripts\python.exe torch torchaudio --index-url https://download.pytorch.org/whl/cu128`.)*

3. Run the app:
   ```powershell
   .\.venv\Scripts\pythonw.exe launch_velvi.pyw
   ```

## Running Tests

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_velvi.py -v
```

## Pull Request Guidelines

- Keep changes focused and minimal.
- Never commit personal `.wav` voice files, `settings.json`, logs, or downloaded model weights.
- Include brief notes on how you tested your change (especially Windows apps tested if touching capture/hooks).
