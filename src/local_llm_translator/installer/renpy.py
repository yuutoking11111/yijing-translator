from __future__ import annotations

import json
from importlib.resources import files
from pathlib import Path

from .assets import NOTO_FONT, asset_directory, find_renpy_font, has_ofl, is_static_font
from .detector import DetectedGame
from .manifest import RENPY_FONT_PATH, InstalledAdapter, ManifestSummary, checked_path, deploy, read_manifest

SCRIPT_NAME = "zzz_llgt_local_translator.rpy"
FONT_NAME = "fonts/llgt_NotoSansSC.ttf"


def render_script(
    *, profile: str, source_lang: str, target_lang: str, base_url: str,
    hybrid_wait_ms: int, override_font: bool, font_name: str = FONT_NAME,
) -> bytes:
    template = files("local_llm_translator.adapters").joinpath("renpy_hook_template.rpy").read_text(encoding="utf-8")
    config = {
        "profile": profile,
        "source_lang": source_lang,
        "target_lang": target_lang,
        "url": base_url + "/v1/translate",
        "hybrid_wait_ms": hybrid_wait_ms,
        "override_font": override_font,
        "font": font_name,
    }
    literals = json.dumps(config, ensure_ascii=True, separators=(",", ":"))
    return template.replace("__LLGT_CONFIG__", repr(literals), 1).encode("utf-8")


def deployed_renpy_font(game: DetectedGame) -> tuple[Path, Path] | None:
    manifest = read_manifest(game.game_root)
    for name in manifest.files if manifest else ():
        if not RENPY_FONT_PATH.fullmatch(name) or not name.casefold().endswith((".ttf", ".otf")):
            continue
        path = checked_path(game.game_root, name)
        license_file = path.with_name(f"{path.stem}-OFL.txt")
        if is_static_font(path) and has_ofl(license_file):
            return path, license_file
    return None


def plan_renpy(
    game: DetectedGame, *, profile: str, source_lang: str, target_lang: str, base_url: str,
    hybrid_wait_ms: int, asset_source: Path | None = None, fallback_asset_source: Path | None = None,
    override_font: bool = True,
) -> dict[str, bytes | Path]:
    assets: dict[str, Path | bytes] = {}
    font_name = FONT_NAME
    if override_font:
        font = None
        for source in (asset_source, fallback_asset_source):
            if source is not None and source.exists():
                font = find_renpy_font(asset_directory(source, game.game_root), target_lang=target_lang)
                if font:
                    break
        font = font or deployed_renpy_font(game)
        if font:
            path, license_file = font
            match = NOTO_FONT.fullmatch(path.name)
            region = "TC" if (match[1] if match else path.stem).upper().endswith("TC") else "SC"
            stem = f"llgt_NotoSans{region}"
            font_name = f"fonts/{stem}{path.suffix.lower()}"
            assets[f"game/{font_name}"] = path
            assets[f"game/fonts/{stem}-OFL.txt"] = license_file
    assets[f"game/{SCRIPT_NAME}"] = render_script(
        profile=profile, source_lang=source_lang, target_lang=target_lang, base_url=base_url,
        hybrid_wait_ms=hybrid_wait_ms, override_font=f"game/{font_name}" in assets, font_name=font_name,
    )
    return assets


def install_renpy(
    game: DetectedGame, *, profile: str, source_lang: str, target_lang: str, base_url: str,
    hybrid_wait_ms: int, asset_source: Path | None = None, fallback_asset_source: Path | None = None,
    override_font: bool = True,
) -> ManifestSummary:
    root = game.game_root
    assets = plan_renpy(
        game, profile=profile, source_lang=source_lang, target_lang=target_lang, base_url=base_url,
        hybrid_wait_ms=hybrid_wait_ms, asset_source=asset_source, fallback_asset_source=fallback_asset_source,
        override_font=override_font,
    )
    manifest = read_manifest(root)
    retire = tuple(name for name in manifest.files if RENPY_FONT_PATH.fullmatch(name) and name not in assets) if manifest else ()
    cache = f"game/llgt_cache_{profile}.json"
    return deploy(
        root, assets, install=InstalledAdapter(engine_type=game.engine_type, profile_id=profile),
        generated=(f"game/{SCRIPT_NAME}c", cache, cache + ".tmp"), retire=retire,
    )
