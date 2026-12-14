import json
import re
from pathlib import Path

import pytest

from local_llm_translator.cli import main
from local_llm_translator.config import AppConfig, ConfigStore
from local_llm_translator.installer.detector import detect_game, pe_architecture, safe_profile

from conftest import write_pe


@pytest.mark.parametrize("machine,architecture", [(0x14C, "x86"), (0x8664, "x64")])
@pytest.mark.parametrize("runtime", ["mono", "il2cpp_directory", "il2cpp_dll"])
def test_unity_uses_game_data_and_pe_machine(data_dir: Path, machine, architecture, runtime) -> None:
    root = data_dir / "A Game"
    executable = write_pe(root / "A Game.exe", machine)
    write_pe(root / "UnityCrashHandler64.exe", 0x14C)
    write_pe(root / "AAASetup.exe", 0x14C)
    data = root / "A Game_Data"
    (data / "Managed").mkdir(parents=True)
    if runtime == "il2cpp_directory":
        (data / "il2cpp_data").mkdir()
    if runtime == "il2cpp_dll":
        (root / "GameAssembly.dll").touch()
    for source in (root, executable):
        result = detect_game(source)
        assert result.engine == "unity"
        assert result.engine_type == f"unity_{runtime.split('_')[0]}_{architecture}"
        assert result.architecture == architecture
        assert result.game_root == root and result.unity_data_dir == data
        assert result.executable == executable and result.profile_id == "a-game"
        assert result.installation_status == "not_installed"
    (root / "BepInEx").mkdir()
    assert detect_game(root).installation_status == "external"


@pytest.mark.parametrize("marker,expected", [
    ("lib/py3-windows", "renpy_8"), ("lib/py2-windows", "renpy_7"), ("renpy", "renpy_unknown"),
    ("game/sub/script.rpyc", "renpy_unknown"), ("game/archive.rpa", "renpy_unknown"),
])
def test_renpy_markers_and_safe_unicode_profile(data_dir, marker, expected) -> None:
    root = data_dir / "\u6d4b\u8bd5\u6e38\u620f"
    (root / "game").mkdir(parents=True)
    resource = root / marker
    if resource.suffix:
        resource.parent.mkdir(parents=True, exist_ok=True)
        resource.touch()
    else:
        resource.mkdir(parents=True)
    result = detect_game(root)
    assert result.engine_type == expected
    assert result.profile_id == safe_profile(root.name)
    assert re.fullmatch(r"game-[a-f0-9]{10}", result.profile_id)
    assert result.profile_id != safe_profile(root.name + "2")


@pytest.mark.parametrize("version,scripts,folder", [
    ("py2", (".sh",), "RenPy 7 Bundle"),
    ("py3", (".py", ".sh"), "Sample Story"),
])
def test_renpy_prefers_launcher_with_sibling_script(data_dir: Path, version: str, scripts: tuple[str, ...], folder: str) -> None:
    root = data_dir / folder
    (root / "game").mkdir(parents=True)
    (root / f"lib/{version}-windows").mkdir(parents=True)
    game = write_pe(root / "Sample-Story.exe", 0x8664)
    helper = write_pe(root / "HelperLauncher.exe", 0x14C)
    for suffix in scripts:
        game.with_suffix(suffix).touch()
    result = detect_game(root)
    assert result.executable == game and result.architecture == "x64"
    assert detect_game(helper).executable == helper


def test_renpy_matches_normalized_folder_when_scripts_are_absent(data_dir: Path) -> None:
    root = data_dir / "Sample Story"
    (root / "game").mkdir(parents=True)
    (root / "renpy").mkdir()
    game = write_pe(root / "Sample-Story.exe", 0x8664)
    helper = write_pe(root / "Helper.exe", 0x14C)
    assert detect_game(root).executable == game

    game.with_suffix(".py").touch()
    helper.with_suffix(".sh").touch()
    assert detect_game(root).executable is None


