# Naninovel reveal compatibility

`LLGT.UnityCompat.dll` synchronizes Naninovel's reveal progress, shader rectangles, and visible continue indicator when a translation replaces text. It binds the UGUI and TMP printer types by their runtime signatures and discovers them regardless of the managed assembly that supplies them. An unfamiliar printer API skips registration and logs the binding failure once. Startup without Naninovel installs no gameplay hooks.

Build from the workspace with Windows PowerShell and the .NET Framework C# compiler. The build uses the .NET 2.0 reference surface available with Windows' .NET Framework 3.5 feature. `BepInEx.Reference.cs` declares the BepInEx API used at compile time. Its output stays under the ignored build directory. The MIT notice is embedded in the shipped DLL.

~~~powershell
powershell -NoProfile -ExecutionPolicy Bypass -File unity_compat/build.ps1
~~~

The installer checks managed assembly metadata before deploying the companion with BepInEx 5.4+ and Harmony 2 on Mono. The installer manifest owns the deployment and restores any preexisting file on rollback.

Run the compiled DLL against the CLR fixture from the workspace. The second command uses real Harmony detours with the supplied read-only loader dependencies. Both verification modes use synthetic Unity and Naninovel components.

~~~powershell
powershell -NoProfile -ExecutionPolicy Bypass -File unity_compat/verify.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File unity_compat/verify.ps1 -Architecture x86 -FixtureAssembly Elringus.Naninovel.Runtime -HarmonyDirectory 'C:\path\to\BepInEx\core'
~~~

Packaging and deployment tests run with `python -m pytest tests/test_unity_installer.py tests/test_unity_compat.py`. Set `LLGT_TEST_HARMONY_DIR` to run the CLR tests with a real Harmony 2 or HarmonyX distribution.
