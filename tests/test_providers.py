import asyncio
import json
import os
from collections.abc import Iterator

import httpx
import pytest

from local_llm_translator.config import ProviderConfig
from local_llm_translator.providers import create_provider
from local_llm_translator.providers import local_runtime
from local_llm_translator.providers.base import (
    ChatMessage,
    ProviderConfigurationError,
    ProviderResponseError,
    ProviderTimeout,
    ProviderUnavailable,
)

_MESSAGES = [ChatMessage("system", "Return JSON")]
_SCHEMA = {"type": "object"}


@pytest.mark.asyncio
async def test_native_ollama_chat_and_model_discovery() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.method == "GET":
            assert request.url.path == "/api/tags"
            return httpx.Response(200, json={"models": [{"name": "qwen"}, {"model": "llama"}]})
        assert request.url.path == "/api/chat"
        payload = json.loads(request.content)
        assert payload == {
            "model": "qwen", "messages": [{"role": "system", "content": "Return JSON"}],
            "stream": False, "format": _SCHEMA, "options": {"temperature": 0.2}, "keep_alive": "15m",
        }
        return httpx.Response(200, json={"message": {"content": "answer"}})

    config = ProviderConfig(kind="ollama", base_url="http://127.0.0.1:11434/", model="qwen",
                            temperature=0.2)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = create_provider(config, client)
        result = await provider.test_connection()
        assert result.ok and result.error is None and result.latency_ms >= 0
        assert [model.id for model in result.models] == ["qwen", "llama"]
        assert await provider.chat(_MESSAGES, _SCHEMA) == "answer"
    assert seen == ["/api/tags", "/api/chat"]


