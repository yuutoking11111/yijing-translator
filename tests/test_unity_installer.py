import configparser
import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from local_llm_translator.config import AppConfig
from local_llm_translator.installer import install_game
from local_llm_translator.installer import manifest
from local_llm_translator.installer.detector import PROTECTED_BINARY, detect_game
from local_llm_translator.installer.manifest import FileConflict, ManifestError, read_manifest, rollback
from local_llm_translator.installer.unity import unity_asset_plan

from conftest import write_pe

PLUGIN = "BepInEx/plugins/XUnity.AutoTranslator"
REDIRECTOR = "BepInEx/plugins/XUnity.ResourceRedirector"
CUSTOM = f"{PLUGIN}/Translators/CustomTranslate.dll"
INI = "BepInEx/config/AutoTranslatorConfig.ini"
COMPANION = "BepInEx/plugins/LLGT.UnityCompat/LLGT.UnityCompat.dll"
WORKSPACE = Path(__file__).resolve().parents[1]
BUNDLED_COMPANION = WORKSPACE / "src/local_llm_translator/adapters/unity_compat/LLGT.UnityCompat.dll"


def make_game(root: Path, runtime="mono", architecture="x64") -> Path:
    assembly = "Managed" if runtime == "mono" else "il2cpp_data"
    (root / "Title_Data" / assembly).mkdir(parents=True)
    write_pe(root / "Title.exe", 0x8664 if architecture == "x64" else 0x14C)
    return root


def put(root: Path, relative: str, payload: bytes) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return path


def make_pack(root: Path, *, runtime="mono", architecture="x64", layout="flat", marker=b"") -> Path:
    il2cpp = runtime == "il2cpp"
    folder = ("" if il2cpp else "mono_") + architecture
    package = root / folder if layout == "variants" else root
    write_pe(package / "winhttp.dll", 0x8664 if architecture == "x64" else 0x14C)
    put(package, "doorstop_config.ini", b"[General]\nenabled=true\n")
    entry = "BepInEx.Unity.IL2CPP" if il2cpp else "BepInEx.Preloader"
    bridge = "BepInEx-IL2CPP" if il2cpp else "BepInEx"
    for file in (
        f"BepInEx/core/{entry}.dll", f"{PLUGIN}/XUnity.AutoTranslator.Plugin.Core.dll",
        f"{PLUGIN}/XUnity.AutoTranslator.Plugin.{bridge}.dll",
        f"{REDIRECTOR}/XUnity.ResourceRedirector.dll",
        f"{REDIRECTOR}/XUnity.ResourceRedirector.{bridge}.dll", "dotnet/coreclr.dll",
    ):
        put(package, file, b"open fixture")
    put(package, CUSTOM, b"prefix" + marker + b"suffix")
    for file in (
        "RenpyThief.exe", "RenpyThiefLauncher.exe", "RenpyVoiceAgent.exe", "CLI.exe",
        "BepInEx/core/RenpyHookExt.dll", "BepInEx/core/Unknown.dll",
        f"{PLUGIN}/Translators/CLI.exe", f"{PLUGIN}/Translators/FullNET/Common.ExtProtocol.Executor.exe",
        f"{REDIRECTOR}/RPGMakerHook.dll", "dotnet/System.Unlisted.dll",
    ):
        put(package, file, b"must never be read")
    put(root, "NotoSansSC-UI.ttf", b"\0\1\0\0font")
    put(root, "NotoSansSC-OFL.txt", b"SIL Open Font License")
    put(root, "customfont/Unknown.ttf", b"\0\1\0\0font")
    put(root, "customfont/NotoSansSC-SDF.bundle", b"UnityFS\0bundle")
    put(root, "customfont/NotoSansSC-SDF.bundle.OFL.txt", b"SIL Open Font License")
    put(root, "customfont/Unity 2020", b"UnityFS\0unattributed")
    return root


