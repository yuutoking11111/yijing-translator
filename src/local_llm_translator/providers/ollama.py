import asyncio
import re
from dataclasses import asdict, dataclass, field
from time import monotonic, perf_counter
from typing import Any
from weakref import WeakKeyDictionary

import httpx

from .base import (
    ChatMessage, EffectivePromptMode, ModelInfo, Provider, ProviderError, ProviderResponseError, WarmupResult,
)

_CHAT_VARIABLE = re.compile(r"\.(?:System|Messages)\b")


@dataclass
class _TemplateProbe:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    template: str | None = None
    retry_at: float = 0


_TEMPLATES: WeakKeyDictionary[httpx.AsyncClient, dict[tuple[str, str], _TemplateProbe]] = WeakKeyDictionary()


class OllamaProvider(Provider):
    async def list_models(self) -> list[ModelInfo]:
        return self._models(await self._request("GET", "/api/tags"), "models", "name", "model")

    async def effective_prompt_mode(self) -> EffectivePromptMode:
        if self.config.prompt_mode != "json_batch" and self.config.model.strip():
            template = await self._model_template()
            if template is not None and not _CHAT_VARIABLE.search(template):
                return "plain_text_raw"
        return await super().effective_prompt_mode()

    async def _model_template(self) -> str | None:
        key = self.config.base_url, self.config.model
        probes = _TEMPLATES.setdefault(self._client, {})
        probe = probes.setdefault(key, _TemplateProbe())
        budget = min(2, self.config.timeout_sec / 4)
        try:
            async with asyncio.timeout(budget):
                async with probe.lock:
                    if probe.template is None and monotonic() >= probe.retry_at:
                        probe.retry_at = monotonic() + 5
                        data = self._json(await self._request("POST", "/api/show", {"model": key[1]}))
                        template = data.get("template")
                        if isinstance(template, str) and template.strip():
                            probe.template = template
        except (ProviderError, TimeoutError):
            return None
        return probe.template

    def _payload(self, messages: list[ChatMessage], *, generation: bool) -> dict[str, Any]:
        payload = {
            "model": self._model(),
            "messages": [asdict(message) for message in messages],
            "stream": False,
        }
        options = {"temperature": self.config.temperature} if generation else {}
        if self.config.num_gpu is not None:
            options["num_gpu"] = self.config.num_gpu
        if options:
            payload["options"] = options
        if self.config.keep_alive.strip():
            payload["keep_alive"] = self.config.keep_alive.strip()
        return payload

    async def chat(self, messages: list[ChatMessage], schema: dict[str, Any] | None = None) -> str:
        payload = self._payload(messages, generation=True)
        if schema is not None and self.config.use_json_schema:
            payload["format"] = schema
        response = self._json(await self._request("POST", "/api/chat", payload))
        message = response.get("message")
        if not isinstance(message, dict) or not isinstance(content := message.get("content"), str):
            raise ProviderResponseError("Ollama response is missing message.content")
        return content

    async def warmup(self) -> WarmupResult:
        start = perf_counter()
        error = None
        detail = "Ollama 模型已加载。"
        try:
            response = self._json(await self._request(
                "POST", "/api/chat", self._payload([], generation=False),
                timeout_sec=max(self.config.timeout_sec, 120),
            ))
            if response.get("done_reason") == "unload":
                raise ProviderResponseError("保活时间为 0，Ollama 已卸载模型。")
            if response.get("done") is not True:
                raise ProviderResponseError("Ollama 未确认模型加载完成。")
        except ProviderError as exc:
            error = str(exc)
            detail = "请检查 Ollama 和保活设置。显存紧张时可先预热再开游戏，或调小 GPU 卸载层数（num_gpu）。"
        return WarmupResult(error is None, (perf_counter() - start) * 1000, self.config.model, detail, error)
