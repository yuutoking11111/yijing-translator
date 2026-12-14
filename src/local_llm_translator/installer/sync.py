"""Read-only freshness checks and conditional adapter deployment."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Literal

import httpx

from ..config import AppConfig, resolve_data_dir
from .assets import asset_candidates, managed_asset_root, resolve_asset_source
from .detector import DetectedGame, detect_game, game_location
from .manifest import ManifestSummary, checked_path, file_sha256, game_lock, recover_pending
from .renpy import SCRIPT_NAME, deployed_renpy_font, install_renpy, plan_renpy
from .runtime_assets import download_packs, missing_packs_for_game, required_packs_for_game
from .unity import (
    _REVEAL_COMPANION, UnityMode, gateway_url, install_unity, managed_runtime_gaps, plan_unity, recommend_unity_assets,
)


@dataclass(frozen=True, slots=True)
class InstallAssessment:
    needs_install: bool = True
    needs_update: bool = False
    update_reasons: list[str] = field(default_factory=list)
    required_assets: list[str] = field(default_factory=list)
    missing_assets: list[str] = field(default_factory=list)
    optional_assets: list[str] = field(default_factory=list)
    missing_optional_assets: list[str] = field(default_factory=list)
    effective_asset_source: Path | None = None


@dataclass(frozen=True, slots=True)
class AssessedGame(DetectedGame):
    needs_install: bool = True
    needs_update: bool = False
    update_reasons: list[str] = field(default_factory=list)
    required_assets: list[str] = field(default_factory=list)
    missing_assets: list[str] = field(default_factory=list)
    optional_assets: list[str] = field(default_factory=list)
    missing_optional_assets: list[str] = field(default_factory=list)
    effective_asset_source: Path | None = None
    managed_asset_dir: Path | None = None


@dataclass(frozen=True, slots=True)
class PreparationResult:
    action: Literal["up_to_date", "installed", "updated", "needs_install", "needs_update"]
    game: AssessedGame
    summary: ManifestSummary | None = None


def _adapter_options(
    game: DetectedGame, config: AppConfig, *, data_dir: Path, profile: str | None = None,
    source_lang: str | None = None, target_lang: str | None = None,
    asset_source_dir: Path | None = None, unity_mode: UnityMode = "auto",
    renpy_hybrid_wait_ms: int | None = None, override_font: bool = True,
    gateway_host: str | None = None, gateway_port: int | None = None,
) -> dict:
    defaults = config.install_defaults
    options = {
        "profile": profile or game.profile_id,
        "source_lang": source_lang or defaults.default_source_lang,
        "target_lang": target_lang or defaults.default_target_lang,
        "base_url": gateway_url(
            gateway_host if gateway_host is not None else config.server.host,
            gateway_port if gateway_port is not None else config.server.port,
        ),
        "asset_source": resolve_asset_source(data_dir, config, asset_source_dir),
        "override_font": override_font,
    }
    if game.engine == "unity":
        options["mode"] = unity_mode
    if game.engine == "renpy":
        options["hybrid_wait_ms"] = (defaults.renpy_hybrid_wait_ms if renpy_hybrid_wait_ms is None
                                     else renpy_hybrid_wait_ms)
    return options


def _asset_requirements(game: DetectedGame, settings: dict) -> tuple[list[str], list[str], list[str], list[str]]:
    options = {key: settings[key] for key in ("target_lang", "override_font")}
    required = required_packs_for_game(game, **options)
    with_optional = required_packs_for_game(game, include_optional_tmp_fonts=True, **options)
    missing, missing_optional = missing_packs_for_game(
        game, **options, asset_source=settings["asset_source"],
        fallback_asset_source=settings.get("fallback_asset_source"),
    )
    return required, missing, [name for name in with_optional if name not in required], missing_optional


def _assess(game: DetectedGame, settings: dict, *, include_optional_assets: bool = False) -> InstallAssessment:
    required, missing, optional, missing_optional = _asset_requirements(game, settings)
    needs_install = game.installation_status != "installed"
    reasons = []
    root = game.game_root
    if not needs_install and game.engine == "renpy":
        relative = f"game/{SCRIPT_NAME}"
        plan = plan_renpy(game, **settings)
        if file_sha256(checked_path(root, relative)) != hashlib.sha256(plan[relative]).hexdigest():
            reasons.append("hook_outdated")
        if len(plan) > 1 and deployed_renpy_font(game) is None:
            reasons.append("font_missing")
    if not needs_install and game.engine == "unity":
        if include_optional_assets and missing_optional:
            reasons.append("font_missing")
        if any(managed_runtime_gaps(game)):
            reasons.append("runtime_files_missing")
        try:
            plan = plan_unity(game, **settings)
        except (FileNotFoundError, ValueError):
            # A damaged installation may no longer have enough assets to render a configuration.
            reasons.append("config_outdated")
        else:
            if plan.files[plan.ini] != plan.original:
                reasons.append("config_outdated")
            if (_REVEAL_COMPANION in plan.files
                    and file_sha256(checked_path(root, _REVEAL_COMPANION))
                    != hashlib.sha256(plan.files[_REVEAL_COMPANION]).hexdigest()):
                reasons.append("compat_plugin_outdated")
    return InstallAssessment(
        needs_install, bool(reasons), reasons, required, missing, optional, missing_optional, settings["asset_source"],
    )


def evaluate_install_state(
    game: DetectedGame, config: AppConfig, *, data_dir: Path, profile: str | None = None,
    source_lang: str | None = None, target_lang: str | None = None,
    asset_source_dir: Path | None = None, unity_mode: UnityMode = "auto",
    renpy_hybrid_wait_ms: int | None = None, override_font: bool = True,
    gateway_host: str | None = None, gateway_port: int | None = None, include_optional_assets: bool = False,
) -> InstallAssessment:
    settings = _adapter_options(
        game, config, data_dir=data_dir, profile=profile, source_lang=source_lang, target_lang=target_lang,
        asset_source_dir=asset_source_dir, unity_mode=unity_mode, renpy_hybrid_wait_ms=renpy_hybrid_wait_ms,
        override_font=override_font, gateway_host=gateway_host, gateway_port=gateway_port,
    )
    return _assess(game, settings, include_optional_assets=include_optional_assets)


def _assessed_game(game: DetectedGame, assessment: InstallAssessment, data_dir: Path) -> AssessedGame:
    detection = {item.name: getattr(game, item.name) for item in fields(DetectedGame)}
    detection["unity_recommended_asset_source"] = recommend_unity_assets(game, asset_candidates(data_dir))
    return AssessedGame(
        **detection, **{item.name: getattr(assessment, item.name) for item in fields(assessment)},
        managed_asset_dir=managed_asset_root(data_dir),
    )


def assess_game(path: str | Path, config: AppConfig, *, data_dir: Path, **options) -> AssessedGame:
    game = detect_game(path)
    return _assessed_game(game, evaluate_install_state(game, config, data_dir=data_dir, **options), data_dir)


def _download_missing(
    game: DetectedGame, settings: dict, data_dir: Path, include_optional_assets: bool,
    transport: httpx.BaseTransport | None,
) -> None:
    _, missing, _, optional = _asset_requirements(game, settings)
    if not missing and not (include_optional_assets and optional):
        return
    managed = managed_asset_root(data_dir)
    if (managed == game.game_root or managed in game.game_root.parents or game.game_root in managed.parents):
        raise ValueError("The managed asset store and game directory must be separate")
    source = settings["asset_source"]
    if source is not None and source.is_dir() and source != managed:
        settings["fallback_asset_source"] = managed
    else:
        settings["asset_source"] = managed
    _, missing, _, optional = _asset_requirements(game, settings)
    download_packs(data_dir, [*missing, *(optional if include_optional_assets else ())], transport=transport)


def _install(game: DetectedGame, settings: dict, data_dir: Path) -> ManifestSummary:
    if game.engine not in {"unity", "renpy"}:
        raise ValueError("No supported game engine was detected")
    installer = install_unity if game.engine == "unity" else install_renpy
    managed = managed_asset_root(data_dir)
    if managed != game.game_root and managed.is_dir() and managed in {
        settings["asset_source"], settings.get("fallback_asset_source"),
    }:
        with game_lock(managed):
            return installer(game, **settings)
    return installer(game, **settings)


def install_game(
    path: str | Path, config: AppConfig, *, data_dir: Path | None = None, profile: str | None = None,
    source_lang: str | None = None, target_lang: str | None = None,
    asset_source_dir: Path | None = None, unity_mode: UnityMode = "auto",
    renpy_hybrid_wait_ms: int | None = None, override_font: bool = True,
    gateway_host: str | None = None, gateway_port: int | None = None,
    auto_download_assets: bool = False, include_optional_assets: bool = False,
    asset_transport: httpx.BaseTransport | None = None,
) -> ManifestSummary:
    data_dir = resolve_data_dir(data_dir)
    root, executable = game_location(path)
    with game_lock(root):
        recover_pending(root)
        game = detect_game(executable or root)
        settings = _adapter_options(
            game, config, data_dir=data_dir, profile=profile, source_lang=source_lang, target_lang=target_lang,
            asset_source_dir=asset_source_dir, unity_mode=unity_mode, renpy_hybrid_wait_ms=renpy_hybrid_wait_ms,
            override_font=override_font, gateway_host=gateway_host, gateway_port=gateway_port,
        )
        if auto_download_assets:
            _download_missing(game, settings, data_dir, include_optional_assets, asset_transport)
        return _install(game, settings, data_dir)


def ensure_game_ready(
    path: str | Path, config: AppConfig, *, data_dir: Path | None = None,
    auto_install: bool = True, auto_download_assets: bool = False, include_optional_assets: bool = False,
    asset_transport: httpx.BaseTransport | None = None, **options,
) -> PreparationResult:
    data_dir = resolve_data_dir(data_dir)
    root, executable = game_location(path)
    with game_lock(root):
        game = detect_game(executable or root)
        settings = _adapter_options(game, config, data_dir=data_dir, **options)
        assessment = _assess(game, settings, include_optional_assets=include_optional_assets)
        if not (assessment.needs_install or assessment.needs_update):
            return PreparationResult("up_to_date", _assessed_game(game, assessment, data_dir))
        if not auto_install:
            action = "needs_install" if assessment.needs_install else "needs_update"
            return PreparationResult(action, _assessed_game(game, assessment, data_dir))
        recover_pending(root)
        game = detect_game(executable or root)
        settings = _adapter_options(game, config, data_dir=data_dir, **options)
        if auto_download_assets:
            _download_missing(game, settings, data_dir, include_optional_assets, asset_transport)
        summary = _install(game, settings, data_dir)
        installed = detect_game(executable or root)
        action = "updated" if game.installation_status == "installed" else "installed"
        assessment = _assess(installed, settings, include_optional_assets=include_optional_assets)
        return PreparationResult(action, _assessed_game(installed, assessment, data_dir), summary)
