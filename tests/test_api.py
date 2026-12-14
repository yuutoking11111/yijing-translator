import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from local_llm_translator.api.app import create_app
from local_llm_translator.config import ConfigStore, PromptMode
from local_llm_translator.providers import local_runtime

Handler = Callable[[httpx.Request], httpx.Response | Awaitable[httpx.Response]]


@asynccontextmanager
async def api_client(
    data_dir: Path, handler: Handler, *, timeout: float = 3, mode: PromptMode = "json_batch",
) -> AsyncIterator[httpx.AsyncClient]:
    store = ConfigStore(data_dir)
    config = store.get()
    config.providers["ollama"].model = "qwen"
    config.providers["ollama"].timeout_sec = timeout
    config.providers["ollama"].prompt_mode = mode
    config.providers["openai_local"].model = "local-test"
    store.save(config)
    app = create_app(transport=httpx.MockTransport(handler), config_store=store)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://gateway.test"
        ) as client:
            yield client


def prompt(request: httpx.Request) -> dict[str, Any]:
    return json.loads(json.loads(request.content)["messages"][-1]["content"])


def answer(items: list[dict[str, str]], *, ollama: bool = True) -> httpx.Response:
    content = '<think>analysis {"items":[]}</think>' + json.dumps({"items": items})
    message = {"content": content}
    if ollama:
        return httpx.Response(200, json={"message": message})
    return httpx.Response(200, json={"choices": [{"message": message}]})


@pytest.mark.asyncio
async def test_xunity_v2_get_and_passthrough_match_contract(data_dir: Path) -> None:
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = prompt(request)
        calls.append(body)
        assert request.url.path == "/api/chat"
        return answer([{"id": item["id"], "text": "译" + item["text"]} for item in reversed(body["items"])])

    async with api_client(data_dir, handler) as client:
        health = await client.get("/healthz")
        assert health.json() == {"status": "ok", "version": "0.2.0", "active_provider": "ollama"}
        response = await client.post("/xunity/title/v2", json={
            "from": "ja", "to": "zh-CN", "texts": ["猫", "", "<b>犬</b>", "猫", " \t ", "12"],
        })
        assert response.status_code == 200
        assert response.json() == {"translations": ["译猫", "", "译<b>犬</b>", "译猫", " \t ", "12"]}
        assert len(calls) == 1 and len(calls[0]["items"]) == 2
        assert calls[0]["source_lang"] == "ja" and calls[0]["target_lang"] == "zh-CN"

        response = await client.get("/xunity/title/get", params={
            "from": "ja", "to": "zh-CN", "text": "猫",
        })
        assert response.status_code == 200
        assert response.headers["content-type"] == "text/plain; charset=utf-8"
        assert response.content == "译猫".encode()
        assert len(calls) == 1
        response = await client.post("/xunity/title/v2", json={
            "source_lang": "ja", "target_lang": "zh-CN", "texts": [],
        })
        assert response.json() == {"translations": []}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "status", "code"),
    [("unavailable", 503, "provider_unavailable"),
     ("timeout", 504, "provider_timeout"),
     ("bad_batch", 502, "invalid_model_output")],
)
async def test_xunity_errors_and_renpy_fallback(
    data_dir: Path, failure: str, status: int, code: str,
) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if failure == "unavailable":
            raise httpx.ConnectError("backend offline", request=request)
        if failure == "timeout":
            await asyncio.sleep(5)
        return answer([{"id": "wrong", "text": "wrong response"}])

    async with api_client(data_dir, handler, timeout=0.12 if failure == "timeout" else 3) as client:
        response = await client.post("/xunity/game/v2", json={
            "from": "ja", "to": "zh-CN", "texts": ["猫", "犬", ""],
        })
        assert response.status_code == status
        assert response.json() == {"detail": {"error_code": code}}
        response = await client.get("/xunity/game/get", params={"from": "ja", "to": "zh-CN", "text": "猫"})
        assert response.status_code == status
        assert "translations" not in response.json()

        response = await client.post("/v1/translate", json={
            "profile": "game", "engine": "renpy", "from": "en", "to": "zh-CN",
            "session_id": "session", "scene": "scene", "items": [{"id": "call-id", "text": "Hello"}],
        })
        assert response.status_code == 200
        assert response.json()["request_id"]
        assert response.json()["items"] == [
            {"id": "call-id", "text": "Hello", "status": "fallback", "error_code": code},
        ]
        assert (await client.get("/admin/cache")).json()["total"] == 0
        latest_log = (await client.get("/admin/logs", params={"limit": 1})).json()["logs"][0]
        assert latest_log["error_code"] == code and latest_log["status"] == "fallback"
        assert latest_log["error"]


