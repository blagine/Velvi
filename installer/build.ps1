# Build from the working tree (including new Python modules). No app data is packaged.
$ErrorActionPreference = 'Stop'
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    $csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
    New-Item -ItemType Directory -Path build,dist -Force | Out-Null
    Add-Type -AssemblyName System.IO.Compression.FileSystem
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
        foreach ($item in @('launch_velvi.pyw','LICENSE','installer\windows.lock','installer\prepare.py')) {
            $file = Get-Item $item
            [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $file.FullName, $file.Name) | Out-Null
        }
    } finally {
        $zip.Dispose()
        $stream.Dispose()
    }
    & $csc /nologo /target:winexe /platform:x64 /optimize+ /codepage:65001 /out:dist\VelviSetup.exe /win32icon:assets\velvi.ico /win32manifest:installer\setup.manifest /resource:build\payload.zip,payload.zip /r:System.IO.Compression.dll /r:System.IO.Compression.FileSystem.dll /r:System.Windows.Forms.dll /r:System.Drawing.dll /r:Microsoft.CSharp.dll installer\Setup.cs
    if ($LASTEXITCODE -ne 0) { throw 'Setup compilation failed.' }
    $digest = (Get-FileHash dist\VelviSetup.exe -Algorithm SHA256).Hash.ToLowerInvariant()
    "$digest  VelviSetup.exe" | Set-Content dist\VelviSetup.exe.sha256 -Encoding ascii
    Get-Item dist\VelviSetup.exe
} finally {
    Pop-Location
}
