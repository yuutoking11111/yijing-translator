from __future__ import annotations

import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from importlib.resources import files
from pathlib import Path, PurePosixPath
from typing import Annotated
from uuid import uuid4

import httpx
from fastapi import FastAPI, HTTPException, Query, Response
from fastapi.responses import HTMLResponse, PlainTextResponse

from .. import __version__
from ..config import AppConfig, ConfigStore, Identifier, ProviderConfig
from ..installer import batch_game, ensure_game_ready, install_game
from ..installer.detector import game_location
from ..installer.icons import extract_game_icon
from ..installer.manifest import FileConflict, ManifestSummary, RollbackSummary, rollback
from ..installer.renpy_offline import BatchSummary
from ..installer.runtime_assets import AssetStatus, asset_status, download_packs
from ..installer.sync import AssessedGame, PreparationResult, assess_game
from ..providers import create_provider
from ..providers.base import ConnectionResult, ModelInfo, Provider, ProviderError, WarmupResult
from ..providers.local_runtime import DEFAULT_OLLAMA_URL, OllamaRuntime, RuntimeStartResult, local_ollama_address
from ..storage.cache import CacheEntry, CachePage, TranslationCache
from ..translation.glossary import GlossaryConfig, GlossaryStore
from ..translation.service import TranslatedItem, TranslationItem, TranslationLog, TranslationService
from .schemas import (
    AssetDownloadRequest,
    CacheUpdate,
    GameDetectRequest,
    GameInstallRequest,
    GamePrepareRequest,
    GameRollbackRequest,
    HealthResponse,
    OllamaStartRequest,
    RenpyBatchRequest,
    TranslateOutputItem,
    TranslateRequest,
    TranslateResponse,
    XUnityRequest,
    XUnityResponse,
)

