import os
import shutil
import subprocess

import pytest


@pytest.mark.parametrize("architecture,assembly", [
    ("x64", "Assembly-CSharp"),
    ("x86", "Elringus.Naninovel.Runtime"),
])
def test_compiled_reveal_hooks_in_framework_clr(data_dir, pytestconfig, architecture, assembly):
    powershell = shutil.which("powershell.exe")
    if os.name != "nt" or not powershell:
        pytest.skip("The C# fixture requires Windows PowerShell and .NET Framework")
    root = pytestconfig.rootpath
    harmony = os.getenv("LLGT_TEST_HARMONY_DIR")
    options = ["-HarmonyDirectory", harmony] if harmony else []
    result = subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(root / "unity_compat/verify.ps1"),
         "-Architecture", architecture, "-FixtureAssembly", assembly, "-BuildDirectory", str(data_dir), *options],
        cwd=root, capture_output=True, text=True, errors="replace", timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Empty startup completed without Unity assemblies." in result.stdout
    bitness = 32 if architecture == "x86" else 64
    assert f"32 reveal cases passed in a {bitness}-bit CLR." in result.stdout
    assert "Naninovel reveal reconciliation (" not in result.stdout
