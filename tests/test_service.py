import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest

from local_llm_translator.config import ConfigStore, PromptMode
from local_llm_translator.storage.cache import CacheKey, TranslationCache
from local_llm_translator.translation.glossary import GlossaryConfig, GlossaryEntry, GlossaryStore
from local_llm_translator.translation.service import (
    ModelOutputError,
    TranslatedItem,
    TranslationItem,
    TranslationService,
    parse_translations,
)

Handler = Callable[[httpx.Request], httpx.Response | Awaitable[httpx.Response]]


@asynccontextmanager
async def make_service(
    path: Path, handler: Handler, *, timeout: float = 3, concurrency: int = 1,
    mode: PromptMode = "json_batch",
) -> AsyncIterator[TranslationService]:
    config = ConfigStore(path)
    settings = config.get()
    settings.providers["ollama"].model = "test"
    settings.providers["ollama"].timeout_sec = timeout
    settings.providers["ollama"].max_concurrency = concurrency
    settings.providers["ollama"].prompt_mode = mode
    config.save(settings)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        service = TranslationService(
            config, TranslationCache(path / "cache.db"), GlossaryStore(path), client
        )
        try:
            yield service
        finally:
            await service.close()


def prompt(request: httpx.Request) -> dict[str, Any]:
    return json.loads(json.loads(request.content)["messages"][-1]["content"])


def send_result(items: list[dict[str, str]], *, reasoning: bool = False) -> httpx.Response:
    content = json.dumps({"items": items}, ensure_ascii=False)
    if reasoning:
        content = (
            '<think>\n{"items":[{"id":"reasoning","text":"wrong"}]}\n</think>\n'
            f"Here is the result.\n```json\n{content}\n```"
        )
    return httpx.Response(200, json={"message": {"content": content}})


async def translate(
    service: TranslationService, *texts: str, engine: str = "unity", profile: str = "game",
    session: str | None = None, scene: str | None = None,
) -> list[TranslatedItem]:
    return await service.translate(
        profile=profile, engine=engine, source_lang="en", target_lang="zh-CN",
        items=[TranslationItem(f"caller-{index}", text) for index, text in enumerate(texts)],
        session_id=session, scene=scene,
    )


@pytest.mark.parametrize("payload", [
    '{"items":[{"id":"0","text":"ok"},{"id":"0","text":"duplicate"}]}',
    '{"items":[{"id":"0","text":"ok"},{"id":"2","text":"unknown"}]}',
    '{"items":[{"id":0,"text":"numeric ID"}]}',
    '{"items":[{"id":"0","text":" "},{"id":"1","text":"ok"}]}',
    '{"items":[{"id":"0","text":"missing other ID"}]}',
    '{"items":[{"id":"0","text":"ok","text":"duplicate key"}]}',
    '{"items":[{"id":"0","text":"ok","extra":true}]}',
    '{"items":[{"id":"0","text":NaN}]}',
    '{"items":[{"id":"0","text":"\\ud800"},{"id":"1","text":"ok"}]}',
    '[{"items":[{"id":"0","text":"ok"},{"id":"1","text":"ok"}]}]',
    '{outer: {"items":[{"id":"0","text":"ok"},{"id":"1","text":"ok"}]}}',
    '{"items":[{"id":"0","text":"ok"},{"id":"1","text":"ok"}]}]',
    '{"items":[{"id":"0","text":"ok"},{"id":"1","text":"ok"}]} {}',
    '<think>{"items":[{"id":"0","text":"ok"},{"id":"1","text":"ok"}]}',
])
def test_parser_rejects_invalid_json_items(payload: str) -> None:
    with pytest.raises(ModelOutputError):
        parse_translations(payload, {"0", "1"})


def test_reasoning_removal_does_not_change_json_string_values() -> None:
    payload = (
        '<think>{"items":[]}</think>\n'
        '{"items":[{"id":"0","text":"<think>literal</think>"}]}'
    )
    assert parse_translations(payload, {"0"}) == {"0": "<think>literal</think>"}