@pytest.mark.asyncio
@pytest.mark.parametrize("use_schema", [True, False])
async def test_openai_headers_model_list_and_schema_fallback(use_schema: bool) -> None:
    sent_schema: list[bool] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer a-cloud-key"
        assert request.headers["X-Tenant"] == "games"
        if request.method == "GET":
            assert request.url.path == "/nested/v1/models"
            return httpx.Response(200, json={"data": [{"id": "game-model"}]})
        assert request.url.path == "/nested/v1/chat/completions"
        payload = json.loads(request.content)
        assert payload["model"] == "game-model"
        assert payload["temperature"] == 0.3
        sent_schema.append("response_format" in payload)
        if "response_format" in payload:
            assert payload["response_format"]["json_schema"]["schema"] == _SCHEMA
            return httpx.Response(400, json={"error": "response_format is unsupported"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "translated"}}]})

    config = ProviderConfig(
        kind="openai_cloud", base_url="https://example.test/nested/v1/", model="game-model",
        api_key="a-cloud-key", headers={"X-Tenant": "games"}, temperature=0.3,
        use_json_schema=use_schema,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = create_provider(config, client)
        assert [model.id for model in await provider.list_models()] == ["game-model"]
        assert await provider.chat(_MESSAGES, _SCHEMA) == "translated"
        assert await provider.chat(_MESSAGES, _SCHEMA) == "translated"
    assert sent_schema == ([True, False, False] if use_schema else [False, False])


@pytest.mark.asyncio
async def test_custom_authorization_header_takes_precedence() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get_list("authorization") == ["Custom signed"]
        return httpx.Response(200, json={"data": []})

    config = ProviderConfig(kind="openai_local", base_url="http://localhost:1234/v1",
                            api_key="unused", headers={"authorization": "Custom signed"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await create_provider(config, client).list_models() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "error"), [(429, ProviderUnavailable), (502, ProviderUnavailable),
                          (504, ProviderTimeout), (401, ProviderConfigurationError),
                          (400, ProviderResponseError)],
)
async def test_provider_error_taxonomy(status: int, error: type[Exception]) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(status)

    config = ProviderConfig(kind="ollama", base_url="http://localhost", model="test")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = create_provider(config, client)
        with pytest.raises(error):
            await provider.list_models()
        result = await provider.test_connection()
        assert not result.ok and result.models == [] and result.error == f"Provider returned HTTP {status}"


@pytest.mark.asyncio
async def test_disconnected_and_malformed_payloads() -> None:
    responses: Iterator[httpx.Response | type[httpx.TransportError]] = iter(
        [httpx.ConnectError, httpx.ReadTimeout, httpx.Response(200, json={"choices": []})]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        result = next(responses)
        if isinstance(result, type):
            raise result("test", request=request)
        return result

    config = ProviderConfig(kind="openai_local", base_url="http://localhost/v1", model="test")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = create_provider(config, client)
        with pytest.raises(ProviderUnavailable):
            await provider.list_models()
        with pytest.raises(ProviderTimeout):
            await provider.list_models()
        with pytest.raises(ProviderResponseError):
            await provider.chat(_MESSAGES, _SCHEMA)


@pytest.mark.asyncio
@pytest.mark.parametrize(("model", "template", "mode", "expected"), [
    ("custom-model", "Translate: {{ .Prompt }}", "auto", "plain_text_raw"),
    ("Org/TRANSLATEGEMMA:latest", "{{ range .Messages }}{{ end }}", "auto", "plain_text_instruct"),
    ("chat-model", "{{ .System }}{{ .Prompt }}", "auto", "json_batch"),
    ("chat-model", "{{ .Messages }}", "plain_text", "plain_text_instruct"),
    ("custom-model", "{{ .Prompt }}", "plain_text", "plain_text_raw"),
    ("opus-mt", "{{ .Prompt }}", "json_batch", "json_batch"),
    ("sakura", None, "auto", "plain_text_instruct"),
    ("chat-model", None, "auto", "json_batch"),
])
async def test_ollama_resolves_prompt_mode_and_shares_template_probe(model, template, mode, expected) -> None:
    seen = []

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/show"
        seen.append((request.url.host, json.loads(request.content)["model"]))
        await asyncio.sleep(0)
        if template is None:
            raise httpx.ConnectError("offline", request=request)
        return httpx.Response(200, json={"template": template})

    config = ProviderConfig(kind="ollama", base_url="http://localhost", model=model, prompt_mode=mode)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        other = config.model_copy(update={"num_gpu": 0})
        assert await asyncio.gather(
            create_provider(config, client).effective_prompt_mode(),
            create_provider(other, client).effective_prompt_mode(),
        ) == [expected, expected]
        assert seen == ([] if mode == "json_batch" else [("localhost", model)])
        if mode != "json_batch":
            different_server = config.model_copy(update={"base_url": "http://127.0.0.1:11435"})
            assert await create_provider(different_server, client).effective_prompt_mode() == expected
            assert seen[-1] == ("127.0.0.1", model)


@pytest.mark.asyncio
@pytest.mark.parametrize(("model", "mode", "expected"), [
    ("org/GalTransl", "auto", "plain_text_instruct"),
    ("chat-model", "auto", "json_batch"),
    ("SuGOi-test", "json_batch", "json_batch"),
    ("custom-model", "plain_text", "plain_text_instruct"),
])
async def test_openai_prompt_mode_does_not_probe_server(model, mode, expected) -> None:
    config = ProviderConfig(kind="openai_local", base_url="http://localhost/v1", model=model, prompt_mode=mode)

    def handler(_: httpx.Request) -> httpx.Response:
        pytest.fail("Model mode resolution should not call the OpenAI-compatible server")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await create_provider(config, client).effective_prompt_mode() == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(("keep_alive", "num_gpu"), [("40m", 0), ("", None), ("15m", 4)])
async def test_ollama_translation_and_warmup_share_runtime_settings(keep_alive, num_gpu) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/chat"
        payload = json.loads(request.content)
        assert "format" not in payload and payload["stream"] is False
        assert payload.get("keep_alive") == (keep_alive or None)
        assert payload.get("options", {}).get("num_gpu") == num_gpu
        if not payload["messages"]:
            assert request.extensions["timeout"]["read"] == 120
            assert "temperature" not in payload.get("options", {})
            return httpx.Response(200, json={"done": True, "done_reason": "load"})
        assert payload["messages"] == [{"role": "user", "content": "hello"}]
        assert payload["options"]["temperature"] == 0.1
        return httpx.Response(200, json={"message": {"content": "translated"}})

    config = ProviderConfig(kind="ollama", base_url="http://localhost", model="test",
                            keep_alive=keep_alive, num_gpu=num_gpu, timeout_sec=12)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = create_provider(config, client)
        assert await provider.chat([ChatMessage("user", "hello")]) == "translated"
        result = await provider.warmup()
        assert result.ok and result.error is None and result.model == "test" and result.latency_ms >= 0


@pytest.mark.asyncio
async def test_ollama_warmup_timeout_reports_gpu_guidance() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("test", request=request)

    config = ProviderConfig(kind="ollama", base_url="http://localhost", model="test")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await create_provider(config, client).warmup()
        assert not result.ok and "timed out" in result.error
        assert "显存" in result.detail and "num_gpu" in result.detail


def test_ollama_executable_discovery_uses_standard_paths_and_override(data_dir, monkeypatch) -> None:
    monkeypatch.delenv("OLLAMA_EXE", raising=False)
    monkeypatch.setattr(local_runtime.shutil, "which", lambda _: None)
    if os.name == "nt":
        monkeypatch.setenv("LOCALAPPDATA", str(data_dir))
        monkeypatch.delenv("ProgramFiles", raising=False)
        standard = data_dir / "Programs/Ollama/ollama.exe"
        standard.parent.mkdir(parents=True)
        standard.touch()
        assert local_runtime.find_ollama() == standard
    override = data_dir / "custom" / "ollama.exe"
    override.parent.mkdir()
    override.touch()
    override.chmod(0o755)
    monkeypatch.setenv("OLLAMA_EXE", str(override))
    assert local_runtime.find_ollama() == override


@pytest.mark.asyncio
async def test_ollama_runtime_start_tolerates_windows_slow_connect_refused(data_dir, monkeypatch) -> None:
    """Windows TCP loopback takes ~2s to raise ConnectError on a closed port; probe must not time out at 1s."""
    launched = []

    class FakeProcess:
        def poll(self):
            return None

    async def handler(request: httpx.Request) -> httpx.Response:
        if not launched:
            await asyncio.sleep(1.2)
            raise httpx.ConnectError("Connection refused", request=request)
        return httpx.Response(200, json={"models": []})

    fake_exe = data_dir / "ollama.exe"
    fake_exe.touch()
    monkeypatch.setattr(local_runtime, "find_ollama", lambda: fake_exe)

    def fake_launch(executable, address):
        launched.append((executable, address))
        return FakeProcess()

    monkeypatch.setattr(local_runtime, "_launch", fake_launch)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await local_runtime.OllamaRuntime(client).start("127.0.0.1:11434")
    assert result.ok and result.started
    assert launched == [(fake_exe, "127.0.0.1:11434")]
