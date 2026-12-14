param(
    [string]$HarmonyDirectory,
    [ValidateSet('x86', 'x64')][string]$Architecture = 'x64',
    [ValidateSet('Assembly-CSharp', 'Elringus.Naninovel.Runtime')][string]$FixtureAssembly = 'Assembly-CSharp',
    [string]$BuildDirectory = "$PSScriptRoot\build\verification"
)

$ErrorActionPreference = 'Stop'
$compiler = "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (!(Test-Path -LiteralPath $compiler -PathType Leaf)) {
    $compiler = "$env:WINDIR\Microsoft.NET\Framework\v4.0.30319\csc.exe"
}
$BuildDirectory = [IO.Path]::GetFullPath($BuildDirectory)
$workspace = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..')).TrimEnd('\') + '\'
if (!($BuildDirectory + '\').StartsWith($workspace, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Verification output must be inside the workspace.'
}
[void](New-Item -ItemType Directory -Path $BuildDirectory -Force)

function Invoke-Compiler {
    & $compiler /nologo /langversion:5 /warnaserror+ @args
    if ($LASTEXITCODE -ne 0) { throw 'Verification fixture failed to compile.' }
}

$bundle = Join-Path $workspace 'src\local_llm_translator\adapters\unity_compat\LLGT.UnityCompat.dll'
Copy-Item -LiteralPath $bundle -Destination $BuildDirectory -Force
Push-Location -LiteralPath $BuildDirectory
try {
    Invoke-Compiler /target:library /out:BepInEx.dll "$PSScriptRoot\BepInEx.Reference.cs"
    $dispatch = @()
    if ($HarmonyDirectory) {
        foreach ($file in @('0Harmony.dll', 'Mono.Cecil.dll', 'Mono.Cecil.Rocks.dll',
            'MonoMod.Utils.dll', 'MonoMod.RuntimeDetour.dll')) {
            $source = Join-Path $HarmonyDirectory $file
            if (Test-Path -LiteralPath $source -PathType Leaf) {
                Copy-Item -LiteralPath $source -Destination . -Force
            }
        }
        if (!(Test-Path -LiteralPath (Join-Path $HarmonyDirectory '0Harmony.dll') -PathType Leaf)) {
            throw 'The selected Harmony directory does not contain 0Harmony.dll.'
        }
    } else {
        Invoke-Compiler /target:library /out:0Harmony.dll "$PSScriptRoot\tests\HarmonyFixture.cs"
        $dispatch = @('/define:DISPATCH', '/reference:0Harmony.dll')
    }
    Invoke-Compiler /target:library "/out:$FixtureAssembly.dll" @dispatch "$PSScriptRoot\tests\PrinterFixture.cs"
    Invoke-Compiler /target:exe "/platform:$Architecture" /out:Verify.exe "/reference:$FixtureAssembly.dll" /reference:LLGT.UnityCompat.dll /reference:BepInEx.dll "$PSScriptRoot\tests\Program.cs"
    & .\Verify.exe empty
    if ($LASTEXITCODE -ne 0) { throw 'The empty-startup check failed.' }
    & .\Verify.exe "$FixtureAssembly.dll"
    if ($LASTEXITCODE -ne 0) { throw 'The reveal reconciliation check failed.' }
} finally {
    Pop-Location
}
