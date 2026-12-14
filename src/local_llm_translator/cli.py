from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path

import httpx
import uvicorn

from . import __version__
from .api.app import create_app
from .api.schemas import GameInstallRequest, RenpyBatchRequest
from .config import AppConfig, ConfigStore, resolve_data_dir
from .installer import batch_game, ensure_game_ready, install_game
from .installer.detector import game_location
from .installer.manifest import FileConflict, rollback
from .installer.renpy_offline import BatchSummary
from .installer.runtime_assets import asset_status, download_packs
from .installer.sync import assess_game
from .providers import create_provider
from .storage.cache import TranslationCache
from .translation.glossary import GlossaryStore
from .translation.service import TranslationService


def _add_data_dir(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--data-dir", type=Path, default=argparse.SUPPRESS,
        help="Directory for configuration and translations (default: LLGT_DATA_DIR or project data/)",
    )


async def _test_provider(store: ConfigStore, provider_id: str | None) -> int:
    config = store.get()
    selected = provider_id or config.active_provider
    if selected not in config.providers:
        print(json.dumps({"ok": False, "latency_ms": 0, "models": [], "error": "Unknown provider"}))
        return 1
    async with httpx.AsyncClient(trust_env=False) as client:
        result = await create_provider(config.providers[selected], client).test_connection()
    print(json.dumps(asdict(result), ensure_ascii=False))
    return 0 if result.ok else 1


def _add_game_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("path", help="Game directory or .exe")
    _add_data_dir(parser)


def _add_translation_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--profile")
    parser.add_argument("--source-lang")
    parser.add_argument("--target-lang")


async def _run_batch(store: ConfigStore, request: RenpyBatchRequest) -> BatchSummary:
    async with httpx.AsyncClient(trust_env=False) as client:
        service = TranslationService(
            store, TranslationCache(store.data_dir / "cache.db"), GlossaryStore(store.data_dir), client,
        )
        try:
            return await batch_game(
                request.path, store.get(), service,
                **request.model_dump(exclude={"path"}, exclude_none=True),
            )
        finally:
            await service.close()


def _read_config(data_dir: Path) -> AppConfig:
    try:
        return AppConfig.model_validate_json((data_dir / "config.json").read_bytes())
    except FileNotFoundError:
        return AppConfig()


def _assets_command(data_dir: Path, args: argparse.Namespace):
    settings = _read_config(data_dir)
    if args.assets_command == "download":
        packs = list(args.pack)
        if args.game is not None:
            game = assess_game(args.game, settings, data_dir=data_dir)
            packs.extend(game.required_assets)
            if args.include_optional:
                packs.extend(game.optional_assets)
        elif not packs:
            raise ValueError("Select runtime asset packs with --pack or provide --game")
        download_packs(data_dir, packs, force=args.force)
    return asset_status(data_dir, settings.unity_assets.unity_asset_source_dir)


