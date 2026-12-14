param(
    [string]$Compiler = "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe",
    [string]$Framework = "$env:WINDIR\Microsoft.NET\Framework\v2.0.50727",
    [string]$OutputDirectory = "$PSScriptRoot\..\src\local_llm_translator\adapters\unity_compat",
    [string]$BuildDirectory = "$PSScriptRoot\build"
)

$ErrorActionPreference = 'Stop'
$BuildDirectory = [IO.Path]::GetFullPath($BuildDirectory)
$OutputDirectory = [IO.Path]::GetFullPath($OutputDirectory)
$workspace = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..')).TrimEnd('\') + '\'
foreach ($directory in @($BuildDirectory, $OutputDirectory)) {
    $resolved = [IO.Path]::GetFullPath($directory).TrimEnd('\') + '\'
    if (!$resolved.StartsWith($workspace, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Build output must be inside the workspace: $directory"
    }
    [void](New-Item -ItemType Directory -Force -Path $resolved)
}
if (!(Test-Path -LiteralPath $Compiler -PathType Leaf)) {
    $Compiler = "$env:WINDIR\Microsoft.NET\Framework\v4.0.30319\csc.exe"
}
$compilerArgs = @('/nologo', '/noconfig', '/nostdlib+', '/langversion:5', '/target:library',
    '/platform:anycpu', '/optimize+', '/warnaserror+', "/reference:$Framework\mscorlib.dll")
$reference = Join-Path $BuildDirectory 'BepInEx.dll'
& $Compiler @compilerArgs "/out:$reference" "$PSScriptRoot\BepInEx.Reference.cs"
if ($LASTEXITCODE -ne 0) { throw 'BepInEx declarations failed to compile.' }
$sources = @(Get-ChildItem -LiteralPath "$PSScriptRoot\LLGT.UnityCompat" -Filter '*.cs' |
    Sort-Object Name | ForEach-Object FullName)
& $Compiler @compilerArgs "/reference:$reference" "/out:$OutputDirectory\LLGT.UnityCompat.dll" "/resource:$PSScriptRoot\LICENSE,LLGT.UnityCompat.LICENSE" @sources
if ($LASTEXITCODE -ne 0) { throw 'LLGT.UnityCompat failed to compile.' }
