# Build from the working tree (including new Python modules). No app data is packaged.
param([switch]$LocalTest)
$ErrorActionPreference = 'Stop'
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    $csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
    $output = if ($LocalTest) { 'build\setup-test' } else { 'dist' }
    New-Item -ItemType Directory -Path build,$output -Force | Out-Null
    Add-Type -AssemblyName System.IO.Compression,System.IO.Compression.FileSystem
    $stream = [System.IO.File]::Create((Join-Path $PWD 'build\payload.zip'))
    $zip = [System.IO.Compression.ZipArchive]::new($stream, [System.IO.Compression.ZipArchiveMode]::Create)
    try {
        $modules = Get-ChildItem -Path velvi,velvi\ui -File -Filter '*.py'
        foreach ($file in $modules) {
            $name = $file.FullName.Substring($PWD.Path.Length + 1).Replace('\','/')
            [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $file.FullName, $name) | Out-Null
        }
        foreach ($cue in @('velvi/sounds/start.wav','velvi/sounds/stop.wav')) {
            $file = Get-Item -LiteralPath $cue
            [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $file.FullName, $cue) | Out-Null
        }
        foreach ($item in @('launch_velvi.pyw','LICENSE','installer\windows.lock','installer\prepare.py','installer\check_runtime.py')) {
            $file = Get-Item $item
            [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $file.FullName, $file.Name) | Out-Null
        }
    } finally {
        $zip.Dispose()
        $stream.Dispose()
    }
    # A local build can reuse the developer's standalone interpreter and uv.
    # Only the digest goes into the test installer. Release builds omit both.
    $extra = @()
    $python = 'build\runtime\cpython-3.12.13-windows-x86_64-none'
    if ($LocalTest -and (Test-Path "$python\python.exe")) {
        $uv = Get-Command uv.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($uv -and (& $uv.Source --version) -like 'uv 0.11.32 *') {
            $tools = Join-Path $PWD "$output\Velvi.local.zip"
            $file = [IO.File]::Create($tools)
            $zip = [IO.Compression.ZipArchive]::new($file, [IO.Compression.ZipArchiveMode]::Create)
            try {
                $fast = [IO.Compression.CompressionLevel]::Fastest
                [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $uv.Source, 'uv.exe', $fast) | Out-Null
                $base = (Resolve-Path $python).Path
                foreach ($item in [IO.Directory]::EnumerateFiles($base, '*', [IO.SearchOption]::AllDirectories)) {
                    if ($item.EndsWith('.pyc')) { continue }
                    $name = 'python/' + $item.Substring($base.LastIndexOf('\') + 1).Replace('\','/')
                    [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $item, $name, $fast) | Out-Null
                }
            } finally {
                $zip.Dispose()
                $file.Dispose()
            }
            (Get-FileHash $tools).Hash | Set-Content "$output\tools.sha256" -Encoding ascii
            $extra += "/resource:$output\tools.sha256,tools.sha256"
        }
    }
    & $csc /nologo /target:winexe /platform:x64 /optimize+ /codepage:65001 /out:$output\VelviSetup.exe /win32icon:assets\velvi.ico /win32manifest:installer\setup.manifest /resource:build\payload.zip,payload.zip @extra /r:System.IO.Compression.dll /r:System.IO.Compression.FileSystem.dll /r:System.Windows.Forms.dll /r:System.Drawing.dll /r:Microsoft.CSharp.dll installer\Setup.cs
    if ($LASTEXITCODE -ne 0) { throw 'Setup compilation failed.' }
    $digest = (Get-FileHash "$output\VelviSetup.exe" -Algorithm SHA256).Hash.ToLowerInvariant()
    "$digest  VelviSetup.exe" | Set-Content "$output\VelviSetup.exe.sha256" -Encoding ascii
    Get-Item "$output\VelviSetup.exe"
} finally {
    Pop-Location
}