logger = logging.getLogger(__name__)
_WEB = files("local_llm_translator.web")
_WEB_TYPES = {
    ".html": "text/html", ".css": "text/css", ".js": "text/javascript",
    ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon",
}
_WEB_PART = re.compile(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*")
_WEB_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


@dataclass(frozen=True, slots=True)
class ModelListResponse:
    models: list[ModelInfo]


@dataclass(frozen=True, slots=True)
class LogsResponse:
    logs: list[TranslationLog]


def _provider_status(code: str | None) -> int:
    if code == "provider_timeout":
        return 504
    if code == "provider_unavailable":
        return 503
    return 502


def _require_complete(results: list[TranslatedItem]) -> list[str]:
    failures = [item for item in results if item.status == "fallback"]
    if failures:
        failure = max(failures, key=lambda item: _provider_status(item.error_code))
        raise HTTPException(
            _provider_status(failure.error_code),
            detail={"error_code": failure.error_code},
        )
    return [item.text for item in results]


def _game_error(exc: OSError | ValueError) -> HTTPException:
    if isinstance(exc, FileConflict):
        return HTTPException(409, detail={"error": str(exc), "files": exc.files})
    if isinstance(exc, FileNotFoundError):
        return HTTPException(404, detail=str(exc))
    return HTTPException(400, detail=str(exc))


def create_app(
    data_dir: str | Path | None = None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    asset_transport: httpx.BaseTransport | None = None,
    config_store: ConfigStore | None = None,
    gateway_host: str | None = None,
    gateway_port: int | None = None,
) -> FastAPI:
    config = config_store if config_store is not None else ConfigStore(data_dir)
    cache = TranslationCache(config.data_dir / "cache.db")
    glossary = GlossaryStore(config.data_dir)
    client = httpx.AsyncClient(transport=transport, trust_env=False)
    service = TranslationService(config, cache, glossary, client)
    ollama_runtime = OllamaRuntime(client)
    if asset_transport is None and isinstance(transport, httpx.BaseTransport):
        asset_transport = transport

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async with client:
            try:
                yield
            finally:
                await service.close()

    app = FastAPI(title="Local LLM Translation Hub", version=__version__, lifespan=lifespan)

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def web_index() -> HTMLResponse:
        return HTMLResponse(_WEB.joinpath("index.html").read_bytes(), headers={
            **_WEB_HEADERS,
            "Content-Security-Policy": (
                "default-src 'self'; img-src 'self' data: blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
            ),
        })

    @app.get("/ui/{asset_path:path}", include_in_schema=False)
    def web_asset(asset_path: str) -> Response:
        parts = asset_path.split("/")
        media_type = _WEB_TYPES.get(PurePosixPath(asset_path).suffix)
        if not media_type or any(not _WEB_PART.fullmatch(part) for part in parts):
            raise HTTPException(404)
        if asset_path == "index.html":
            return web_index()
        asset = _WEB.joinpath(*parts)
        if not asset.is_file():
            raise HTTPException(404)
        return Response(asset.read_bytes(), media_type=media_type, headers=_WEB_HEADERS)

    def provider_for(provider_id: str, draft: ProviderConfig | None = None) -> Provider:
        if draft is not None:
            saved = config.get().providers.get(provider_id)
            if saved is None:
                raise HTTPException(404, detail="Unknown provider")
            if saved.kind != draft.kind:
                raise HTTPException(400, detail="Provider kind cannot change in a connection test")
            return create_provider(draft, client)
        try:
            return service.provider_for(provider_id)
        except KeyError as exc:
            raise HTTPException(404, detail="Unknown provider") from exc

    @app.get("/healthz")
    async def health() -> HealthResponse:
        return HealthResponse(version=__version__, active_provider=config.get().active_provider)

    @app.post("/xunity/{profile}/v2")
    async def xunity_v2(profile: str, body: XUnityRequest) -> XUnityResponse:
        results = await service.translate(
            profile=profile,
            engine="unity",
            source_lang=body.source_lang,
            target_lang=body.target_lang,
            items=[TranslationItem(str(index), text) for index, text in enumerate(body.texts)],
        )
        return XUnityResponse(translations=_require_complete(results))

    @app.get("/xunity/{profile}/get", response_class=PlainTextResponse)
    async def xunity_get(
        profile: str,
        source_lang: Annotated[Identifier, Query(alias="from")],
        target_lang: Annotated[Identifier, Query(alias="to")],
        text: Annotated[str, Query()],
    ) -> PlainTextResponse:
        results = await service.translate(
            profile=profile,
            engine="unity",
            source_lang=source_lang,
            target_lang=target_lang,
            items=[TranslationItem("0", text)],
        )
        return PlainTextResponse(_require_complete(results)[0])

    @app.post("/v1/translate")
    async def translate(body: TranslateRequest) -> TranslateResponse:
        results = await service.translate(
            profile=body.profile,
            engine=body.engine,
            source_lang=body.source_lang,
            target_lang=body.target_lang,
            session_id=body.session_id,
            scene=body.scene,
            items=[TranslationItem(**item.model_dump()) for item in body.items],
        )
        return TranslateResponse(
            request_id=uuid4().hex,
            items=[TranslateOutputItem(**asdict(item)) for item in results],
        )

    @app.get("/admin/config")
    def get_config() -> AppConfig:
        return config.get()

    @app.put("/admin/config")
    def set_config(body: AppConfig) -> AppConfig:
        return config.save(body)

    def game_options(body: GameDetectRequest) -> dict:
        options = body.model_dump(exclude={"path"}, exclude_none=True)
        if gateway_host is not None:
            options.setdefault("gateway_host", gateway_host)
        if gateway_port is not None:
            options.setdefault("gateway_port", gateway_port)
        return options

    def remember_game(summary: ManifestSummary) -> None:
        try:
            config.remember_game(summary.game_root)
        except OSError:
            logger.warning("Installation succeeded, but recent games could not be saved", exc_info=True)

    @app.get("/admin/games/icon")
    def games_icon(path: Annotated[str, Query(min_length=1, max_length=32767)]) -> Response:
        result = extract_game_icon(path)
        if result is None:
            raise HTTPException(404, headers=_WEB_HEADERS)
        data, media_type = result
        return Response(data, media_type=media_type, headers={
            **_WEB_HEADERS, "Cache-Control": "private, max-age=300", "Cross-Origin-Resource-Policy": "same-origin",
        })

    @app.post("/admin/games/detect")
    def games_detect(body: GameDetectRequest) -> AssessedGame:
        try:
            return assess_game(body.path, config.get(), data_dir=config.data_dir, **game_options(body))
        except (OSError, ValueError) as exc:
            raise _game_error(exc) from exc

    @app.post("/admin/games/install")
    def games_install(body: GameInstallRequest) -> ManifestSummary:
        try:
            summary = install_game(
                body.path, config.get(), data_dir=config.data_dir, asset_transport=asset_transport, **game_options(body),
            )
        except (OSError, ValueError) as exc:
            raise _game_error(exc) from exc
        remember_game(summary)
        return summary

    @app.post("/admin/games/prepare")
    def games_prepare(body: GamePrepareRequest) -> PreparationResult:
        try:
            result = ensure_game_ready(
                body.path, config.get(), data_dir=config.data_dir, asset_transport=asset_transport, **game_options(body),
            )
        except (OSError, ValueError) as exc:
            raise _game_error(exc) from exc
        if result.summary is not None:
            remember_game(result.summary)
        return result

    @app.get("/admin/assets/status")
    def assets_status() -> AssetStatus:
        try:
            return asset_status(config.data_dir, config.get().unity_assets.unity_asset_source_dir)
        except (OSError, ValueError) as exc:
            raise _game_error(exc) from exc

    @app.post("/admin/assets/download")
    def assets_download(body: AssetDownloadRequest) -> AssetStatus:
        try:
            settings = config.get()
            packs = list(body.packs)
            if body.game_path is not None:
                game = assess_game(body.game_path, settings, data_dir=config.data_dir)
                packs.extend(game.required_assets)
                if body.include_optional:
                    packs.extend(game.optional_assets)
            elif not packs:
                raise ValueError("Select runtime asset packs or provide a game path")
            download_packs(config.data_dir, packs, force=body.force, transport=asset_transport)
            return asset_status(config.data_dir, settings.unity_assets.unity_asset_source_dir)
        except (OSError, ValueError) as exc:
            raise _game_error(exc) from exc

    @app.post("/admin/assets/use-builtin")
    def assets_use_builtin() -> AssetStatus:
        try:
            settings = config.get()
            if settings.unity_assets.unity_asset_source_dir is not None:
                settings.unity_assets.unity_asset_source_dir = None
                config.save(settings)
            return asset_status(config.data_dir)
        except (OSError, ValueError) as exc:
            raise _game_error(exc) from exc

    @app.post("/admin/games/rollback")
    def games_rollback(body: GameRollbackRequest) -> RollbackSummary:
        try:
            root, _ = game_location(body.path)
            return rollback(root, force=body.force)
        except (OSError, ValueError) as exc:
            raise _game_error(exc) from exc

    @app.post("/admin/games/renpy-batch")
    async def games_renpy_batch(body: RenpyBatchRequest) -> BatchSummary:
        try:
            return await batch_game(
                body.path, config.get(), service, **body.model_dump(exclude={"path"}, exclude_none=True)
            )
        except (OSError, ValueError) as exc:
            raise _game_error(exc) from exc

    @app.get("/admin/providers/{provider_id}/models")
    async def list_saved_models(provider_id: str) -> ModelListResponse:
        return await list_models(provider_id)

    @app.post("/admin/providers/{provider_id}/models")
    async def list_models(provider_id: str, draft: ProviderConfig | None = None) -> ModelListResponse:
        try:
            return ModelListResponse(await provider_for(provider_id, draft).list_models())
        except ProviderError as exc:
            raise HTTPException(
                _provider_status(exc.code), detail={"error_code": exc.code, "error": str(exc)}
            ) from exc

    @app.post("/admin/providers/{provider_id}/test")
    async def test_provider(provider_id: str, draft: ProviderConfig | None = None) -> ConnectionResult:
        return await provider_for(provider_id, draft).test_connection()

    @app.post("/admin/providers/{provider_id}/warmup")
    async def warmup_provider(provider_id: str, draft: ProviderConfig | None = None) -> WarmupResult:
        return await provider_for(provider_id, draft).warmup()

    @app.post("/admin/runtime/ollama/start")
    async def start_ollama(body: OllamaStartRequest | None = None) -> RuntimeStartResult:
        if body is None:
            settings = config.get()
            active = settings.providers[settings.active_provider]
            ollama = active if active.kind == "ollama" else settings.providers.get("ollama")
            base_url = ollama.base_url if ollama is not None and ollama.kind == "ollama" else DEFAULT_OLLAMA_URL
        else:
            base_url = body.base_url
        address = local_ollama_address(base_url)
        if address is None:
            raise HTTPException(400, detail="只能启动绑定到 127.0.0.1 的本地 Ollama。")
        return await ollama_runtime.start(address)

    @app.get("/admin/glossary")
    def get_glossary() -> GlossaryConfig:
        return glossary.get()

    @app.put("/admin/glossary")
    def set_glossary(body: GlossaryConfig) -> GlossaryConfig:
        return glossary.save(body)

    @app.get("/admin/logs")
    async def get_logs(limit: Annotated[int, Query(ge=1, le=500)] = 500) -> LogsResponse:
        return LogsResponse(service.logs(limit))

    @app.get("/admin/cache")
    def search_cache(
        keyword: str = "",
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> CachePage:
        return cache.search(keyword, limit=limit, offset=offset)

    @app.put("/admin/cache/{entry_id}")
    def update_cache(entry_id: int, body: CacheUpdate) -> CacheEntry:
        entry = cache.update(entry_id, body.translated_text)
        if entry is None:
            raise HTTPException(404, detail="Unknown cache entry")
        return entry

    @app.delete("/admin/cache/{entry_id}", status_code=204)
    def delete_cache(entry_id: int) -> Response:
        if not cache.delete(entry_id):
            raise HTTPException(404, detail="Unknown cache entry")
        return Response(status_code=204)

    @app.post("/admin/cache/export")
    def export_cache() -> Response:
        return Response(
            cache.export_jsonl().encode("utf-8"),
            media_type="application/x-ndjson; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="translations.jsonl"'},
        )

    return app