@pytest.mark.asyncio
async def test_v1_preserves_successful_items_and_xunity_rejects_partial_batch(data_dir: Path) -> None:
    prompts: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = prompt(request)
        prompts.append(body)
        return answer([
            {"id": item["id"], "text": "正确" if item["text"] == "Pass" else "missing placeholder"}
            for item in body["items"]
        ])

    async with api_client(data_dir, handler) as client:
        body = {
            "profile": "game", "engine": "renpy", "from": "en", "to": "zh-CN",
            "session_id": "s", "scene": "scene", "items": [
                {"id": "9", "text": "Pass", "speaker": "Narrator", "kind": "say"},
                {"id": "8", "text": "Hello [name]", "kind": "say"},
            ],
        }
        result = await client.post("/v1/translate", json=body)
        assert result.json()["items"] == [
            {"id": "9", "text": "正确", "status": "translated", "error_code": None},
            {"id": "8", "text": "Hello [name]", "status": "fallback", "error_code": "placeholder_count"},
        ]
        assert prompts[0]["items"][0]["speaker"] == "Narrator"
        assert prompts[0]["items"][0]["kind"] == "say"
        assert len(prompts[1]["items"]) == 1 and prompts[1]["items"][0]["id"] == "1"

        response = await client.post("/xunity/game/v2", json={
            "from": "en", "to": "zh-CN", "texts": ["Pass", "Hello [name]"],
        })
        assert response.status_code == 502
        assert response.json() == {"detail": {"error_code": "placeholder_count"}}
        assert (await client.get("/admin/cache")).json()["total"] == 2


@pytest.mark.asyncio
async def test_admin_config_switch_glossary_cache_and_model_discovery(data_dir: Path) -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        requested.append(path)
        if path == "/api/tags":
            return httpx.Response(200, json={"models": [{"model": "qwen"}]})
        if path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "local-test"}]})
        items = prompt(request)["items"]
        ollama = path == "/api/chat"
        if not ollama:
            assert path == "/v1/chat/completions"
            assert "response_format" not in json.loads(request.content)
        return answer([
            {"id": item["id"], "text": ("本地 " if ollama else "兼容 ") + item["text"]}
            for item in items
        ], ollama=ollama)

    async with api_client(data_dir, handler) as client:
        assert (await client.get("/openapi.json")).status_code == 200
        assert (await client.get("/admin/providers/ollama/models")).json() == {"models": [{"id": "qwen"}]}
        tested = (await client.post("/admin/providers/openai_local/test")).json()
        assert tested["ok"] and tested["models"] == [{"id": "local-test"}] and tested["error"] is None
        assert (await client.get("/admin/providers/missing/models")).status_code == 404

        body = {"from": "en", "to": "zh-CN", "texts": ["Hero!"]}
        assert (await client.post("/xunity/game/v2", json=body)).json() == {"translations": ["本地 Hero!"]}
        glossary = {"global": [{"source": "Hero", "target": "英雄", "note": "", "locked": True}], "profiles": {}}
        assert (await client.put("/admin/glossary", json=glossary)).json() == glossary
        assert (await client.get("/admin/glossary")).json() == glossary
        assert (await client.post("/xunity/game/v2", json=body)).json() == {"translations": ["本地 英雄!"]}

        config = (await client.get("/admin/config")).json()
        config["active_provider"] = "missing"
        assert (await client.put("/admin/config", json=config)).status_code == 422
        config["active_provider"] = "openai_local"
        config["providers"]["openai_local"]["use_json_schema"] = False
        assert (await client.put("/admin/config", json=config)).json() == config
        assert (await client.get("/healthz")).json()["active_provider"] == "openai_local"
        assert ConfigStore(data_dir).get().active_provider == "openai_local"
        assert (await client.post("/xunity/game/v2", json=body)).json() == {"translations": ["兼容 英雄!"]}

        cache_page = (await client.get("/admin/cache", params={"keyword": "兼容", "limit": 1})).json()
        assert cache_page["total"] == 1 and cache_page["limit"] == 1
        entry_id = cache_page["items"][0]["id"]
        updated = await client.put(f"/admin/cache/{entry_id}", json={"translated_text": "人工 英雄!"})
        assert updated.json()["translated_text"] == "人工 英雄!"
        assert (await client.post("/xunity/game/v2", json=body)).json() == {"translations": ["人工 英雄!"]}
        exported = await client.post("/admin/cache/export")
        assert exported.headers["content-type"] == "application/x-ndjson; charset=utf-8"
        assert exported.headers["content-disposition"] == 'attachment; filename="translations.jsonl"'
        assert "人工 英雄!" in exported.text and len(exported.text.splitlines()) == 3
        assert (await client.delete(f"/admin/cache/{entry_id}")).status_code == 204
        assert (await client.delete(f"/admin/cache/{entry_id}")).status_code == 404
        assert (await client.post("/xunity/game/v2", json=body)).json() == {"translations": ["兼容 英雄!"]}
        assert requested.count("/api/chat") == 2 and requested.count("/v1/chat/completions") == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("ollama", [True, False])
