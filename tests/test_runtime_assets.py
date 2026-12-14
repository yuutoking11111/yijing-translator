from __future__ import annotations

import io
import json
import stat
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from urllib.parse import urlsplit

import httpx
import pytest

from local_llm_translator import cli
from local_llm_translator.api.app import create_app
from local_llm_translator.config import AppConfig, ConfigStore
from local_llm_translator.installer import ensure_game_ready, evaluate_install_state, install_game
from local_llm_translator.installer import renpy, runtime_assets as assets, sync
from local_llm_translator.installer.assets import TMP_ARCHIVE_URL, find_renpy_font, managed_asset_root
from local_llm_translator.installer.detector import detect_game
from local_llm_translator.installer.manifest import read_manifest, rollback
from local_llm_translator.installer.unity import recommend_unity_assets, unity_asset_plan, unity_package_requirements

from conftest import write_pe
from test_unity_installer import COMPANION, CUSTOM, INI, PLUGIN, make_game, managed_loader, put

_REAL_TAR = assets._tar
OFL = b"SIL Open Font License Version 1.1"
TMP_FILES = {
    "arialuni_sdf_u2018": b"UnityFS\0" + b"2018",
    "arialuni_sdf_u2019": b"UnityFS\0" + b"2019",
    "arialuni_sdf_u2021": b"UnityFS\0" + b"2021",
    "NotoSansSC_sdf32_optimized_12k_lz4_2020": b"UnityFS\0" + b"2020",
    "NotoSerifSC_sdf_u2019": b"invalid bundle",
    "unrelated.txt": b"ignored",
}


def archive(files) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as pack:
        for entry, content in files.items():
            pack.writestr(entry, content)
    return buffer.getvalue()


def catalog_fixtures(folder: Path) -> dict[str, bytes]:
    results = {TMP_ARCHIVE_URL: b"synthetic .7z"}
    for pack in assets.CATALOG.values():
        if pack.category == "font":
            results.update({pack.urls[0]: b"OTTO" + pack.id.encode(), pack.urls[1]: OFL})
        elif pack.category in {"unity_loader", "unity_translator"}:
            runtime = "il2cpp" in pack.id
            loader, translator = unity_package_requirements(runtime)
            if pack.category == "unity_loader":
                files = dict.fromkeys(loader, b"loader")
                architecture = pack.id.rsplit("_", 1)[-1]
                files["winhttp.dll"] = write_pe(folder / f"{architecture}.dll", {
                    "x64": 0x8664, "x86": 0x14C,
                }[architecture]).read_bytes()
                assembly = "BepInEx.Unity.Common" if runtime else "BepInEx.Harmony"
                files[f"BepInEx/core/{assembly}.dll"] = b"upstream dependency"
            else:
                files = dict.fromkeys(translator, b"plugin")
                files[CUSTOM] = b"CustomTranslateV2"
                files["BepInEx/core/XUnity.Common.dll"] = b"common"
                files[f"{PLUGIN}/Translators/LecPowerTranslator15.dll"] = b"endpoint"
                files[f"{PLUGIN}/Translators/FullNET/Common.ExtProtocol.Executor.exe"] = b"ignored"
            results[pack.urls[0]] = archive(files)
    return results


@pytest.fixture
def upstream(data_dir, monkeypatch):
    payloads = catalog_fixtures(data_dir)
    calls = []

    def respond(request):
        url = str(request.url)
        calls.append(url)
        return httpx.Response(200, content=payloads[url])

    def tar(mode, name, *args):
        assert Path(name).read_bytes() == b"synthetic .7z"
        if mode == "-tf":
            return "\n".join(TMP_FILES).encode()
        if mode == "-tvf":
            return "\n".join(f"-rw-r--r-- 0 0 0 {len(data)} Dec 1 2026 {name}"
                             for name, data in TMP_FILES.items()).encode()
        assert mode == "-xf" and args[0] == "-C"
        for name, data in TMP_FILES.items():
            put(Path(args[1]), name, data)
        return b""

    monkeypatch.setattr(assets, "_tar", tar)
    return httpx.MockTransport(respond), payloads, calls