def _game_command(args: argparse.Namespace) -> int:
    data_dir = resolve_data_dir(getattr(args, "data_dir", None))
    try:
        if args.command == "assets":
            summary = _assets_command(data_dir, args)
        elif args.command == "detect":
            summary = assess_game(args.path, _read_config(data_dir), data_dir=data_dir)
        elif args.command == "prepare":
            summary = ensure_game_ready(
                args.path, _read_config(data_dir), data_dir=data_dir,
                auto_download_assets=args.auto_download, include_optional_assets=args.include_optional,
            )
        elif args.command == "rollback":
            root, _ = game_location(args.path)
            summary = rollback(root, force=args.force)
        else:
            store = ConfigStore(getattr(args, "data_dir", None))
            fields = {key: value for key, value in vars(args).items() if key not in {"command", "data_dir"}}
            if args.command == "install":
                request = GameInstallRequest.model_validate(fields)
                summary = install_game(
                    request.path, store.get(), data_dir=store.data_dir,
                    **request.model_dump(exclude={"path"}, exclude_none=True),
                )
                try:
                    store.remember_game(summary.game_root)
                except OSError as exc:
                    print(f"Installation succeeded, but recent games could not be saved: {exc}", file=sys.stderr)
            else:
                request = RenpyBatchRequest.model_validate(fields)
                summary = asyncio.run(_run_batch(store, request))
    except (OSError, ValueError) as exc:
        error = {"error": str(exc)}
        if isinstance(exc, FileConflict):
            error["files"] = exc.files
        print(json.dumps(error, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(asdict(summary), default=str, ensure_ascii=False))
    return int(args.command == "renpy-batch" and summary.failed > 0)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Local LLM translation gateway for games")
    parser.add_argument("--version", action="version", version=__version__)
    _add_data_dir(parser)
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="Start the HTTP gateway")
    _add_data_dir(serve)
    serve.add_argument("--host", help="Override the configured listening host")
    serve.add_argument("--port", type=int, help="Override the configured listening port")
    gui = commands.add_parser("gui", help="Open the Chinese desktop console")
    _add_data_dir(gui)
    gui.add_argument("--host", help="Override the configured listening host")
    gui.add_argument("--port", type=int, help="Override the configured listening port (0 picks a free port)")
    gui.add_argument("--classic", action="store_true", default=argparse.SUPPRESS, help="Open the classic Qt console")
    test = commands.add_parser("test-provider", help="Test model discovery for a provider")
    _add_data_dir(test)
    test.add_argument("provider_id", nargs="?", help="Provider ID (default: active provider)")
    detect = commands.add_parser("detect", help="Detect the engine and installation status")
    _add_game_options(detect)
    install = commands.add_parser("install", help="Install an in-game translation adapter")
    _add_game_options(install)
    _add_translation_options(install)
    install.add_argument("--asset-source-dir", type=Path)
    install.add_argument("--unity-mode", choices=("auto", "v2", "get"), default="auto")
    install.add_argument("--renpy-hybrid-wait-ms", type=int)
    install.add_argument("--override-font", action=argparse.BooleanOptionalAction, default=True)
    install.add_argument("--host", dest="gateway_host")
    install.add_argument("--port", dest="gateway_port", type=int)
    install.add_argument("--auto-download", dest="auto_download_assets", action="store_true")
    install.add_argument("--include-optional", dest="include_optional_assets", action="store_true")
    prepare = commands.add_parser("prepare", help="Install or update an adapter only when needed")
    _add_game_options(prepare)
    prepare.add_argument("--auto-download", action="store_true")
    prepare.add_argument("--include-optional", action="store_true")
    assets = commands.add_parser("assets", help="Manage official runtime assets")
    _add_data_dir(assets)
    asset_commands = assets.add_subparsers(dest="assets_command", required=True)
    _add_data_dir(asset_commands.add_parser("status", help="Show runtime asset availability"))
    download = asset_commands.add_parser("download", help="Download official runtime assets")
    _add_data_dir(download)
    download.add_argument("--pack", action="append", default=[])
    download.add_argument("--game", type=Path)
    download.add_argument("--include-optional", action="store_true")
    download.add_argument("--force", action="store_true")
    restore = commands.add_parser("rollback", help="Restore original files from the deployment manifest")
    _add_game_options(restore)
    restore.add_argument("--force", action="store_true")
    batch = commands.add_parser("renpy-batch", help="Translate unfinished Ren'Py translation scripts")
    _add_game_options(batch)
    _add_translation_options(batch)
    batch.add_argument("--tl-lang", required=True)
    args = parser.parse_args(argv)

    if args.command in {"assets", "detect", "install", "prepare", "rollback", "renpy-batch"}:
        return _game_command(args)

    if args.command == "gui":
        from .desktop.app import run

        options = {"classic": args.classic} if hasattr(args, "classic") else {}
        return run(data_dir=getattr(args, "data_dir", None), host=args.host, port=args.port, **options)

    store = ConfigStore(getattr(args, "data_dir", None))
    if args.command == "test-provider":
        return asyncio.run(_test_provider(store, args.provider_id))

    settings = store.get().server
    uvicorn.run(
        create_app(config_store=store, gateway_host=args.host, gateway_port=args.port),
        host=args.host if args.host is not None else settings.host,
        port=args.port if args.port is not None else settings.port,
    )
    return 0
