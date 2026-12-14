"""Game detection and transactional deployment."""

from pathlib import Path

from ..config import AppConfig
from ..translation.service import TranslationService
from .detector import detect_game
from .renpy_offline import BatchSummary, translate_renpy
from .sync import ensure_game_ready, evaluate_install_state, install_game

__all__ = ["batch_game", "ensure_game_ready", "evaluate_install_state", "install_game"]


async def batch_game(
    path: str | Path, config: AppConfig, service: TranslationService, *, tl_lang: str,
    profile: str | None = None, source_lang: str | None = None, target_lang: str | None = None,
) -> BatchSummary:
    game = detect_game(path)
    if game.engine != "renpy":
        raise ValueError("Offline translation requires a Ren'Py game directory")
    return await translate_renpy(
        game.game_root, service, profile=profile or game.profile_id, tl_lang=tl_lang,
        source_lang=source_lang or config.install_defaults.default_source_lang,
        target_lang=target_lang or config.install_defaults.default_target_lang,
        batch_size=config.server.max_batch_size,
    )