def snapshot(root):
    return {path.relative_to(root).as_posix(): (path.stat().st_mtime_ns, path.read_bytes())
            for path in root.rglob("*") if path.is_file()}


def test_catalog_status_and_all_downloads(data_dir, upstream):
    transport, _, calls = upstream
    expected = {"font_noto_sc", "font_noto_tc", "unity_xunity_mono", "unity_xunity_il2cpp", "unity_tmp_fonts"} | {
        f"unity_bepinex_{runtime}_{arch}" for runtime in ("mono", "il2cpp") for arch in ("x64", "x86")
    }
    assert set(assets.CATALOG) == expected
    assert all(urlsplit(url).scheme == "https" for pack in assets.CATALOG.values() for url in pack.urls)
    assert all(pack.version and pack.license and pack.description and pack.approx_size_mb
               for pack in assets.CATALOG.values())
    assert all(row.state == "missing" for row in assets.asset_status(data_dir).packs)
    root = managed_asset_root(data_dir)
    assert not root.exists()
    assets.download_packs(data_dir, expected, transport=transport)
    assert all(row.state == "ready" and row.installed and row.downloaded_bytes == row.total_bytes
               for row in assets.asset_status(data_dir).packs)
    assert {path.name for path in (root / "customfont").iterdir()} == {
        "LICENSE.txt", *(name for name, data in TMP_FILES.items() if data.startswith(b"UnityFS\0")),
    }
    assert OFL in (root / "customfont/LICENSE.txt").read_bytes()
    for variant in ("mono_x86", "mono_x64", "x64", "x86"):
        assert (root / variant / "BepInEx/core/XUnity.Common.dll").read_bytes() == b"common"
        assert (root / variant / f"{PLUGIN}/Translators/LecPowerTranslator15.dll").is_file()
    manifest = json.loads((root / "manifest.json").read_bytes())
    for key, record in manifest["packs"].items():
        assert len(record["sha256"]) == 64 and record["installed_at"] and record["files"]
        assert record["version"] == assets.CATALOG[key].version
        assert record["license"] == assets.CATALOG[key].license
    initial = list(calls)
    assets.download_packs(data_dir, expected, transport=transport)
    assert calls == initial
    assert not list((root / ".staging").iterdir())


@pytest.mark.parametrize("redirect", [
    "http://github.com/safe", "https://github.com.evil.test/pack", "https://u@github.com/pack",
    "https://github.com:444/pack", "https://example.com/pack",
])
def test_reject_unsafe_redirect(data_dir, redirect):
    pack = assets.CATALOG["font_noto_sc"]
    calls = []

    def respond(request):
        calls.append(str(request.url))
        return httpx.Response(302, headers={"Location": redirect})

    with pytest.raises(assets.AssetError, match="HTTPS URLs"):
        assets.download_packs(data_dir, [pack.id], transport=httpx.MockTransport(respond))
    assert calls == [pack.urls[0]]


def test_follow_official_redirect_with_injected_client(data_dir, upstream):
    _, payloads, _ = upstream
    pack = assets.CATALOG["font_noto_sc"]
    mirror = "https://release-assets.githubusercontent.com/asset?signature=testing"

    def respond(request):
        url = str(request.url)
        if url == pack.urls[0]:
            return httpx.Response(302, headers={"Location": mirror})
        return httpx.Response(200, content=payloads[pack.urls[0]] if url == mirror else payloads[url])

    with httpx.Client(transport=httpx.MockTransport(respond), follow_redirects=True) as client:
        assets.download_packs(data_dir, [pack.id], client=client)
    assert (managed_asset_root(data_dir) / "NotoSansSC-Regular.otf").is_file()


