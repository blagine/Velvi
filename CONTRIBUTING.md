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
   uv pip install --python .venv\Scripts\python.exe --no-deps --require-hashes -r installer/windows.lock
   uv pip install --python .venv\Scripts\python.exe --no-deps -e .
   uv pip install --python .venv\Scripts\python.exe pytest
   .\.venv\Scripts\python.exe -X utf8 -u -m installer.prepare
   ```
   The last command downloads and verifies the reader models, synthesizes a short sample, and checks Settings.

3. Run the app:
   ```powershell
   .\.venv\Scripts\pythonw.exe launch_velvi.pyw
   ```

## Running Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

The optional GPU integration test uses a local WAV file specified by `VELVI_TEST_VOICE`. Keep personal recordings, voice libraries and settings out of commits and release media. Use a built-in voice for demos.

## Windows installer

Build on x64 Windows with the .NET Framework compiler and PowerShell.

```powershell
.\installer\build.ps1
$test = Start-Process .\dist\VelviSetup.exe -ArgumentList '--test' -WindowStyle Hidden -PassThru -Wait
$test.ExitCode
Get-Content 'dist\Velvi test\setup.log' -Tail 12
```

Test mode runs the online installation under `dist\Velvi test`, including shortcuts, with isolated model caches. It skips the registry and app launch. A successful run returns 0. Check the progress screenshots and log before publishing `dist\VelviSetup.exe` and its SHA-256 file.

To refresh the Windows package hashes after changing dependencies, review the overrides in `installer/windows.in` and run the following command.

```powershell
uv pip compile --no-header --no-annotate --python-version 3.12 --python-platform x86_64-pc-windows-msvc --overrides installer/windows.in --generate-hashes pyproject.toml installer/windows.in -o installer/windows.lock
```

## Pull Request Guidelines

- Keep changes focused and minimal.
- Never commit personal `.wav` voice files, `settings.json`, logs, or downloaded model weights.
- Include brief notes on how you tested your change (especially Windows apps tested if touching capture/hooks).