@pytest.mark.asyncio
async def test_reasoning_reordered_ids_cache_and_passthrough(data_dir: Path) -> None:
    requests: list[list[dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        items = prompt(request)["items"]
        requests.append(items)
        return send_result([
            {"id": item["id"], "text": "译" + item["text"]} for item in reversed(items)
        ], reasoning=True)

    async with make_service(data_dir, handler) as service:
        result = await translate(service, "One", "", "Two {1:N0}", "One", " 42 ", r"{w}\n")
        assert [item.id for item in result] == [f"caller-{index}" for index in range(6)]
        assert [item.text for item in result] == ["译One", "", "译Two {1:N0}", "译One", " 42 ", r"{w}\n"]
        assert all(item.status == "translated" for item in result)
        assert len(requests) == 1 and len(requests[0]) == 2
        cached = await translate(service, "One")
        assert cached[0].status == "cached"
        assert len(requests) == 1
        assert service.cache.search("One").items[0].hit_count == 1
        assert service.logs(1)[0].model == "test"


@pytest.mark.asyncio
async def test_split_malformed_batch_and_retry_only_invalid_placeholders(data_dir: Path) -> None:
    batches: list[tuple[str, ...]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        items = prompt(request)["items"]
        batch = tuple(item["id"] for item in items)
        batches.append(batch)
        if len(batch) > 1:
            return send_result([{"id": batch[0], "text": "missing second ID"}])
        if batch == ("0",) and batches.count(batch) == 1:
            return send_result([{"id": "0", "text": "lost my placeholder"}])
        return send_result([{"id": item["id"], "text": "译" + item["text"]} for item in items])

    async with make_service(data_dir, handler) as service:
        result = await translate(service, "One [hero]", "Two")
        assert [item.text for item in result] == ["译One [hero]", "译Two"]
        assert batches[0] == ("0", "1")
        assert batches.count(("0",)) == 2 and batches.count(("1",)) == 1
        assert service.cache.search().total == 2


@pytest.mark.asyncio
async def test_successful_sibling_is_returned_when_tag_retry_times_out(data_dir: Path) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        items = prompt(request)["items"]
        if len(items) == 1:
            await asyncio.sleep(5)
        return send_result([
            {"id": item["id"], "text": "正确" if item["id"] == "0" else "missing tag"}
            for item in items
        ])

    async with make_service(data_dir, handler, timeout=0.3) as service:
        good, failed = await translate(service, "One", "Two [hero]")
        assert (good.status, good.text) == ("translated", "正确")
        assert (failed.status, failed.text, failed.error_code) == (
            "fallback", "Two [hero]", "provider_timeout"
        )
        assert service.cache.search().total == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [429, 503, "connect", "timeout"])
async def test_transient_retry(failure: int | str, data_dir: Path) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            if failure == "connect":
                raise httpx.ConnectError("transient", request=request)
            if failure == "timeout":
                raise httpx.ReadTimeout("transient", request=request)
            assert isinstance(failure, int)
            return httpx.Response(failure)
        return send_result([{"id": "0", "text": "已恢复"}])

    async with make_service(data_dir, handler) as service:
        assert (await translate(service, "Hello"))[0].text == "已恢复"
        assert calls == 2


@pytest.mark.asyncio
async def test_inflight_reuse_survives_waiter_cancellation_and_limits_concurrency(data_dir: Path) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    calls: list[str] = []
    peak = active = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal peak, active
        items = prompt(request)["items"]
        calls.extend(item["text"] for item in items)
        active += 1
        peak = max(active, peak)
        entered.set()
        try:
            await release.wait()
            await asyncio.sleep(0)
            return send_result([{"id": item["id"], "text": "译" + item["text"]} for item in items])
        finally:
            active -= 1

    async with make_service(data_dir, handler) as service:
        first = asyncio.create_task(translate(service, "One"))
        await asyncio.wait_for(entered.wait(), timeout=1)
        second = asyncio.create_task(translate(service, "One"))
        third = asyncio.create_task(translate(service, "Two"))
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        release.set()
        same, other = await asyncio.gather(second, third)
        assert same[0].text == "译One" and other[0].text == "译Two"
        assert calls == ["One", "Two"] and peak == 1


@pytest.mark.asyncio
async def test_context_slides_by_profile_session_scene_and_unity_ignores_it(data_dir: Path) -> None:
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        data = prompt(request)
        calls.append(data)
        return send_result([{"id": item["id"], "text": "译" + item["text"]} for item in data["items"]])

    async with make_service(data_dir, handler) as service:
        for index in range(8):
            await translate(service, f"Line {index}", engine="renpy", session="session", scene="scene")
        assert [entry["source"] for entry in calls[-1]["history"]] == [
            f"Line {index}" for index in range(1, 7)
        ]
        result = await translate(service, "Line 0", engine="renpy", session="session", scene="scene")
        assert result[0].status == "translated"
        result = await translate(service, "Line 0", engine="renpy", session="session", scene="other")
        assert result[0].status == "cached"

        await translate(service, "Other session", engine="renpy", session="new", scene="scene")
        assert calls[-1]["history"] == []
        await translate(service, "Other profile", engine="renpy", profile="new",
                        session="session", scene="scene")
        assert calls[-1]["history"] == []
        await translate(service, "Unity line", session="session", scene="scene")
        assert calls[-1]["history"] == []
        result = await translate(service, "Unity line", session="other", scene="other")
        assert result[0].status == "cached"


@pytest.mark.asyncio
async def test_locked_glossary_hints_and_version_invalidate_cache(data_dir: Path) -> None:
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        data = prompt(request)
        calls.append(data)
        return send_result([{"id": item["id"], "text": "到达" + item["text"]} for item in data["items"]])

    async with make_service(data_dir, handler) as service:
        city = GlossaryEntry(source="New York", target="纽约", locked=True)
        ship = GlossaryEntry(source="Ship", target="飞船", note="vehicle")
        service.glossary.save(GlossaryConfig(global_entries=[city, ship]))
        first = await translate(service, "New York by Ship [NewYork]")
        assert first[0].text == "到达纽约 by Ship [NewYork]"
        assert "New York" not in calls[0]["items"][0]["text"]
        assert calls[0]["glossary"] == [{"source": "Ship", "target": "飞船", "note": "vehicle"}]
        assert (await translate(service, "New York by Ship [NewYork]"))[0].status == "cached"
        another_city = GlossaryEntry(source="New York", target="新约克", locked=True)
        service.glossary.save(GlossaryConfig(global_entries=[ship], profiles={"game": [another_city]}))
        assert (await translate(service, "New York by Ship [NewYork]"))[0].text == (
            "到达新约克 by Ship [NewYork]"
        )
        assert len(calls) == 2


@pytest.mark.asyncio
async def test_log_ring_is_capped(data_dir: Path) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        raise AssertionError("Passthrough text must skip the provider")

    async with make_service(data_dir, handler) as service:
        await translate(service, *(str(value) for value in range(505)))
        logs = service.logs()
        assert len(logs) == 500
        assert (logs[0].source_text, logs[-1].source_text) == ("504", "5")


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", [True, False])
async def test_plain_text_translates_individually_and_retries_invalid_output(data_dir, raw) -> None:
    seen: dict[str, int] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/show":
            return httpx.Response(200, json={"template": "{{ .Prompt }}" if raw else "{{ .System }}"})
        body = json.loads(request.content)
        assert "format" not in body
        messages = body["messages"]
        assert [message["role"] for message in messages] == (["user"] if raw else ["system", "user"])
        text = messages[-1]["content"]
        seen[text] = seen.get(text, 0) + 1
        assert "Hero" not in text and "<b>" not in text and "[player]" not in text
        if text.startswith("Hi") and seen[text] == 1:
            content = "Lost placeholders"
        elif text.startswith("Wrong") and seen[text] == 1:
            content = "<think>unfinished"
        else:
            content = '<think>ignore this</think>\n```text\n"译 ' + text + '"\n```'
            if not raw and seen[text] == 2:
                assert "Correct the previous problem" in messages[0]["content"]
        return httpx.Response(200, json={"message": {"content": content}})

    async with make_service(data_dir, handler, mode="plain_text") as service:
        service.glossary.save(GlossaryConfig(global_entries=[GlossaryEntry(source="Hero", target="英雄", locked=True)]))
        texts = ("Hi <b>Hero</b> [player]", "Solo", "Wrong first response")
        expected = ["译 Hi <b>英雄</b> [player]", "译 Solo", "译 Wrong first response"]
        results = await translate(service, *texts)
        assert [item.text for item in results] == expected
        assert sorted(seen.values()) == [1, 2, 2]
        assert [item.status for item in await translate(service, *texts)] == ["cached"] * 3
        assert {entry.prompt_version for entry in service.cache.search().items} == {
            f"1:plain_text_{'raw' if raw else 'instruct'}",
        }


@pytest.mark.asyncio
async def test_prompt_mode_switch_isolated_and_legacy_json_cache_can_be_reused(data_dir) -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/show":
            return httpx.Response(200, json={"template": "{{ .Messages }}"})
        body = json.loads(request.content)
        if "format" in body:
            calls.append("json_batch")
            return send_result([{"id": "0", "text": "JSON 译文"}])
        calls.append("plain_text_instruct")
        assert body["messages"][-1]["content"] == "Hello"
        return httpx.Response(200, json={"message": {"content": "纯文本译文"}})

    async with make_service(data_dir, handler, mode="auto") as service:
        assert (await translate(service, "Hello"))[0].text == "JSON 译文"
        entry = service.cache.search().items[0]
        assert entry.prompt_version == "1:json_batch"
        key = CacheKey(**{name: getattr(entry, name) for name in CacheKey.__dataclass_fields__})
        service.cache.put(replace(key, prompt_version="1"), entry.source_text, "旧缓存译文")
        assert service.cache.delete(entry.id)

        config = service.config.get()
        config.providers["ollama"].prompt_mode = "plain_text"
        service.config.save(config)
        assert (await translate(service, "Hello"))[0].text == "纯文本译文"
        config.providers["ollama"].prompt_mode = "json_batch"
        service.config.save(config)
        assert (await translate(service, "Hello"))[0] == TranslatedItem("caller-0", "旧缓存译文", "cached")
        assert calls == ["json_batch", "plain_text_instruct"]


@pytest.mark.asyncio
async def test_plain_text_applies_one_deadline_across_semaphore_waits(data_dir) -> None:
    calls = []

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/show":
            return httpx.Response(200, json={"template": "{{ .Prompt }}"})
        text = json.loads(request.content)["messages"][0]["content"]
        calls.append(text)
        if text == "Slow":
            await asyncio.sleep(5)
        return httpx.Response(200, json={"message": {"content": "成功"}})

    async with make_service(data_dir, handler, mode="plain_text", timeout=0.4) as service:
        good, slow, queued = await translate(service, "Quick", "Slow", "Queued")
        assert (good.text, good.status) == ("成功", "translated")
        assert [slow.error_code, queued.error_code] == ["provider_timeout", "provider_timeout"]
        assert calls == ["Quick", "Slow"] and service.cache.search().total == 1