@pytest.mark.parametrize("name,kind", [
    ("../asset-escape.dll", 0), ("/absolute.dll", 0), ("C:/absolute.dll", 0),
    ("BepInEx/core/RenpyHookExt.dll", 0), ("ignored-link", stat.S_IFLNK),
    ("BepInEx/core/runtime.dll:alternate-stream", 0),
])
def test_zip_checks_every_entry(data_dir, upstream, name, kind):
    transport, payloads, _ = upstream
    pack = assets.CATALOG["unity_bepinex_mono_x64"]
    entry = zipfile.ZipInfo(name)
    entry.create_system = 3
    entry.external_attr = (kind | 0o777) << 16
    payloads[pack.urls[0]] = archive({entry: b"bad"})
    with pytest.raises(assets.AssetError, match="Unsafe|Protected|links"):
        assets.download_packs(data_dir, [pack.id], transport=transport)
    root = managed_asset_root(data_dir)
    assert not (root / "manifest.json").exists()
    assert not list((root / ".staging").iterdir())
    assert next(row for row in assets.asset_status(data_dir).packs if row.id == pack.id).state == "error"


@pytest.mark.parametrize("name,mode", [
    ("../bad", b"-"), ("/bad", b"-"), ("C:/bad", b"-"), ("CLI.exe", b"-"),
    ("arialuni_sdf_u2019", b"l"), ("arialuni_sdf_u2019", b"h"),
])
def test_7z_rejects_unsafe_members_before_extraction(data_dir, upstream, monkeypatch, name, mode):
    transport, _, _ = upstream
    raw = name.encode()

    def tar(flag, *_):
        if flag == "-tf":
            return raw
        assert flag == "-tvf"
        return mode + b"rw-r--r-- 0 0 0 8 Dec 1 2026 " + raw

    monkeypatch.setattr(assets, "_tar", tar)
    with pytest.raises(assets.AssetError, match="Unsafe|Protected"):
        assets.download_packs(data_dir, ["unity_tmp_fonts"], transport=transport)
    assert not (managed_asset_root(data_dir) / "customfont").exists()


def test_archive_limits_and_unavailable_tar(data_dir, upstream, monkeypatch):
    transport, _, _ = upstream
    with monkeypatch.context() as patch:
        patch.setattr(assets, "_MAX_FILES", 1)
        with pytest.raises(assets.AssetError, match="file count"):
            assets.download_packs(data_dir, ["unity_bepinex_mono_x64"], transport=transport)

    def missing_tar(*_, **__):
        raise FileNotFoundError("tar")

    monkeypatch.setattr(assets.subprocess, "run", missing_tar)
    monkeypatch.setattr(assets, "_tar", _REAL_TAR)
    with pytest.raises(assets.AssetError, match=r"bsdtar.*tar\.exe"):
        assets.download_packs(data_dir, ["unity_tmp_fonts"], transport=transport)


def test_asset_commit_failure_restores_prior_files_and_retries(data_dir, upstream, monkeypatch):
    transport, payloads, _ = upstream
    pack = assets.CATALOG["font_noto_sc"]
    root = managed_asset_root(data_dir)
    assets.download_packs(data_dir, [pack.id], transport=transport)
    before = {path: data for path, (_, data) in snapshot(root).items()}
    payloads[pack.urls[0]] = b"OTTO replacement"
    write_json = assets.write_json_atomic

    def fail_manifest(path, data):
        if path == root / "manifest.json":
            raise OSError("simulated publication failure")
        write_json(path, data)

    with monkeypatch.context() as patch:
        patch.setattr(assets, "write_json_atomic", fail_manifest)
        with pytest.raises(assets.AssetError, match="simulated publication failure"):
            assets.download_packs(data_dir, [pack.id], force=True, transport=transport)
    assert {path: data for path, (_, data) in snapshot(root).items()} == before
    assets.download_packs(data_dir, [pack.id], force=True, transport=transport)
    assert (root / "NotoSansSC-Regular.otf").read_bytes() == b"OTTO replacement"