@pytest.fixture
def managed_loader(data_dir):
    windir = os.environ.get("WINDIR")
    if not windir:
        pytest.skip("Windows .NET Framework csc is required to compile the loader fixtures")
    compiler = next((path for platform in ("Framework64", "Framework") if
                     (path := Path(windir) / "Microsoft.NET" / platform / "v4.0.30319/csc.exe").is_file()), None)
    if compiler is None:
        pytest.skip("Windows .NET Framework csc is missing")
    folder = data_dir / "loader-fixtures"
    folder.mkdir()

    def compile_fixture(output: str, source: str, *options: str) -> bytes:
        target = folder / output
        target.parent.mkdir(exist_ok=True)
        result = subprocess.run(
            [str(compiler), "/nologo", "/target:library", f"/out:{target}", *options,
             str(WORKSPACE / "unity_compat" / source)],
            cwd=folder, capture_output=True, timeout=30,
        )
        assert result.returncode == 0, result.stdout.decode(errors="replace") + result.stderr.decode(errors="replace")
        return target.read_bytes()

    return (
        compile_fixture("BepInEx.dll", "BepInEx.Reference.cs"),
        compile_fixture("0Harmony.dll", "tests/HarmonyFixture.cs"),
        compile_fixture("old/0Harmony.dll", "tests/HarmonyFixture.cs", "/define:HARMONY1"),
    )


@pytest.mark.parametrize("runtime,architecture,layout,mode,marker,expected", [
    ("mono", "x64", "variants", "auto", b"CustomTranslateV2", "v2"),
    ("mono", "x86", "flat", "auto", "CustomTranslateV2".encode("utf-16-le"), "v2"),
    ("il2cpp", "x64", "variants", "auto", b"", "get"),
    ("il2cpp", "x86", "variants", "v2", b"", "v2"),
    ("mono", "x64", "flat", "get", b"CustomTranslateV2", "get"),
])
def test_install_unity_exact_endpoint_font_whitelist_and_restore(
    data_dir, monkeypatch, runtime, architecture, layout, mode, marker, expected,
) -> None:
    game = make_game(data_dir / "game", runtime, architecture)
    assets = make_pack(data_dir / "assets", runtime=runtime, architecture=architecture, layout=layout, marker=marker)
    original_ini = b"\xef\xbb\xbf; keep me\r\n[General]\r\nExtra=left alone\r\n[Unrelated]\r\nFoo=50%\r\n"
    put(game, INI, original_ini)
    original_loader = write_pe(game / "winhttp.dll", 0x8664 if architecture == "x64" else 0x14C)
    original_loader.write_bytes(original_loader.read_bytes() + b"original loader bytes")
    expected_loader = original_loader.read_bytes()
    put(game, "BepInEx/Translation/zh-CN/Text/User.txt", b"manual")

    open_file = Path.open

    def guard(path, *args, **kwargs):
        if path.is_relative_to(assets):
            assert not PROTECTED_BINARY.fullmatch(path.name)
            assert path.name not in {"Unknown.dll", "Unknown.ttf", "System.Unlisted.dll", "Unity 2020"}
            assert not path.name.endswith(".exe")
        return open_file(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guard)
    summary = install_game(game, AppConfig(), profile="sample_1", asset_source_dir=assets, unity_mode=mode)
    assert summary.installed and summary.unity_mode == expected and summary.backed_up == 2
    current = detect_game(game)
    assert current.installation_status == "installed" and current.profile_id == "sample_1"
    ini = configparser.ConfigParser(interpolation=None)
    ini.read(game / INI, encoding="utf-8-sig")
    assert ini["Unrelated"]["Foo"] == "50%" and ini["General"]["Extra"] == "left alone"
    assert ini["Service"]["Endpoint"] == ("CustomTranslateV2" if expected == "v2" else "CustomTranslate")
    assert ini["Service"]["FallbackEndpoint"] == ""
    assert ini["General"]["Language"] == "zh-CN" and ini["General"]["FromLanguage"] == "auto"
    assert ini["Behaviour"]["EnableBatching"] == "True"
    assert ini["Behaviour"]["OverrideFont"] == "Microsoft YaHei"
    assert ini["Behaviour"]["FallbackFontTextMeshPro"] == r"customfont\NotoSansSC-SDF.bundle"
    assert ini["Files"]["OutputFile"] == r"Translation\{Lang}\Text\_LLGT_sample_1.txt"
    url = "http://127.0.0.1:8765/xunity/sample_1/" + expected
    if expected == "v2":
        assert dict(ini["CustomV2"]) == {
            "url": url, "contenttype": "application/json; charset=utf-8", "accept": "application/json",
            "fromfield": "from", "tofield": "to", "textsfield": "texts", "maxbatchsize": "8",
            "enableshortdelay": "True", "disablespamchecks": "True", "responsepath": "translations",
            "staticfields": "", "headers": "",
        }
    else:
        assert ini["Custom"]["Url"] == url
    assert (game / "dotnet/coreclr.dll").exists() == (runtime == "il2cpp")
    assert not (game / COMPANION).exists()  # These packages have no verified managed loader.
    assert (game / "NotoSansSC-UI.ttf").is_file()
    assert not (game / "customfont/Unity 2020").exists()
    assert not (game / "BepInEx/core/Unknown.dll").exists()
    assert sorted(p.name for p in game.rglob("*.exe")) == ["Title.exe"]
    assert (game / INI).read_bytes().startswith(b"\xef\xbb\xbf; keep me\r\n")
    assert b"\r\n" in (game / INI).read_bytes()
    generated = put(game, "BepInEx/Translation/zh-CN/Text/_LLGT_sample_1.txt", b"generated")
    rollback(game)
    assert not generated.exists() and (game / "BepInEx/Translation/zh-CN/Text/User.txt").read_bytes() == b"manual"
    assert not (game / "BepInEx/plugins").exists()
    assert (game / INI).read_bytes() == original_ini and original_loader.read_bytes() == expected_loader
    assert not (game / ".llgt_manifest.json").exists() and not (game / ".llgt_backup").exists()


