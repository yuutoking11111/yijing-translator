from pathlib import Path
from typing import Annotated, Literal

from pydantic import AliasChoices, BaseModel, Field, StringConstraints, model_validator

from ..config import GameLanguage, Identifier, SettingsModel
from ..installer.detector import PROFILE_PATTERN
from ..installer.unity import UnityMode
from ..providers.local_runtime import DEFAULT_OLLAMA_URL


class Languages(BaseModel):
    source_lang: Identifier = Field(
        validation_alias=AliasChoices("from", "source_lang", "from_lang"),
        serialization_alias="from",
    )
    target_lang: Identifier = Field(
        validation_alias=AliasChoices("to", "target_lang", "to_lang"),
        serialization_alias="to",
    )


class XUnityRequest(Languages):
    texts: list[str]


class XUnityResponse(BaseModel):
    translations: list[str]


class TranslateInputItem(BaseModel):
    id: str = Field(min_length=1)
    text: str
    speaker: str | None = None
    kind: str | None = None


class TranslateRequest(Languages):
    profile: Identifier
    engine: Identifier = "renpy"
    session_id: str | None = None
    scene: str | None = None
    items: list[TranslateInputItem]

    @model_validator(mode="after")
    def validate_ids(self) -> "TranslateRequest":
        if len({item.id for item in self.items}) != len(self.items):
            raise ValueError("Translation item IDs must be unique")
        return self


class TranslateOutputItem(BaseModel):
    id: str
    text: str
    status: Literal["translated", "cached", "fallback"]
    error_code: str | None = None


class TranslateResponse(BaseModel):
    request_id: str
    items: list[TranslateOutputItem]


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"
    version: str
    active_provider: str


class OllamaStartRequest(SettingsModel):
    base_url: Identifier = DEFAULT_OLLAMA_URL


class CacheUpdate(BaseModel):
    translated_text: str = Field(validation_alias=AliasChoices("translated_text", "text"))


GameProfile = Annotated[str, StringConstraints(pattern=f"^{PROFILE_PATTERN}$")]


class GamePathRequest(SettingsModel):
    path: Identifier


class _GameLanguages(GamePathRequest):
    profile: GameProfile | None = None
    source_lang: GameLanguage | None = None
    target_lang: GameLanguage | None = None


class GameDetectRequest(_GameLanguages):
    asset_source_dir: Path | None = None
    unity_mode: UnityMode = "auto"
    renpy_hybrid_wait_ms: int | None = Field(default=None, ge=0, le=5000)
    override_font: bool = True
    include_optional_assets: bool = False
    gateway_host: Identifier | None = None
    gateway_port: int | None = Field(default=None, ge=1, le=65535)


class GameInstallRequest(GameDetectRequest):
    auto_download_assets: bool = False


class GamePrepareRequest(GameInstallRequest):
    auto_install: bool = True


class AssetDownloadRequest(SettingsModel):
    packs: list[Identifier] = Field(default_factory=list)
    game_path: Identifier | None = None
    include_optional: bool = False
    force: bool = False


class GameRollbackRequest(GamePathRequest):
    force: bool = False


class RenpyBatchRequest(_GameLanguages):
    tl_lang: GameLanguage