def test_download_progress_and_concurrent_requests(data_dir, upstream):
    _, payloads, _ = upstream
    started = Event()
    release = Event()
    calls = []
    pack = assets.CATALOG["font_noto_sc"]

    def respond(request):
        url = str(request.url)
        calls.append(url)
        if url == pack.urls[0]:
            started.set()
            assert release.wait(5)
        return httpx.Response(200, content=payloads[url])

    transport = httpx.MockTransport(respond)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(assets.download_packs, data_dir, [pack.id], transport=transport)
        try:
            assert started.wait(5)
            second = pool.submit(assets.download_packs, data_dir, [pack.id], transport=transport)
            row = next(row for row in assets.asset_status(data_dir).packs if row.id == pack.id)
            assert row.state == "downloading" and not row.installed
        finally:
            release.set()
        first.result()
        second.result()
    assert calls == list(pack.urls)


@pytest.mark.parametrize("region", ["SC", "TC"])
def test_renpy_installs_builtin_otf_and_rolls_back(data_dir, renpy_game, upstream, region):
    transport, _, _ = upstream
    target = "zh-CN" if region == "SC" else "zh-TW"
    config = AppConfig()
    assets.download_packs(data_dir, [f"font_noto_{region.lower()}"], transport=transport)
    before = snapshot(renpy_game)
    install_game(renpy_game, config, data_dir=data_dir, target_lang=target)
    font_name = f"fonts/llgt_NotoSans{region}.otf"
    assert (renpy_game / "game" / font_name).read_bytes().startswith(b"OTTO")
    assert (renpy_game / "game/fonts" / f"llgt_NotoSans{region}-OFL.txt").read_bytes() == OFL
    assert font_name.encode() in (renpy_game / "game" / renpy.SCRIPT_NAME).read_bytes()
    assert not evaluate_install_state(detect_game(renpy_game), config, data_dir=data_dir, target_lang=target).needs_update
    rollback(renpy_game)
    assert snapshot(renpy_game) == before


def test_renpy_font_discovery_and_ttf_migration(data_dir, renpy_game, upstream):
    legacy = data_dir / "legacy"
    put(legacy, "fonts/NotoSansCJKsc-UI.ttf", b"\0\1\0\0static")
    put(legacy, "fonts/LICENSE", OFL + b" Noto")
    put(legacy, "fonts/NotoSerifTC-Regular.otf", b"OTTO serif")
    put(legacy, "fonts/NotoSansTC-Regular.otf", b"invalid")
    assert find_renpy_font(legacy, target_lang="zh-TW")[0].name == "NotoSansCJKsc-UI.ttf"
    original = put(renpy_game, "game/fonts/llgt_NotoSansSC.ttf", b"original")
    install_game(renpy_game, AppConfig(), data_dir=data_dir, asset_source_dir=legacy)
    assets.download_packs(data_dir, ["font_noto_sc"], transport=upstream[0])
    assert ensure_game_ready(renpy_game, AppConfig(), data_dir=data_dir).action == "updated"
    assert original.read_bytes() == b"original"
    assert "game/fonts/llgt_NotoSansSC.ttf" not in read_manifest(renpy_game).files
    assert "game/fonts/llgt_NotoSansSC.otf" in read_manifest(renpy_game).files
    rollback(renpy_game)
    assert original.read_bytes() == b"original"
    assert not (renpy_game / "game/fonts/llgt_NotoSansSC.otf").exists()