@pytest.mark.parametrize("runtime,architecture,variant", [
    ("mono", "x64", "mono_x64"), ("mono", "x86", "mono_x86"),
    ("il2cpp", "x64", "x64"), ("il2cpp", "x86", "x86"),
])
def test_asset_pack_plan_is_read_only(data_dir, monkeypatch, runtime, architecture, variant) -> None:
    configured = os.environ.get("LLGT_UNITY_ASSET_DIR")
    pack = Path(configured).expanduser().resolve() if configured else None
    if pack is None or not (pack / variant / CUSTOM).is_file():
        pack = make_pack(data_dir / "assets", runtime=runtime, architecture=architecture, layout="variants",
                         marker="CustomTranslateV2".encode("utf-16-le"))
    game = detect_game(make_game(data_dir / "game", runtime, architecture))
    package = pack / variant
    root_before = {file.name: file.stat().st_mtime_ns for file in pack.iterdir()}
    open_file = Path.open

    def readonly(path, mode="r", *args, **kwargs):
        if path.is_relative_to(pack):
            assert mode in {"r", "rb"} and not PROTECTED_BINARY.fullmatch(path.name)
            assert path.suffix.lower() != ".exe"
        return open_file(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", readonly)
    selected, fallback = unity_asset_plan(pack, game)
    assert selected["winhttp.dll"] == package / "winhttp.dll"
    assert "CustomTranslateV2".encode("utf-16-le") in selected[CUSTOM].read_bytes()
    assert all(not path.is_symlink() for path in selected.values())
    assert all(
        not PROTECTED_BINARY.fullmatch(path.name) and path.suffix.lower() != ".exe"
        for path in selected.values()
    )
    assert ("dotnet/coreclr.dll" in selected) == (runtime == "il2cpp")
    if runtime == "il2cpp":
        assert selected["dotnet/coreclr.dll"] == package / "dotnet/coreclr.dll"
    if fallback is not None:
        assert fallback in selected
    assert {file.name: file.stat().st_mtime_ns for file in pack.iterdir()} == root_before


def test_reinstall_concurrently_keeps_first_snapshot_and_force_restores(data_dir) -> None:
    game = make_game(data_dir / "game")
    assets = make_pack(data_dir / "assets")
    ini = put(game, INI, b"[Unrelated]\nKeep=original\n")
    with ThreadPoolExecutor(max_workers=2) as workers:
        futures = [
            workers.submit(install_game, game, AppConfig(), asset_source_dir=assets, profile="title", unity_mode=mode)
            for mode in ("v2", "get")
        ]
        assert all(future.result().backed_up == 1 for future in futures)
    ini.write_bytes(b"[Unrelated]\nKeep=user-edit\n")
    with pytest.raises(FileConflict) as exception:
        rollback(game)
    assert exception.value.files == [INI]
    assert (game / "winhttp.dll").exists()
    summary = rollback(game, force=True)
    assert summary.restored == 1 and summary.removed > 0
    assert ini.read_bytes() == b"[Unrelated]\nKeep=original\n"
    assert rollback(game).removed == 0


def test_backup_tampering_blocks_even_forced_rollback(data_dir) -> None:
    game = make_game(data_dir / "game")
    ini = put(game, INI, b"[Unrelated]\nKeep=original\n")
    install_game(game, AppConfig(), asset_source_dir=make_pack(data_dir / "assets"))
    installed = ini.read_bytes()
    backup = next((game / ".llgt_backup").iterdir())
    backup.write_bytes(b"damaged")
    with pytest.raises(ManifestError, match="SHA-256"):
        rollback(game, force=True)
    assert installed == ini.read_bytes() and (game / "winhttp.dll").exists()


def test_interrupted_install_and_rollback_leave_previous_state(data_dir, monkeypatch) -> None:
    game = make_game(data_dir / "game")
    ini = put(game, INI, b"[Custom]\nUrl=original\n")
    assets = make_pack(data_dir / "assets")
    copy_atomic = manifest._copy_atomic
    failed = set()

    def fail_once(target, source, **kwargs):
        if target == ini and not failed:
            failed.add(target)
            raise OSError("injected file write failure")
        copy_atomic(target, source, **kwargs)

    monkeypatch.setattr(manifest, "_copy_atomic", fail_once)
    with pytest.raises(OSError, match="injected"):
        install_game(game, AppConfig(), asset_source_dir=assets)
    assert ini.read_bytes() == b"[Custom]\nUrl=original\n"
    assert not (game / "winhttp.dll").exists()
    assert not (game / ".llgt_backup").exists()
    install_game(game, AppConfig(), asset_source_dir=assets)
    installed = ini.read_bytes()
    failed.clear()
    with pytest.raises(OSError, match="injected"):
        rollback(game)
    assert ini.read_bytes() == installed and (game / "winhttp.dll").exists()
    assert read_manifest(game) is not None
    rollback(game)
    assert ini.read_bytes() == b"[Custom]\nUrl=original\n"


def test_reject_mismatched_loader_and_forged_manifest(data_dir) -> None:
    game = make_game(data_dir / "game")
    mismatched = make_pack(data_dir / "x86-assets", architecture="x86")
    with pytest.raises(ValueError, match="architecture"):
        install_game(game, AppConfig(), asset_source_dir=mismatched)
    assert not (game / "winhttp.dll").exists()
    install_game(game, AppConfig(), asset_source_dir=make_pack(data_dir / "correct-assets"))
    forbidden = put(game, "BepInEx/core/RenpyHook.dll", b"untouched")
    path = game / ".llgt_manifest.json"
    deployment = json.loads(path.read_bytes())
    deployment["files"]["BepInEx/core/RenpyHook.dll"] = deployment["files"]["winhttp.dll"]
    path.write_text(json.dumps(deployment), encoding="utf-8")
    with pytest.raises(ManifestError, match="outside the installation scope"):
        rollback(game, force=True)
    assert forbidden.read_bytes() == b"untouched"


@pytest.mark.parametrize("loader", ["bepinex", "reipatcher", "both"])
@pytest.mark.parametrize("v2", [True, False])
def test_existing_xunity_uses_its_endpoint_and_restores_ini(data_dir, loader, v2) -> None:
    game = make_game(data_dir / "game")
    existing_bep = loader in {"bepinex", "both"}
    reipatcher = loader != "bepinex"
    core = "XUnity.AutoTranslator.Plugin.Core.dll"
    if existing_bep:
        put(game, f"{PLUGIN}/{core}", b"bepinex core")
        put(game, CUSTOM, b"CustomTranslateV2" if v2 and not reipatcher else b"old")
    if reipatcher:
        put(game, f"Title_Data/Managed/{core}", b"managed core")
        put(game, "Title_Data/Managed/Translators/CustomTranslate.dll",
            "CustomTranslateV2".encode("utf-16-be") if v2 else b"old")
    config_path = "AutoTranslator/Config.ini" if reipatcher else INI
    untouched = (
        r"[Behaviour]\nOverrideFont = User Font\nOverrideFontTextMeshPro = custom\main\n"
        r"FallbackFontTextMeshPro = custom\fallback\nEnableBatching=False\n"
        r"[TextFrameworks]\nEnableTextMeshPro=False\n[Files]\nOutputFile=user-file"
    ).replace(r"\n", "\n")
    original = (f"[Service]\nEndpoint=Old\nFallbackEndpoint=Old\n{untouched}\n").encode("utf-16")
    ini = put(game, config_path, original)
    settings = AppConfig()
    settings.unity_assets.unity_asset_source_dir = data_dir / "missing-resource-directory"
    protocol = "v2" if v2 else "get"
    other = {path: path.read_bytes() for path in game.rglob("*") if path.is_file() and path != ini}
    for override_font in (False, True):
        result = install_game(game, settings, data_dir=data_dir, profile="existing", source_lang="en", target_lang="zh-TW",
                              gateway_port=12345, override_font=override_font,
                              asset_source_dir=settings.unity_assets.unity_asset_source_dir if override_font else None)
        assert (result.unity_mode, result.written, result.backed_up) == (protocol, 1, 1)
        recorded = read_manifest(game)
        assert recorded is not None and set(recorded.files) == {config_path}
        assert recorded.install.unity_loader_kind == ("reipatcher" if reipatcher else "bepinex")
        text = ini.read_text(encoding="utf-16")
        assert untouched in text
        config = configparser.ConfigParser(interpolation=None)
        config.read_string(text)
        assert config["Service"]["Endpoint"] == ("CustomTranslateV2" if v2 else "CustomTranslate")
        assert config["Service"]["FallbackEndpoint"] == ""
        assert dict(config["General"]) == {"language": "zh-TW", "fromlanguage": "en"}
        assert config["CustomV2" if v2 else "Custom"]["Url"] == f"http://127.0.0.1:12345/xunity/existing/{protocol}"
        assert not (game / "winhttp.dll").exists()
        assert (game / "BepInEx").exists() == existing_bep
        assert all(path.read_bytes() == content for path, content in other.items())
    assert rollback(game).restored == 1
    assert ini.read_bytes() == original and read_manifest(game) is None
    assert not (game / ".llgt_backup").exists()


def test_external_bepinex_can_fill_missing_endpoint_without_replacing_its_core(data_dir) -> None:
    game = make_game(data_dir / "game")
    core = put(game, f"{PLUGIN}/XUnity.AutoTranslator.Plugin.Core.dll", b"existing core")
    assets = make_pack(data_dir / "assets", marker=b"CustomTranslateV2")
    result = install_game(game, AppConfig(), asset_source_dir=assets)
    assert result.unity_mode == "v2" and (game / CUSTOM).is_file()
    assert core.read_bytes() == b"existing core" and not (game / "winhttp.dll").exists()
    rollback(game)
    assert core.read_bytes() == b"existing core" and not (game / CUSTOM).exists()


def test_reipatcher_without_custom_endpoint_never_deploys_bepinex(data_dir) -> None:
    game = make_game(data_dir / "game")
    (game / "ReiPatcher").mkdir()
    ini = put(game, "AutoTranslator/Config.ini", b"[Behaviour]\nOverrideFont=\n")
    assets = make_pack(data_dir / "assets")
    with pytest.raises(ValueError, match="CustomTranslate.dll"):
        install_game(game, AppConfig(), asset_source_dir=assets)
    assert ini.read_bytes() == b"[Behaviour]\nOverrideFont=\n"
    assert not (game / "BepInEx").exists() and not (game / "winhttp.dll").exists()
    put(game, "Title_Data/Managed/Translators/CustomTranslate.dll", b"old")
    assert install_game(game, AppConfig(), asset_source_dir=assets).unity_mode == "get"
    assert "OverrideFont=Microsoft YaHei" in ini.read_text(encoding="utf-8")
    assert rollback(game).restored == 1


def test_existing_tool_managed_bepinex_is_retained_when_managed_xunity_appears(data_dir) -> None:
    game = make_game(data_dir / "game")
    summary = install_game(game, AppConfig(), asset_source_dir=make_pack(data_dir / "assets"))
    old_manifest = json.loads(summary.manifest_path.read_bytes())
    del old_manifest["install"]["unity_loader_kind"]
    summary.manifest_path.write_text(json.dumps(old_manifest), encoding="utf-8")
    managed = put(game, "Title_Data/Managed/XUnity.AutoTranslator.Plugin.Core.dll", b"later installation")
    detection = detect_game(game)
    assert (detection.unity_loader_kind, detection.unity_adapter_kind) == ("both", "bepinex")
    install_game(game, AppConfig(), gateway_port=9050)
    assert "127.0.0.1:9050" in (game / INI).read_text(encoding="utf-8")
    assert not (game / "AutoTranslator").exists()
    rollback(game)
    assert managed.is_file() and not (game / "BepInEx").exists()


@pytest.mark.parametrize("loader,architecture,deploy_companion", [
    ("fresh", "x86", True), ("fresh", "x64", True),
    ("coexist", "x86", True), ("coexist", "x64", True),
    ("legacy-harmony", "x64", False), ("il2cpp", "x64", False), ("reipatcher", "x64", False),
])
def test_reveal_companion_deployment_gate_and_rollback(data_dir, managed_loader, loader, architecture,
                                                       deploy_companion) -> None:
    runtime = "il2cpp" if loader == "il2cpp" else "mono"
    game = make_game(data_dir / "game", runtime, architecture)
    existing_bepinex = loader in {"coexist", "legacy-harmony"}
    assets = None if existing_bepinex or loader == "reipatcher" else make_pack(
        data_dir / "assets", runtime=runtime, architecture=architecture,
    )
    core = game if assets is None else assets
    bepinex, harmony, old_harmony = managed_loader
    put(core, "BepInEx/core/BepInEx.dll", bepinex)
    put(core, "BepInEx/core/0Harmony.dll", old_harmony if loader == "legacy-harmony" else harmony)
    config_path = INI
    if existing_bepinex:
        put(game, f"{PLUGIN}/XUnity.AutoTranslator.Plugin.Core.dll", b"existing")
        put(game, CUSTOM, b"CustomTranslateV2")
    if loader == "reipatcher":
        config_path = "AutoTranslator/Config.ini"
        put(game, "Title_Data/Managed/XUnity.AutoTranslator.Plugin.Core.dll", b"managed")
        put(game, "Title_Data/Managed/Translators/CustomTranslate.dll", b"old")
    ini = put(game, config_path, b"[Behaviour]\nOverrideFont=Installed OS Font\n")

    install_game(game, AppConfig(), asset_source_dir=assets)
    assert (game / COMPANION).exists() == deploy_companion
    recorded = read_manifest(game)
    assert recorded is not None and (COMPANION in recorded.files) == deploy_companion
    if deploy_companion:
        assert (game / COMPANION).read_bytes() == BUNDLED_COMPANION.read_bytes()
        assert (game / COMPANION).parent.relative_to(game).as_posix() in recorded.directories
    rollback(game)
    assert not (game / COMPANION).parent.exists()
    assert ini.read_bytes() == b"[Behaviour]\nOverrideFont=Installed OS Font\n"
    if existing_bepinex:
        assert (game / "BepInEx/core/BepInEx.dll").read_bytes() == bepinex


def test_reveal_companion_update_restores_preexisting_file(data_dir, managed_loader) -> None:
    game = make_game(data_dir / "game")
    bepinex, harmony, _ = managed_loader
    put(game, "BepInEx/core/BepInEx.dll", bepinex)
    put(game, "BepInEx/core/0Harmony.dll", harmony)
    put(game, f"{PLUGIN}/XUnity.AutoTranslator.Plugin.Core.dll", b"existing")
    put(game, CUSTOM, b"CustomTranslateV2")
    dll = put(game, COMPANION, b"pre-existing version")
    for port in (8765, 9876):
        install_game(game, AppConfig(), gateway_port=port)
        assert dll.read_bytes() == BUNDLED_COMPANION.read_bytes()
    rollback(game)
    assert dll.read_bytes() == b"pre-existing version"


@pytest.mark.parametrize("override_value,expected", [
    ("customfont\\TMP Bundle", ""),
    ("absolute bundle", ""),
    ("Installed OS Font", "Installed OS Font"),
    ("font file.ttf", "font file.ttf"),
    ("..\\outside.bundle", "..\\outside.bundle"),
])
def test_coexistence_clears_only_local_asset_bundle_in_override_font(data_dir, override_value, expected) -> None:
    game = make_game(data_dir / "game")
    put(game, f"{PLUGIN}/XUnity.AutoTranslator.Plugin.Core.dll", b"existing")
    put(game, CUSTOM, b"CustomTranslateV2")
    bundle = put(game, "customfont/TMP Bundle", b"UnityFS\0bundle")
    put(game, "font file.ttf", b"\0\1\0\0not a bundle")
    put(data_dir, "outside.bundle", b"UnityFS\0outside the game")
    value = str(bundle) if override_value == "absolute bundle" else override_value
    original = (
        f"[Behaviour]\r\nOverrideFont = {value}\r\n"
        "OverrideFontTextMeshPro = customfont\\TMP Bundle\r\nFallbackFontTextMeshPro = other.ttf\r\n"
        "[Unrelated]\r\nOverrideFont=keep\r\n"
    ).encode("utf-16")
    ini_path = put(game, INI, original)
    install_game(game, AppConfig())
    ini = configparser.ConfigParser(interpolation=None)
    ini.read(ini_path, encoding="utf-16")
    assert ini["Behaviour"]["OverrideFont"] == expected
    assert ini["Behaviour"]["OverrideFontTextMeshPro"] == r"customfont\TMP Bundle"
    assert ini["Behaviour"]["FallbackFontTextMeshPro"] == "other.ttf"
    assert ini["Unrelated"]["OverrideFont"] == "keep"
    rollback(game)
    assert ini_path.read_bytes() == original
    assert bundle.read_bytes() == b"UnityFS\0bundle"


def test_bundle_only_override_repair_leaves_override_font_empty(data_dir) -> None:
    game = make_game(data_dir / "game")
    put(game, f"{PLUGIN}/XUnity.AutoTranslator.Plugin.Core.dll", b"existing")
    put(game, CUSTOM, b"CustomTranslateV2")
    put(game, "Bundle", b"UnityFS\0bundle")
    ini_path = put(game, INI, b"[Behaviour]\nOverrideFont=Bundle\n")
    install_game(game, AppConfig(), override_font=True)
    assert "OverrideFont=\n" in ini_path.read_text(encoding="utf-8")
