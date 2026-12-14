param(
    [string]$Version = 'v0.2.0',
    [string]$PythonVersion = '3.13.17',
    [string]$OutDir = '',
    [switch]$SkipIcons,
    [switch]$KeepStaging
)

$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($OutDir)) {
    $OutDir = Join-Path $root 'dist\portable'
}
$OutDir = [System.IO.Path]::GetFullPath($OutDir)

$python = Join-Path $root '.venv\Scripts\python.exe'
if (!(Test-Path -LiteralPath $python -PathType Leaf)) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { $python = $cmd.Source }
}
if (!(Test-Path -LiteralPath $python -PathType Leaf)) {
    throw 'Python 3.13 is required to install wheels and archive the portable bundle.'
}

$tag = if ($Version.StartsWith('v')) { $Version } else { "v$Version" }
$bundleName = "yijing-$tag-windows-x64"
$cacheDir = Join-Path $OutDir 'cache'
$stageDir = Join-Path $OutDir $bundleName
$zipPath = Join-Path $OutDir "$bundleName.zip"

$pyParts = $PythonVersion.Split('.')
if ($pyParts.Length -lt 2) { throw "Invalid PythonVersion: $PythonVersion" }
$pyMajorMinor = "$($pyParts[0]).$($pyParts[1])"
$pyTag = "$($pyParts[0])$($pyParts[1])"

$embedName = "python-$PythonVersion-embed-amd64.zip"
$embedUrl = "https://www.python.org/ftp/python/$PythonVersion/$embedName"
$embedZip = Join-Path $cacheDir $embedName

New-Item -ItemType Directory -Force -Path $cacheDir | Out-Null

# 1. Build launcher executable using the repository icon assets.
$buildArgs = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $PSScriptRoot 'build.ps1'))
if ($SkipIcons) { $buildArgs += '-SkipIcons' }
& powershell @buildArgs
if ($LASTEXITCODE -ne 0) { throw "Launcher build failed (exit $LASTEXITCODE)." }

$exeName = "{0}{1}.exe" -f [char]0x8BD1, [char]0x5883
$batName = "{0}{1}-{2}{3}{4}{5}.bat" -f [char]0x8BD1, [char]0x5883, [char]0x8C03, [char]0x8BD5, [char]0x542F, [char]0x52A8
$exePath = Join-Path $root $exeName
$batPath = Join-Path $root $batName

# 2. Download official Python embeddable runtime (cached across local runs).
if (!(Test-Path -LiteralPath $embedZip -PathType Leaf)) {
    Write-Host "Downloading $embedUrl ..."
    $tmpEmbed = "$embedZip.part"
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest -Uri $embedUrl -OutFile $tmpEmbed -UseBasicParsing
        Move-Item -LiteralPath $tmpEmbed -Destination $embedZip -Force
    } finally {
        if (Test-Path -LiteralPath $tmpEmbed) { Remove-Item -LiteralPath $tmpEmbed -Force -ErrorAction SilentlyContinue }
    }
}

# 3. Prepare clean staging directory.
if (Test-Path -LiteralPath $stageDir) {
    Remove-Item -LiteralPath $stageDir -Recurse -Force
}
$runtimeDir = Join-Path $stageDir 'runtime'
$sitePackages = Join-Path $runtimeDir 'Lib\site-packages'
New-Item -ItemType Directory -Force -Path $sitePackages | Out-Null

Write-Host "Extracting $embedName into runtime/ ..."
Expand-Archive -LiteralPath $embedZip -DestinationPath $runtimeDir -Force

# Enable site-packages and relative ../src inside embedded Python's isolated path file.
$pthPath = Join-Path $runtimeDir "python$pyTag._pth"
$pthLines = @(
    "python$pyTag.zip",
    ".",
    "Lib\site-packages",
    "..\src",
    "import site"
)
[System.IO.File]::WriteAllLines($pthPath, $pthLines, (New-Object System.Text.UTF8Encoding($false)))