@pytest.mark.parametrize("runtime,arch,header,version,bundle", [
    ("mono", "x64", "globalgamemanagers", "2020.3.41f1", "NotoSansSC_sdf32_optimized_12k_lz4_2020"),
    ("mono", "x86", "data.unity3d", "2019.4.30f1", "arialuni_sdf_u2019"),
    ("il2cpp", "x64", "mainData", "6000.0.1f1", "NotoSansSC_sdf32_optimized_12k_lz4_2020"),
    ("il2cpp", "x86", "globalgamemanagers", "2018.4.1f1", "arialuni_sdf_u2018"),
])
def test_unity_builtin_install_by_runtime_and_version(data_dir, upstream, runtime, arch, header, version, bundle):
    game = make_game(data_dir / "title", runtime, arch)
    put(game, f"Title_Data/{header}", b"\0" * 200 + version.encode() + b"\0")
    before = snapshot(game)
    config = AppConfig()
    detection = detect_game(game)
    assert detection.unity_version == version
    required = [f"unity_bepinex_{runtime}_{arch}", f"unity_xunity_{runtime}"]
    assessment = evaluate_install_state(detection, config, data_dir=data_dir)
    assert assessment.required_assets == assessment.missing_assets == required
    assert assessment.optional_assets == assessment.missing_optional_assets == ["unity_tmp_fonts"]
    assert not assessment.needs_update
    assets.download_packs(data_dir, [*required, "unity_tmp_fonts"], transport=upstream[0])
    root = managed_asset_root(data_dir)
    assert recommend_unity_assets(detection, [root]) == root
    result = install_game(game, config, data_dir=data_dir)
    assert result.unity_mode == "v2"
    assert (game / "BepInEx/core/XUnity.Common.dll").is_file()
    assert (game / "customfont" / bundle).read_bytes() == TMP_FILES[bundle]
    assert rf"FallbackFontTextMeshPro=customfont\{bundle}" in (game / INI).read_text(encoding="utf-8")
    after = evaluate_install_state(detect_game(game), config, data_dir=data_dir)
    assert not after.needs_update and not after.required_assets and not after.missing_optional_assets
    rollback(game)
    assert snapshot(game) == before


def test_freshness_for_template_font_and_install_parameters(data_dir, renpy_game, upstream, monkeypatch):
    config = AppConfig()
    install_game(renpy_game, config, data_dir=data_dir)
    game = detect_game(renpy_game)
    assert not evaluate_install_state(game, config, data_dir=data_dir).needs_update
    for options in (
        {"gateway_port": 9922}, {"gateway_host": "localhost"}, {"source_lang": "en"},
        {"target_lang": "zh-TW"}, {"profile": "new-profile"}, {"renpy_hybrid_wait_ms": 1200},
    ):
        assert evaluate_install_state(game, config, data_dir=data_dir, **options).update_reasons == ["hook_outdated"]
    render = renpy.render_script
    with monkeypatch.context() as patch:
        patch.setattr(renpy, "render_script", lambda **options: render(**options) + b"\n# new template\n")
        assert evaluate_install_state(game, config, data_dir=data_dir).update_reasons == ["hook_outdated"]
    assets.download_packs(data_dir, ["font_noto_sc"], transport=upstream[0])
    assert evaluate_install_state(game, config, data_dir=data_dir).update_reasons == ["hook_outdated", "font_missing"]
    assert ensure_game_ready(renpy_game, config, data_dir=data_dir).action == "updated"
    assert evaluate_install_state(game, config, data_dir=data_dir, override_font=False).update_reasons == ["hook_outdated"]


def test_unity_freshness_detects_config_and_companion(data_dir, managed_loader):
    game = make_game(data_dir / "game")
    bepinex, harmony, _ = managed_loader
    put(game, "BepInEx/core/BepInEx.dll", bepinex)
    put(game, "BepInEx/core/0Harmony.dll", harmony)
    put(game, f"{PLUGIN}/XUnity.AutoTranslator.Plugin.Core.dll", b"existing")
    put(game, CUSTOM, b"CustomTranslateV2")
    config = AppConfig()
    install_game(game, config, data_dir=data_dir)
    detection = detect_game(game)
    assert not evaluate_install_state(detection, config, data_dir=data_dir).needs_update
    assert evaluate_install_state(detection, config, data_dir=data_dir, target_lang="zh-TW").update_reasons == [
        "config_outdated",
    ]
    put(game, COMPANION, b"old DLL")
    assert evaluate_install_state(detection, config, data_dir=data_dir, gateway_port=9700).update_reasons == [
        "config_outdated", "compat_plugin_outdated",
    ]
    (game / COMPANION).unlink()
    assert ensure_game_ready(game, config, data_dir=data_dir).action == "updated"
    assert not evaluate_install_state(detection, config, data_dir=data_dir).needs_update
    put(game, "customfont/old", b"UnityFS\0")
    put(game, INI, (game / INI).read_bytes().replace(b"OverrideFont=Microsoft YaHei", b"OverrideFont=customfont/old"))
    assert evaluate_install_state(detection, config, data_dir=data_dir).update_reasons == ["config_outdated"]
    assert ensure_game_ready(game, config, data_dir=data_dir).action == "updated"
    assert not evaluate_install_state(detection, config, data_dir=data_dir).needs_update


