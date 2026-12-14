from dataclasses import asdict
from time import perf_counter
from typing import Any

from .base import ChatMessage, ModelInfo, Provider, ProviderError, ProviderResponseError, WarmupResult


class OpenAICompatibleProvider(Provider):
    _schema_unsupported = False

    async def list_models(self) -> list[ModelInfo]:
        return self._models(await self._request("GET", "/models"), "data", "id")

    async def chat(self, messages: list[ChatMessage], schema: dict[str, Any] | None = None) -> str:
        payload = {
            "model": self._model(),
            "messages": [asdict(message) for message in messages],
            "stream": False,
            "temperature": self.config.temperature,
        }
        try_schema = schema is not None and self.config.use_json_schema and not self._schema_unsupported
        if try_schema:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "translations", "strict": True, "schema": schema},
            }
        response = await self._request(
            "POST", "/chat/completions", payload, allow_bad_request=try_schema
        )
        if response.status_code == 400:
            del payload["response_format"]
            response = await self._request("POST", "/chat/completions", payload)
            self._schema_unsupported = True

        message = self._message(self._json(response))
        if isinstance(content := message.get("content"), str):
            return content
        raise ProviderResponseError("OpenAI-compatible response is missing choices[0].message.content")

    @staticmethod
    def _message(response: dict[str, Any]) -> dict[str, Any]:
        choices = response.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            message = choices[0].get("message")
            if isinstance(message, dict):
                return message
        raise ProviderResponseError("OpenAI-compatible response is missing choices[0].message")

    async def warmup(self) -> WarmupResult:
        start = perf_counter()
        error = None
        detail = "模型已通过最小补全检查。"
        try:
            payload = {
                "model": self._model(),
                "messages": [asdict(ChatMessage("user", "Reply OK."))],
                "stream": False,
                "max_tokens": 1,
            }
            response = await self._request("POST", "/chat/completions", payload, allow_bad_request=True)
            if response.status_code == 400:
                payload["max_completion_tokens"] = payload.pop("max_tokens")
                response = await self._request("POST", "/chat/completions", payload)
            self._message(self._json(response))
        except ProviderError as exc:
            error = str(exc)
            detail = "请核对服务地址、访问凭据及模型名称。"
        return WarmupResult(error is None, (perf_counter() - start) * 1000, self.config.model, detail, error)