async def test_plain_text_through_every_translation_route(data_dir, ollama) -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/show":
            assert ollama
            return httpx.Response(200, json={"template": "Translate this: {{ .Prompt }}"})
        assert request.url.path == ("/api/chat" if ollama else "/v1/chat/completions")
        body = json.loads(request.content)
        assert "format" not in body and "response_format" not in body
        messages = body["messages"]
        assert [entry["role"] for entry in messages] == (["user"] if ollama else ["system", "user"])
        text = messages[-1]["content"]
        calls.append(text)
        message = {"content": f"<think>test</think>“译 {text}”"}
        return httpx.Response(200, json={"message": message} if ollama else {"choices": [{"message": message}]})

    async with api_client(data_dir, handler, mode="auto") as client:
        if not ollama:
            config = (await client.get("/admin/config")).json()
            config["active_provider"] = "openai_local"
            config["providers"]["openai_local"]["model"] = "Sakura-Auto-Test"
            assert (await client.put("/admin/config", json=config)).status_code == 200
        langs = {"from": "ja", "to": "zh-CN"}
        v2 = await client.post("/xunity/game/v2", json={**langs, "texts": ["A <b>word</b>", "Second"]})
        assert v2.json() == {"translations": ["译 A <b>word</b>", "译 Second"]}
        get = await client.get("/xunity/game/get", params={**langs, "text": "A <b>word</b>"})
        assert get.text == "译 A <b>word</b>"
        result = await client.post("/v1/translate", json={
            **langs, "profile": "game", "items": [{"id": "x", "text": "Third [name]"}],
        })
        assert result.json()["items"] == [
            {"id": "x", "text": "译 Third [name]", "status": "translated", "error_code": None},
        ]
        assert len(calls) == 3 and all("<b>" not in text and "[name]" not in text for text in calls)
        items = (await client.get("/admin/cache")).json()["items"]
        assert {item["prompt_version"] for item in items} == {
            f"1:plain_text_{'raw' if ollama else 'instruct'}",
        }


@pytest.mark.asyncio
async def test_admin_provider_warmup_supports_saved_and_draft_settings(data_dir) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if request.url.path == "/api/chat":
            assert body == {
                "model": "draft-ollama", "messages": [], "stream": False,
                "keep_alive": "25m", "options": {"num_gpu": 0},
            }
            return httpx.Response(200, json={"done": True, "done_reason": "load"})
        assert request.url.path == "/v1/chat/completions" and body["model"] == "local-test"
        assert body["max_tokens"] == 1 and "response_format" not in body
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    async with api_client(data_dir, handler) as client:
        config = (await client.get("/admin/config")).json()
        draft = {**config["providers"]["ollama"], "model": "draft-ollama", "keep_alive": "25m", "num_gpu": 0}
        for provider, model, body in (("ollama", "draft-ollama", draft), ("openai_local", "local-test", None)):
            response = await client.post(f"/admin/providers/{provider}/warmup", json=body)
            assert response.status_code == 200
            result = response.json()
            assert result["ok"] and result["model"] == model and result["latency_ms"] >= 0
            assert result["detail"] and result["error"] is None
        assert (await client.post("/admin/providers/missing/warmup")).status_code == 404
        assert ConfigStore(data_dir).get().providers["ollama"].model == "qwen"


@pytest.mark.asyncio
async def test_runtime_start_only_launches_when_loopback_is_unreachable(data_dir, monkeypatch) -> None:
    executable = data_dir / "ollama.exe"
    launched = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/tags" and request.url.host == "127.0.0.1"
        if request.url.port == 11436:
            return httpx.Response(200, json={"other_service": True})
        if not launched:
            raise httpx.ConnectError("connection refused", request=request)
        return httpx.Response(200, json={"models": []})

    def launch(path: Path, address: str):
        launched.append((path, address))
        return SimpleNamespace(poll=lambda: None)

    monkeypatch.setattr(local_runtime, "find_ollama", lambda: executable)
    monkeypatch.setattr(local_runtime, "_launch", launch)
    async with api_client(data_dir, handler) as client:
        route = "/admin/runtime/ollama/start"
        for refused in ("http://192.168.0.1:11434", "http://127.0.0.1:11434/not-ollama"):
            assert (await client.post(route, json={"base_url": refused})).status_code == 400
        occupied = await client.post(route, json={"base_url": "http://127.0.0.1:11436"})
        assert not occupied.json()["ok"] and launched == []
        first = await client.post(route, json={"base_url": "http://localhost:11435"})
        assert first.json()["ok"] and first.json()["started"]
        config = (await client.get("/admin/config")).json()
        config["providers"]["ollama"]["base_url"] = "http://127.0.0.1:11435"
        assert (await client.put("/admin/config", json=config)).status_code == 200
        again = await client.post(route)
        assert again.json()["ok"] and not again.json()["started"]
        assert launched == [(executable, "127.0.0.1:11435")]
