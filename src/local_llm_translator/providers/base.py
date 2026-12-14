from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from time import perf_counter
from typing import Any, Literal

import httpx

from ..config import ProviderConfig

EffectivePromptMode = Literal["json_batch", "plain_text_raw", "plain_text_instruct"]
_TRANSLATION_MODELS = ("translategemma", "sakura", "galtransl", "sugoi", "opus-mt")


class ProviderError(Exception):
    code = "provider_error"
    retryable = False


class ProviderUnavailable(ProviderError):
    code = "provider_unavailable"
    retryable = True


class ProviderTimeout(ProviderError):
    code = "provider_timeout"
    retryable = True


class ProviderResponseError(ProviderError):
    code = "invalid_provider_response"


class ProviderConfigurationError(ProviderUnavailable):
    retryable = False


@dataclass(frozen=True, slots=True)
class ChatMessage:
    role: str
    content: str


@dataclass(frozen=True, slots=True)
class ModelInfo:
    id: str


@dataclass(frozen=True, slots=True)
class ConnectionResult:
    ok: bool
    latency_ms: float
    models: list[ModelInfo] = field(default_factory=list)
    error: str | None = None


@dataclass(frozen=True, slots=True)
class WarmupResult:
    ok: bool
    latency_ms: float
    model: str
    detail: str
    error: str | None = None


class Provider(ABC):
    def __init__(self, config: ProviderConfig, client: httpx.AsyncClient) -> None:
        self.config = config
        self._client = client

    @abstractmethod
    async def list_models(self) -> list[ModelInfo]:
        raise NotImplementedError

    @abstractmethod
    async def chat(self, messages: list[ChatMessage], schema: dict[str, Any] | None = None) -> str:
        raise NotImplementedError

    @abstractmethod
    async def warmup(self) -> WarmupResult:
        raise NotImplementedError

    async def effective_prompt_mode(self) -> EffectivePromptMode:
        mode = self.config.prompt_mode
        if mode == "plain_text" or (mode == "auto" and any(
            marker in self.config.model.casefold() for marker in _TRANSLATION_MODELS
        )):
            return "plain_text_instruct"
        return "json_batch"

    async def test_connection(self) -> ConnectionResult:
        start = perf_counter()
        try:
            models = await self.list_models()
        except ProviderError as exc:
            return ConnectionResult(False, (perf_counter() - start) * 1000, error=str(exc))
        return ConnectionResult(True, (perf_counter() - start) * 1000, models)

    async def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        allow_bad_request: bool = False,
        timeout_sec: float | None = None,
    ) -> httpx.Response:
        headers = httpx.Headers(self.config.headers)
        if self.config.api_key and "authorization" not in headers:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        timeout = self.config.timeout_sec if timeout_sec is None else timeout_sec
        try:
            async with asyncio.timeout(timeout):
                response = await self._client.request(
                    method,
                    self.config.base_url + path,
                    json=payload,
                    headers=headers,
                    timeout=timeout,
                )
        except (httpx.TimeoutException, TimeoutError) as exc:
            raise ProviderTimeout("Provider request timed out") from exc
        except httpx.TransportError as exc:
            raise ProviderUnavailable("Could not reach the provider") from exc
        except httpx.HTTPError as exc:
            raise ProviderResponseError("Provider HTTP response could not be read") from exc

        status = response.status_code
        if response.is_success or (allow_bad_request and status == 400):
            return response
        if status in {408, 504}:
            raise ProviderTimeout(f"Provider returned HTTP {status}")
        if status == 429 or status >= 500:
            raise ProviderUnavailable(f"Provider returned HTTP {status}")
        if status in {401, 403, 404}:
            raise ProviderConfigurationError(f"Provider returned HTTP {status}")
        raise ProviderResponseError(f"Provider returned HTTP {status}")

    @staticmethod
    def _json(response: httpx.Response) -> dict[str, Any]:
        try:
            data = response.json()
        except (ValueError, RecursionError) as exc:
            raise ProviderResponseError("Provider returned invalid JSON") from exc
        if not isinstance(data, dict):
            raise ProviderResponseError("Provider response must be a JSON object")
        return data

    def _models(self, response: httpx.Response, key: str, *id_keys: str) -> list[ModelInfo]:
        entries = self._json(response).get(key)
        if not isinstance(entries, list):
            raise ProviderResponseError("Provider response is missing a model list")
        models: list[ModelInfo] = []
        for entry in entries:
            if not isinstance(entry, dict):
                raise ProviderResponseError("Provider returned an invalid model entry")
            model_id = next(
                (value for name in id_keys if isinstance(value := entry.get(name), str) and value),
                None,
            )
            if model_id is None:
                raise ProviderResponseError("Provider returned a model without an ID")
            models.append(ModelInfo(model_id))
        return models

    def _model(self) -> str:
        if not self.config.model.strip():
            raise ProviderConfigurationError("No translation model is configured for this provider")
        return self.config.model