@pytest.mark.asyncio
async def test_api_download_install_and_no_write_prepare(data_dir, renpy_game, upstream):
    transport, _, calls = upstream
    store = ConfigStore(data_dir / "hub")
    legacy = data_dir / "legacy"
    legacy.mkdir()
    settings = store.get()
    settings.unity_assets.unity_asset_source_dir = legacy
    store.save(settings)
    game = make_game(data_dir / "unity")
    app = create_app(config_store=store, asset_transport=transport)
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway.test",
    ) as api:
        status = (await api.get("/admin/assets/status")).json()
        assert status["legacy_source_dir"] == str(legacy)
        assert status["managed_dir"] == str(managed_asset_root(store.data_dir))
        assert len(status["packs"]) == len(assets.CATALOG)
        assert (await api.post("/admin/assets/use-builtin")).json()["legacy_source_dir"] is None
        assert ConfigStore(store.data_dir).get().unity_assets.unity_asset_source_dir is None
        detected = (await api.post("/admin/games/detect", json={"path": str(game)})).json()
        assert detected["missing_assets"] == ["unity_bepinex_mono_x64", "unity_xunity_mono"]
        assert (await api.post("/admin/assets/download", json={"packs": ["not-a-pack"]})).status_code == 400
        font = await api.post("/admin/assets/download", json={"game_path": str(renpy_game), "packs": ["font_noto_tc"]})
        assert font.is_success
        assert {pack["id"] for pack in font.json()["packs"] if pack["installed"]} == {
            "font_noto_sc", "font_noto_tc",
        }
        request = {"path": str(game), "auto_download_assets": True, "include_optional_assets": True}
        response = await api.post("/admin/games/install", json=request)
        assert response.is_success, response.text
        assert response.json()["installed"] and TMP_ARCHIVE_URL in calls
        before = snapshot(data_dir)
        response = await api.post("/admin/games/prepare", json=request)
        assert response.is_success, response.text
        assert response.json()["action"] == "up_to_date" and response.json()["summary"] is None
        assert snapshot(data_dir) == before
        check = await api.post("/admin/games/prepare", json={**request, "gateway_port": 9087, "auto_install": False})
        assert check.json()["action"] == "needs_update"
        assert check.json()["game"]["update_reasons"] == ["config_outdated"]
        assert snapshot(data_dir) == before
        updated = await api.post("/admin/games/prepare", json={**request, "gateway_port": 9087})
        assert updated.json()["action"] == "updated" and not updated.json()["game"]["needs_update"]
        assert b":9087/" in (game / INI).read_bytes()


def test_prepare_repairs_missing_managed_runtime_files(data_dir, upstream):
    transport, _, calls = upstream
    game = make_game(data_dir / "title")
    settings = AppConfig()
    ensure_game_ready(game, settings, data_dir=data_dir, auto_download_assets=True, asset_transport=transport)
    common = game / "BepInEx/core/XUnity.Common.dll"
    common.unlink()
    (game / "winhttp.dll").unlink()
    detected = detect_game(game)
    state = evaluate_install_state(detected, settings, data_dir=data_dir)
    assert detected.unity_bepinex_managed
    assert state.update_reasons == ["runtime_files_missing"]
    assert state.required_assets == ["unity_bepinex_mono_x64", "unity_xunity_mono"]
    assert not state.missing_assets
    previous_calls = list(calls)
    result = ensure_game_ready(game, settings, data_dir=data_dir, auto_download_assets=True, asset_transport=transport)
    assert result.action == "updated" and not result.game.needs_update
    assert common.read_bytes() == b"common" and (game / "winhttp.dll").is_file()
    assert calls == previous_calls