def test_unsupported_pe_and_protected_names(data_dir, monkeypatch) -> None:
    arm = write_pe(data_dir / "Example.exe", 0xAA64)
    (data_dir / "Example_Data/Managed").mkdir(parents=True)
    protected = data_dir / "RenpyThiefLauncher.exe"
    protected.touch()
    open_file = Path.open

    def guarded(path, *args, **kwargs):
        assert path != protected
        return open_file(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded)
    assert pe_architecture(arm) is None
    assert pe_architecture(protected) is None
    assert detect_game(data_dir).engine_type == "unity_mono_unknown"
    with pytest.raises(ValueError, match="outside the supported"):
        detect_game(protected)
    other = protected.with_suffix(".txt")
    other.touch()
    with pytest.raises(ValueError, match="directory or an .exe"):
        detect_game(other)


def test_invalid_manifest_status_and_cli_detect(renpy_game, capsys) -> None:
    (renpy_game / ".llgt_manifest.json").write_text("{}", encoding="utf-8")
    assert main(["detect", str(renpy_game / "Story.exe")]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["engine_type"] == "renpy_8"
    assert output["installation_status"] == "invalid"
    assert "Invalid deployment metadata" in output["warnings"][0]


def test_stage_one_config_loads_and_installer_values_round_trip(data_dir) -> None:
    stage_one = AppConfig().model_dump(mode="json", exclude={"unity_assets", "install_defaults"})
    for provider in stage_one["providers"].values():
        for key in ("prompt_mode", "keep_alive", "num_gpu"):
            del provider[key]
    path = data_dir / "config.json"
    path.write_text(json.dumps(stage_one), encoding="utf-8")
    store = ConfigStore(data_dir)
    settings = store.get()
    assert settings.install_defaults.renpy_hybrid_wait_ms == 800
    assert settings.unity_assets.unity_asset_source_dir is None
    provider = settings.providers["ollama"]
    assert (provider.prompt_mode, provider.keep_alive, provider.num_gpu) == ("auto", "15m", None)
    settings.unity_assets.unity_asset_source_dir = data_dir / "assets"
    settings.install_defaults.default_target_lang = "zh-TW"
    store.save(settings)
    store.remember_game(data_dir / "Game")
    reread = ConfigStore(data_dir).get()
    assert reread.install_defaults.recent_games == [str(data_dir / "Game")]
    assert reread.install_defaults.default_target_lang == "zh-TW"
    assert reread.unity_assets.unity_asset_source_dir == data_dir / "assets"


@pytest.mark.parametrize(("bepinex", "managed", "rei_config", "kind", "adapter"), [
    (False, False, False, "none", None),
    (True, False, False, "bepinex", "bepinex"),
    (False, True, False, "reipatcher", "reipatcher"),
    (False, False, True, "reipatcher", "reipatcher"),
    (True, True, True, "both", "reipatcher"),
])
def test_unity_loader_combinations_and_preloader_warning(data_dir, bepinex, managed, rei_config, kind, adapter):
    root = data_dir / "Unity Game"
    write_pe(root / "Title.exe", 0x8664)
    assemblies = root / "Title_Data/Managed"
    assemblies.mkdir(parents=True)
    core = "XUnity.AutoTranslator.Plugin.Core.dll"
    if managed:
        (assemblies / core).touch()
    if bepinex:
        plugins = root / "BepInEx/plugins/XUnity.AutoTranslator"
        plugins.mkdir(parents=True)
        (plugins / core).touch()
    if rei_config:
        (root / "ReiPatcher").mkdir()
        (root / "AutoTranslator").mkdir()
        (root / "AutoTranslator/Config.ini").touch()
    if kind == "both":
        (root / "preloader_startup.log").touch()
    game = detect_game(root)
    assert (game.unity_loader_kind, game.unity_adapter_kind) == (kind, adapter)
    assert game.installation_status == ("not_installed" if kind == "none" else "external")
    assert any("BepInEx 启动错误日志" in warning for warning in game.warnings) == (kind == "both")
