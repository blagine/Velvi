# Velvi — One-Click Windows Installer
# Usage (standalone one-liner):
#   irm https://raw.githubusercontent.com/blagine/Velvi/main/install.ps1 | iex
# Or clone the repo and double-click install.bat

$ErrorActionPreference = "Stop"

Write-Host ""
Write-Host "  ==========================================" -ForegroundColor Cyan
Write-Host "   Velvi — Local 48 kHz TTS Reader Setup" -ForegroundColor Cyan
Write-Host "  ==========================================" -ForegroundColor Cyan
Write-Host ""

# 1. Ensure uv is installed
$uv = Get-Command uv -ErrorAction SilentlyContinue
if (-not $uv) {
    $uvFallback = Join-Path $env:USERPROFILE ".local\bin\uv.exe"
    if (Test-Path $uvFallback) {
        $uvPath = $uvFallback
    } else {
        Write-Host "[1/5] Installing uv package manager..." -ForegroundColor Yellow
        powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
        $uvPath = $uvFallback
        if (-not (Test-Path $uvPath)) {
            $uvPath = (Get-Command uv).Source
        }
    }
} else {
    $uvPath = $uv.Source
}
Write-Host "[1/5] Using uv: $uvPath" -ForegroundColor Green

# 2. Locate or clone Velvi source
$scriptDir = $PSScriptRoot
if ($scriptDir -and (Test-Path (Join-Path $scriptDir "pyproject.toml")) -and (Test-Path (Join-Path $scriptDir "velvi"))) {
    $installDir = $scriptDir
    Write-Host "[2/5] Installing in-place from: $installDir" -ForegroundColor Green
} else {
    $installDir = Join-Path $env:LOCALAPPDATA "Velvi\app"
    if (-not (Test-Path $installDir)) {
        Write-Host "[2/5] Cloning Velvi to $installDir..." -ForegroundColor Yellow
        if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
            throw "Git is required to clone Velvi. Install Git from https://git-scm.com/download/win or download the repo ZIP and run install.bat."
        }
        New-Item -ItemType Directory -Force -Path (Split-Path $installDir) | Out-Null
        git clone https://github.com/blagine/Velvi.git $installDir
    } else {
        Write-Host "[2/5] Updating existing Velvi checkout at $installDir..." -ForegroundColor Yellow
        git -C $installDir pull --ff-only
    }
}

# 3. Create isolated Python 3.12 virtual environment
$venvDir = Join-Path $installDir ".venv"
$venvPy = Join-Path $venvDir "Scripts\python.exe"
$venvPyw = Join-Path $venvDir "Scripts\pythonw.exe"
if (-not (Test-Path $venvPy)) {
    Write-Host "[3/5] Creating Python 3.12 environment..." -ForegroundColor Yellow
    & $uvPath venv --python 3.12 $venvDir
} else {
    Write-Host "[3/5] Reusing existing virtual environment." -ForegroundColor Green
}

# 4. Detect NVIDIA GPU and install optimized PyTorch + VelvetVoice + Velvi
$hasNvidia = $false
try {
    $smi = Get-Command nvidia-smi -ErrorAction SilentlyContinue
    if ($smi) {
        & nvidia-smi -L | Out-Null
        if ($LASTEXITCODE -eq 0) { $hasNvidia = $true }
    }
} catch {
    $hasNvidia = $false
}

if ($hasNvidia) {
    Write-Host "[4/5] NVIDIA GPU detected — installing CUDA-accelerated normalizer runtime..." -ForegroundColor Cyan
    & $uvPath pip install --python $venvPy torch torchaudio --index-url https://download.pytorch.org/whl/cu128
} else {
    Write-Host "[4/5] No NVIDIA GPU detected — installing lightweight CPU runtime..." -ForegroundColor Cyan
    & $uvPath pip install --python $venvPy torch torchaudio --index-url https://download.pytorch.org/whl/cpu
}

Write-Host "      Installing Velvi and dependencies..." -ForegroundColor Yellow
& $uvPath pip install --python $venvPy -e $installDir

# 5. Create Desktop shortcut & register Windows startup
$launcher = Join-Path $installDir "launch_velvi.pyw"
$desktop = [Environment]::GetFolderPath("Desktop")
$shortcutPath = Join-Path $desktop "Velvi.lnk"

$wsh = New-Object -ComObject WScript.Shell
$sc = $wsh.CreateShortcut($shortcutPath)
$sc.TargetPath = $venvPyw
$sc.Arguments = "`"$launcher`""
$sc.WorkingDirectory = $installDir
$sc.Description = "Velvi — On-demand local 48 kHz TTS reader"
$sc.Save()

$runKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
Set-ItemProperty -Path $runKey -Name "Velvi" -Value "`"$venvPyw`" `"$launcher`""

Write-Host "[5/5] Created Desktop shortcut and enabled Windows startup." -ForegroundColor Green
Write-Host ""
Write-Host "  Launching Velvi! (First run downloads ~490 MB of local VelvetVoice models.)" -ForegroundColor Cyan
Write-Host "  Controls:  F6 = Read selected text / Stop   |   F5 = Pause / Resume" -ForegroundColor White
Write-Host "  Settings:  Right-click the Velvi blue tray icon." -ForegroundColor White
Write-Host ""

Start-Process -FilePath $venvPyw -ArgumentList "`"$launcher`"" -WorkingDirectory $installDir