def test_auto_download_fills_partial_explicit_pack_without_overwriting_it(data_dir, upstream):
    transport, _, calls = upstream
    game = make_game(data_dir / "title")
    source = data_dir / "explicit"
    write_pe(source / "winhttp.dll", 0x8664)
    put(source, "doorstop_config.ini", b"legacy config")
    put(source, "BepInEx/core/BepInEx.Preloader.dll", b"loader")
    before = snapshot(source)
    settings = AppConfig()
    assessment = evaluate_install_state(detect_game(game), settings, data_dir=data_dir, asset_source_dir=source)
    assert assessment.missing_assets == ["unity_xunity_mono"]
    summary = install_game(
        game, settings, data_dir=data_dir, asset_source_dir=source,
        auto_download_assets=True, asset_transport=transport,
    )
    assert summary.installed
    assert (game / "doorstop_config.ini").read_bytes() == b"legacy config"
    assert calls == list(assets.CATALOG["unity_xunity_mono"].urls)
    assert snapshot(source) == before


def test_tmp_manifest_provenance_verifies_bundle_content(data_dir, upstream):
    game = make_game(data_dir / "title")
    put(game, "Title_Data/globalgamemanagers", b"2020.3.41f1")
    assets.download_packs(data_dir, ["unity_tmp_fonts"], transport=upstream[0])
    root = managed_asset_root(data_dir)
    (root / "customfont/LICENSE.txt").unlink()
    names, fallback = unity_asset_plan(root, detect_game(game))
    assert fallback == "customfont/NotoSansSC_sdf32_optimized_12k_lz4_2020"
    assert fallback in names
    (root / fallback).write_bytes(b"UnityFS\\0 edited")
    names, _ = unity_asset_plan(root, detect_game(game))
    assert fallback not in names


def test_retry_recovers_interrupted_asset_publication_before_downloading(data_dir, upstream):
    transport, _, calls = upstream
    root = managed_asset_root(data_dir)
    pack = "font_noto_sc"
    assets.download_packs(data_dir, [pack], transport=transport)
    before = list(calls)
    font = root / "NotoSansSC-Regular.otf"
    prior = font.read_bytes()
    transaction = root / ".staging/transaction"
    put(transaction, "0", prior)
    put(transaction, "pending.json", json.dumps({
        "transaction": "interrupted",
        "pack": pack,
        "snapshots": {font.name: "0"},
        "directories": [],
    }).encode())
    put(root, ".staging/font_noto_sc-abandoned/files/partial.otf", b"incomplete")
    font.write_bytes(b"interrupted change")
    assets.download_packs(data_dir, [pack], transport=transport)
    assert font.read_bytes() == prior
    assert calls == before
    assert not list((root / ".staging").iterdir())


def test_cli_commands(data_dir, renpy_game, upstream, monkeypatch, capsys):
    transport, _, _ = upstream
    real_download = assets.download_packs

    def download(path, packs, **options):
        return real_download(path, packs, **(options | {"transport": transport}))

    monkeypatch.setattr(cli, "download_packs", download)
    monkeypatch.setattr(sync, "download_packs", download)
    base = ["--data-dir", str(data_dir / "hub")]
    assert cli.main([*base, "assets", "status"]) == 0
    assert not any(row["installed"] for row in json.loads(capsys.readouterr().out)["packs"])
    assert cli.main([*base, "assets", "download", "--game", str(renpy_game), "--pack", "font_noto_tc", "--force"]) == 0
    assert {pack["id"] for pack in json.loads(capsys.readouterr().out)["packs"] if pack["installed"]} == {
        "font_noto_sc", "font_noto_tc",
    }
    (managed_asset_root(data_dir / "hub") / "NotoSansSC-Regular.otf").unlink()
    assert cli.main([*base, "prepare", str(renpy_game), "--auto-download"]) == 0
    assert json.loads(capsys.readouterr().out)["action"] == "installed"
    before = snapshot(data_dir)
    assert cli.main([*base, "prepare", str(renpy_game)]) == 0
    assert json.loads(capsys.readouterr().out)["action"] == "up_to_date"
    assert snapshot(data_dir) == before