# 4. Install pure binary wheels for Windows x64 Python 3.13 into runtime/Lib/site-packages.
Write-Host "Installing runtime dependencies into portable runtime ..."
& $python -m pip install --no-input --no-compile --upgrade `
    --platform win_amd64 --python-version $pyMajorMinor --implementation cp --only-binary=:all: `
    --target $sitePackages `
    fastapi "uvicorn[standard]" httpx "pydantic>=2.11" "PySide6>=6.8"
if ($LASTEXITCODE -ne 0) { throw "pip install into portable runtime failed (exit $LASTEXITCODE)." }

# 5. Copy clean application sources and root files.
$copyScript = @'
import shutil, sys
from pathlib import Path

src_root = Path(sys.argv[1])
dst_root = Path(sys.argv[2])

def ignore(_dir, names):
    return [n for n in names if n == "__pycache__" or n.endswith((".pyc", ".pyo"))]

shutil.copytree(src_root / "src" / "local_llm_translator", dst_root / "src" / "local_llm_translator", ignore=ignore)
'@
$copyScript | & $python - $root $stageDir
if ($LASTEXITCODE -ne 0) { throw "Copying application sources failed (exit $LASTEXITCODE)." }

Copy-Item -LiteralPath $exePath -Destination (Join-Path $stageDir $exeName) -Force
if (Test-Path -LiteralPath $batPath -PathType Leaf) {
    Copy-Item -LiteralPath $batPath -Destination (Join-Path $stageDir $batName) -Force
}
Copy-Item -LiteralPath (Join-Path $root 'README.md') -Destination (Join-Path $stageDir 'README.md') -Force
Copy-Item -LiteralPath (Join-Path $root 'LICENSE') -Destination (Join-Path $stageDir 'LICENSE') -Force

# 6. Smoke-test the isolated embedded runtime before archiving.
Write-Host "Running portable runtime smoke test ..."
$runtimePython = Join-Path $runtimeDir 'python.exe'
$smokeScript = @'
import asyncio, os, sys
from pathlib import Path
import httpx

import local_llm_translator
from local_llm_translator.api.app import create_app
from local_llm_translator.config import resolve_data_dir
from local_llm_translator.desktop.app import create_application
from local_llm_translator.desktop.branding import APP_NAME, load_app_icon
from PySide6.QtWebEngineWidgets import QWebEngineView

expected_root = Path(sys.argv[1]).resolve()
data_dir = resolve_data_dir(None)
assert data_dir == (expected_root / "data").resolve(), (data_dir, expected_root)
assert sys.flags.no_user_site == 1, "Embedded runtime should isolate user site-packages"
for entry in sys.path:
    if entry:
        assert Path(entry).resolve().is_relative_to(expected_root), f"Unexpected host sys.path entry: {entry}"

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = "--disable-gpu"
app = create_application(classic=False)
assert app.applicationName() == APP_NAME
icon = load_app_icon()
assert not icon.isNull() and len(icon.availableSizes()) == 7
_view = QWebEngineView()

async def check_api():
    transport = httpx.ASGITransport(app=create_app(expected_root / ".smoke-data"))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/healthz")).status_code == 200
        assert (await client.get("/")).status_code == 200
        assert (await client.get("/ui/logo.png")).status_code == 200

asyncio.run(check_api())
print("PORTABLE SMOKE TEST OK:", local_llm_translator.__version__, data_dir)
'@
$env:PYTHONHOME = ''
$env:PYTHONPATH = ''
$env:PYTHONNOUSERSITE = '1'
$smokeScript | & $runtimePython -s - $stageDir
if ($LASTEXITCODE -ne 0) { throw "Portable runtime smoke test failed (exit $LASTEXITCODE)." }
Remove-Item -LiteralPath (Join-Path $stageDir '.smoke-data') -Recurse -Force -ErrorAction SilentlyContinue

# 7. Archive with UTF-8 filenames via Python zipfile (immune to Windows locale codepage issues).
Write-Host "Packing $zipPath ..."
if (Test-Path -LiteralPath $zipPath) { Remove-Item -LiteralPath $zipPath -Force }
$zipScript = @'
import sys, zipfile
from pathlib import Path

stage = Path(sys.argv[1])
archive = Path(sys.argv[2])
base = stage.parent

with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
    for item in sorted(stage.rglob("*")):
        if item.is_file():
            rel = item.relative_to(base).as_posix()
            zf.write(item, rel)
print(f"ZIP READY: {archive} ({archive.stat().st_size / (1024 * 1024):.1f} MB)")
'@
$zipScript | & $python - $stageDir $zipPath
if ($LASTEXITCODE -ne 0) { throw "Archive creation failed (exit $LASTEXITCODE)." }

if (-not $KeepStaging) {
    Remove-Item -LiteralPath $stageDir -Recurse -Force
}

Write-Output $zipPath
