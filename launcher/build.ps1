param(
    [switch]$SkipIcons
)

$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
if (!(Test-Path -LiteralPath $python -PathType Leaf)) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { $python = $cmd.Source }
}
$source = Join-Path $PSScriptRoot 'yijing_icon_source.jpg'
$icon = Join-Path $root 'src\local_llm_translator\desktop\app_icon.ico'
$compiler = 'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe'
# Unicode code points also work when Windows PowerShell 5 reads this script as ANSI.
$launcher = Join-Path $root ("{0}{1}.exe" -f [char]0x8BD1, [char]0x5883)

if (-not $SkipIcons -and (Test-Path -LiteralPath $source -PathType Leaf) -and (Test-Path -LiteralPath $python -PathType Leaf)) {
    & $python (Join-Path $PSScriptRoot 'build_icons.py')
    if ($LASTEXITCODE -ne 0) { throw "Icon generation failed (exit $LASTEXITCODE)." }
}

if (!(Test-Path -LiteralPath $icon -PathType Leaf)) {
    throw "Launcher icon is missing. Restore yijing_icon_source.jpg and run the build again."
}

& $compiler /nologo /langversion:5 /codepage:65001 /target:winexe /platform:anycpu /optimize+ /warnaserror+ `
    /reference:System.Windows.Forms.dll "/win32icon:$icon" "/out:$launcher" (Join-Path $PSScriptRoot 'YijingLauncher.cs')
if ($LASTEXITCODE -ne 0) { throw "Launcher compilation failed (exit $LASTEXITCODE)." }

Write-Output $launcher
