from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

ProviderKind = Literal["ollama", "openai_local", "openai_cloud"]
PromptMode = Literal["auto", "json_batch", "plain_text"]
Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
GameLanguage = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")]


class SettingsModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class ProviderConfig(SettingsModel):
    kind: ProviderKind
    base_url: str
    model: str = ""
    api_key: str = Field(default="", repr=False)
    headers: dict[str, str] = Field(default_factory=dict, repr=False)
    temperature: float = Field(default=0.1, ge=0, le=2)
    timeout_sec: float = Field(default=30, gt=0)
    max_concurrency: int = Field(default=1, ge=1)
    use_json_schema: bool = True
    prompt_mode: PromptMode = "auto"
    keep_alive: str = "15m"
    num_gpu: int | None = Field(default=None, ge=0)

    @field_validator("base_url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        url = urlsplit(value)
        if (
            url.scheme not in {"http", "https"}
            or not url.hostname
            or url.username is not None
            or url.query
            or url.fragment
        ):
            raise ValueError("base_url must be an HTTP(S) URL without credentials, query or fragment")
        _ = url.port
        return value

    @field_validator("headers")
    @classmethod
    def validate_headers(cls, headers: dict[str, str]) -> dict[str, str]:
        for name, value in headers.items():
            if not name or any(
                not (character.isascii() and (character.isalnum() or character in "!#$%&'*+-.^_`|~"))
                for character in name
            ):
                raise ValueError("invalid HTTP header name")
            if any(not (character == "\t" or " " <= character <= "~") for character in value):
                raise ValueError("invalid HTTP header value")
        return headers

    @field_validator("api_key")
    @classmethod
    def validate_api_key(cls, value: str) -> str:
        if any(not ("!" <= character <= "~") for character in value):
            raise ValueError("invalid API key characters")
        return value


class ProfileConfig(SettingsModel):
    context_enabled: bool | None = None
    context_window: int = Field(default=6, ge=0, le=100)


class ServerConfig(SettingsModel):
    host: Identifier = "127.0.0.1"
    port: int = Field(default=8765, ge=1, le=65535)
    max_batch_size: int = Field(default=32, ge=1)


class UnityAssetsConfig(SettingsModel):
    unity_asset_source_dir: Path | None = None


class InstallDefaults(SettingsModel):
    default_source_lang: GameLanguage = "auto"
    default_target_lang: GameLanguage = "zh-CN"
    renpy_hybrid_wait_ms: int = Field(default=800, ge=0, le=5000)
    recent_games: list[str] = Field(default_factory=list)


def default_providers() -> dict[str, ProviderConfig]:
    return {
        "ollama": ProviderConfig(kind="ollama", base_url="http://127.0.0.1:11434"),
        "openai_local": ProviderConfig(kind="openai_local", base_url="http://127.0.0.1:1234/v1"),
        "openai_cloud": ProviderConfig(kind="openai_cloud", base_url="https://api.openai.com/v1"),
    }


class AppConfig(SettingsModel):
    active_provider: Identifier = "ollama"
    providers: dict[Identifier, ProviderConfig] = Field(default_factory=default_providers)
    profiles: dict[Identifier, ProfileConfig] = Field(default_factory=dict)
    server: ServerConfig = Field(default_factory=ServerConfig)
    unity_assets: UnityAssetsConfig = Field(default_factory=UnityAssetsConfig)
    install_defaults: InstallDefaults = Field(default_factory=InstallDefaults)

    @model_validator(mode="after")
    def validate_active_provider(self) -> AppConfig:
        if self.active_provider not in self.providers:
            raise ValueError("active_provider must reference a configured provider")
        return self


def resolve_data_dir(data_dir: str | Path | None = None) -> Path:
    if data_dir is not None:
        return Path(data_dir).expanduser().resolve()
    configured = os.environ.get("LLGT_DATA_DIR")
    if configured:
        return Path(configured).expanduser().resolve()
    source_dir = Path(__file__).resolve().parent.parent
    project_dir = source_dir.parent if source_dir.name == "src" else Path.cwd()
    return (project_dir / "data").resolve()


def write_json_atomic(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=path.parent, delete=False
        ) as output:
            temporary_path = Path(output.name)
            json.dump(value, output, ensure_ascii=False, indent=2, allow_nan=False)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        temporary_path.replace(path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


class ConfigStore:
    def __init__(self, data_dir: str | Path | None = None) -> None:
        self.data_dir = resolve_data_dir(data_dir)
        self.path = self.data_dir / "config.json"
        self._lock = RLock()
        if self.path.exists():
            self._config = AppConfig.model_validate_json(self.path.read_text(encoding="utf-8"))
        else:
            self._config = AppConfig()
            write_json_atomic(self.path, self._config.model_dump(mode="json"))

    def get(self) -> AppConfig:
        with self._lock:
            return self._config.model_copy(deep=True)

    def save(self, config: AppConfig) -> AppConfig:
        validated = AppConfig.model_validate(config.model_dump(mode="json"))
        with self._lock:
            write_json_atomic(self.path, validated.model_dump(mode="json"))
            self._config = validated
            return validated.model_copy(deep=True)

    def remember_game(self, path: Path) -> None:
        with self._lock:
            config = self.get()
            name = str(path)
            recent = [entry for entry in config.install_defaults.recent_games if entry != name]
            config.install_defaults.recent_games = [name, *recent][:20]
            self.save(config)
