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

Use `./installer/build.ps1 -LocalTest` for local experiments. It writes to `build/setup-test` and leaves release binaries alone. Test data lives in `Velvi test` beside the executable. After a successful `--test`, run the same executable with `--test-cache` to check offline reuse. This mode checks package metadata, recorded file sizes and all three model hashes. It skips speech synthesis, shortcuts, registration and launch.

### How setup reuses files

- App files live in a folder named after the version and payload digest. Shortcuts change only after the speech, timing and Settings checks pass.
- Private runtimes are keyed by Python version and the normalized Windows lock. Existing 1.3.0 and 1.4.0 environments stay in place because Python stores absolute paths. Changes to pinned dependencies get a separate runtime. Keep the interpreter checks in `check_runtime.py` and the runtime key in `Setup.cs` in sync when changing Python.
- Velvi keeps the verified setup archive and a private uv cache under `setup-cache`. Completed packages can be reused across attempts. An interrupted individual package may need to download again.
- On a fresh install, Setup tries the user’s uv cache offline with the Windows lock and hash checks. It copies packages into its own environment. If the cache is incomplete, Setup falls back to its private cache and normal downloads. It never installs into a developer’s virtual environment.
- Setup can copy the two required reader models from `velvet_models` next to the installer, in the source checkout or beside it. For a different location, set `VELVI_MODEL_SOURCE` to the model directory. Setup verifies each copy against its pinned SHA-256. Voice recordings and settings are excluded.
- With standalone Python 3.12.13 in `build/runtime` and uv 0.11.32 on PATH, `-LocalTest` also produces `Velvi.local.zip` beside the test installer. Keep these together for offline development installs. The local executable checks the archive against its embedded digest. Release builds ignore this file. Distribute only the installer and its checksum.
- To test a fresh offline install, run the local executable with `--test-offline` in a fresh folder under `build`. Provide the timing model in `Velvi test/torch/hub/checkpoints` first. This mode disables uv and model downloads and runs the speech and Settings checks without registering the app.
- Partial model files stay beside their targets. A server that accepts byte ranges can resume the transfer. A full response restarts that file. Setup checks SHA-256 before promoting a download. When changing the timing model, update its pinned name, size and digest in `prepare.py` together.

To refresh the Windows package hashes after changing dependencies, review the overrides in `installer/windows.in` and run the following command.

```powershell
uv pip compile --no-header --no-annotate --python-version 3.12 --python-platform x86_64-pc-windows-msvc --overrides installer/windows.in --generate-hashes pyproject.toml installer/windows.in -o installer/windows.lock
```

## Pull Request Guidelines

- Keep changes focused and minimal.
- Never commit personal `.wav` voice files, `settings.json`, logs, or downloaded model weights.
- Include brief notes on how you tested your change (especially Windows apps tested if touching capture/hooks).
