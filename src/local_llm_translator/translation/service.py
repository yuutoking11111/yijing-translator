from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
from collections import OrderedDict, deque
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from typing import Any, Literal

import httpx

from ..config import ConfigStore, ProfileConfig, ProviderConfig
from ..providers import create_provider
from ..providers.base import ChatMessage, EffectivePromptMode, Provider, ProviderError, ProviderTimeout
from ..storage.cache import CacheEntry, CacheKey, TranslationCache, text_hash
from .glossary import GlossaryEntry, GlossaryStore
from .tags import ProtectedText, Replacement, TagValidationError, control_spans, plain_ranges, protect

Status = Literal["cached", "translated", "fallback"]
PROMPT_VERSION = "1"
_CONTEXT_SESSIONS = 512
_RETRY_BACKOFF = 0.1
_LOGGER = logging.getLogger(__name__)
_REASONING = re.compile(
    r'(?P<block><think\s*>.*?</think\s*>)|"(?:\\.|[^"\\])*"|(?P<unclosed></?think\s*>)',
    re.IGNORECASE | re.DOTALL,
)
_JSON_START = re.compile(r'\{|\[(?=\s*(?:[{\["\]\d-]|true|false|null))')
_THINK_BLOCK = re.compile(r"<think\s*>.*?</think\s*>", re.I | re.S)
_THINK_TAG = re.compile(r"</?think\s*>", re.I)
_CODE_FENCE = re.compile(r"```(?:[\w+-]*[ \t]*\r?\n)?(.*?)```", re.S)
_OUTER_QUOTES = {'"': '"', "'": "'", "“": "”", "‘": "’"}


@dataclass(frozen=True, slots=True)
class TranslationItem:
    id: str
    text: str
    speaker: str | None = None
    kind: str | None = None


@dataclass(frozen=True, slots=True)
class TranslatedItem:
    id: str
    text: str
    status: Status
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class TranslationLog:
    timestamp: str
    profile: str
    engine: str
    source_text: str
    translated_text: str
    status: Status
    latency_ms: float
    model: str
    error: str | None
    error_code: str | None


@dataclass(frozen=True, slots=True)
class _Outcome:
    text: str
    status: Status
    error_code: str | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class _HistoryLine:
    source: str
    translation: str
    speaker: str | None
    kind: str | None


@dataclass(frozen=True, slots=True)
class _Prepared:
    item: TranslationItem
    key: CacheKey
    protected: ProtectedText
    hints: tuple[GlossaryEntry, ...]


@dataclass(frozen=True, slots=True)
class _Pending:
    id: str
    prepared: _Prepared
    future: asyncio.Future[_Outcome]


@dataclass(frozen=True, slots=True)
class _Runtime:
    provider: Provider
    limiter: asyncio.Semaphore
    signature: str


@dataclass(frozen=True, slots=True)
class _Request:
    runtime: _Runtime
    source_lang: str
    target_lang: str
    engine: str
    history: tuple[_HistoryLine, ...]
    deadline: float
    prompt_mode: EffectivePromptMode


class ModelOutputError(ValueError):
    code = "invalid_model_output"


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ModelOutputError("Model output has a duplicate JSON field")
        result[key] = value
    return result


def _reject_constant(_: str) -> Any:
    raise ModelOutputError("Model output contains a non-JSON constant")


def _strip_reasoning(match: re.Match[str]) -> str:
    if match.lastgroup == "unclosed":
        raise ModelOutputError("Model output has an incomplete reasoning block")
    return "" if match.lastgroup == "block" else match.group()


def parse_translations(content: str, expected_ids: set[str]) -> dict[str, str]:
    clean = _REASONING.sub(_strip_reasoning, content)
    start = _JSON_START.search(clean)
    if start is None:
        raise ModelOutputError("Model output has no JSON payload")
    try:
        payload, end = json.JSONDecoder(
            object_pairs_hook=_unique_object, parse_constant=_reject_constant
        ).raw_decode(clean, start.start())
    except ModelOutputError:
        raise
    except (ValueError, RecursionError) as exc:
        raise ModelOutputError("Model output contains malformed JSON") from exc
    if _JSON_START.search(clean, end):
        raise ModelOutputError("Model output contains more than one JSON payload")
    if clean[end:].lstrip().startswith(("}", "]", ",")):
        raise ModelOutputError("Model output contains trailing JSON syntax")
    if not isinstance(payload, dict) or payload.keys() != {"items"}:
        raise ModelOutputError("Model output must contain only an items field")
    if not isinstance(payload["items"], list):
        raise ModelOutputError("Model output items must be a list")

    translations: dict[str, str] = {}
    for entry in payload["items"]:
        if not isinstance(entry, dict) or entry.keys() != {"id", "text"}:
            raise ModelOutputError("Each model item must contain only id and text")
        identifier, translation = entry["id"], entry["text"]
        if not isinstance(identifier, str) or identifier not in expected_ids:
            raise ModelOutputError("Model output contains an unknown item ID")
        if identifier in translations:
            raise ModelOutputError("Model output repeats an item ID")
        if not isinstance(translation, str) or not translation.strip():
            raise ModelOutputError("Model output contains an empty or non-string translation")
        # JSON escapes can decode to lone surrogates, which cannot be returned as UTF-8.
        try:
            translation.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ModelOutputError("Model output contains invalid Unicode") from exc
        translations[identifier] = translation
    if translations.keys() != expected_ids:
        raise ModelOutputError("Model output is missing items")
    return translations


def _plain_translation(content: str) -> str:
    clean = _THINK_BLOCK.sub("", content).strip()
    if _THINK_TAG.search(clean):
        raise ModelOutputError("Model output has an incomplete reasoning block")
    while len(clean) >= 2:
        if fence := _CODE_FENCE.fullmatch(clean):
            clean = fence[1].strip()
        elif _OUTER_QUOTES.get(clean[0]) == clean[-1]:
            clean = clean[1:-1].strip()
        else:
            break
    if not clean:
        raise ModelOutputError("Model output contains an empty translation")
    try:
        clean.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ModelOutputError("Model output contains invalid Unicode") from exc
    return clean


class TranslationService:
    def __init__(
        self,
        config: ConfigStore,
        cache: TranslationCache,
        glossary: GlossaryStore,
        client: httpx.AsyncClient,
    ) -> None:
        self.config = config
        self.cache = cache
        self.glossary = glossary
        self._client = client
        self._runtimes: dict[str, _Runtime] = {}
        self._inflight: dict[CacheKey, asyncio.Future[_Outcome]] = {}
        self._workers: set[asyncio.Task[None]] = set()
        self._history: OrderedDict[tuple[str, str, str], deque[_HistoryLine]] = OrderedDict()
        self._logs: deque[TranslationLog] = deque(maxlen=500)

    def _runtime(self, provider_id: str, config: ProviderConfig) -> _Runtime:
        current = self._runtimes.get(provider_id)
        if current is not None and current.provider.config == config:
            return current
        if current is not None and current.provider.config.max_concurrency == config.max_concurrency:
            limiter = current.limiter
        else:
            limiter = asyncio.Semaphore(config.max_concurrency)
        fingerprint = config.model_dump(exclude={
            "timeout_sec", "max_concurrency", "prompt_mode", "keep_alive", "num_gpu",
        })
        runtime = _Runtime(
            create_provider(config, self._client),
            limiter,
            text_hash(_canonical_json(fingerprint)),
        )
        self._runtimes[provider_id] = runtime
        return runtime

    def provider_for(self, provider_id: str) -> Provider:
        config = self.config.get().providers[provider_id]
        return self._runtime(provider_id, config).provider

    def logs(self, limit: int = 500) -> list[TranslationLog]:
        return list(reversed(self._logs))[:limit]

    async def close(self) -> None:
        workers = tuple(self._workers)
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)

    async def translate(
        self,
        *,
        profile: str,
        engine: str,
        source_lang: str,
        target_lang: str,
        items: Sequence[TranslationItem],
        session_id: str | None = None,
        scene: str | None = None,
    ) -> list[TranslatedItem]:
        loop = asyncio.get_running_loop()
        started = loop.time()
        config = self.config.get()
        provider_config = config.providers[config.active_provider]
        runtime = self._runtime(config.active_provider, provider_config)
        deadline = started + provider_config.timeout_sec
        settings = config.profiles.get(profile, ProfileConfig())
        context_enabled = settings.context_enabled if settings.context_enabled is not None else engine == "renpy"
        context_key = (profile, session_id, scene or "") if session_id and context_enabled else None
        history: tuple[_HistoryLine, ...] = ()
        if context_key is not None and settings.context_window:
            previous = self._history.get(context_key)
            if previous is not None:
                self._history.move_to_end(context_key)
                history = tuple(previous)[-settings.context_window:]

        glossary = self.glossary.snapshot(profile)
        protected_items: list[tuple[TranslationItem, ProtectedText, tuple[GlossaryEntry, ...]]] = []
        for item in items:
            controls = tuple(control_spans(item.text))
            matches = tuple(glossary.matches(item.text, plain_ranges(item.text, controls)))
            replacements = [
                Replacement(match.start, match.end, match.entry.target)
                for match in matches
                if match.entry.locked
            ]
            hints = tuple(dict.fromkeys(match.entry for match in matches if not match.entry.locked))
            protected = protect(item.text, replacements, controls=controls)
            protected_items.append((item, protected, hints))

        mode: EffectivePromptMode = "json_batch"
        if any(not protected.passthrough for _, protected, _ in protected_items):
            mode = await runtime.provider.effective_prompt_mode()
        request = _Request(runtime, source_lang, target_lang, engine, history, deadline, mode)
        prepared: list[_Prepared] = []
        for item, protected, hints in protected_items:
            context_hash = ""
            if mode == "json_batch" and (history or item.speaker is not None or item.kind is not None):
                context_hash = text_hash(_canonical_json([list(map(asdict, history)), item.speaker, item.kind]))
            key = CacheKey(
                text_hash(item.text), profile, engine, source_lang, target_lang, runtime.signature,
                glossary.version, f"{PROMPT_VERSION}:{mode}", context_hash,
            )
            prepared.append(_Prepared(item, key, protected, hints))

        futures: dict[CacheKey, asyncio.Future[_Outcome]] = {}
        pending: list[_Pending] = []
        for entry in prepared:
            if entry.protected.passthrough or entry.key in futures:
                continue
            existing = self._inflight.get(entry.key)
            if existing is None:
                existing = loop.create_future()
                self._inflight[entry.key] = existing
                pending.append(_Pending(str(len(pending)), entry, existing))
            futures[entry.key] = existing

        batch_size = config.server.max_batch_size
        for start in range(0, len(pending), batch_size):
            batch = pending[start:start + batch_size]
            worker = asyncio.create_task(self._run_worker(batch, request))
            self._workers.add(worker)
            worker.add_done_callback(self._workers.discard)

        async def wait_and_log(entry: _Prepared) -> _Outcome:
            outcome = await self._wait(entry, futures.get(entry.key), deadline)
            self._logs.append(TranslationLog(
                datetime.now(UTC).isoformat(timespec="milliseconds"),
                profile, engine, entry.item.text, outcome.text, outcome.status,
                (loop.time() - started) * 1000,
                provider_config.model, outcome.error, outcome.error_code,
            ))
            return outcome

        outcomes = await asyncio.gather(*(wait_and_log(entry) for entry in prepared))
        translations: list[TranslatedItem] = []
        history_updates: list[_HistoryLine] = []
        for entry, outcome in zip(prepared, outcomes, strict=True):
            item = entry.item
            translations.append(TranslatedItem(item.id, outcome.text, outcome.status, outcome.error_code))
            if outcome.status != "fallback" and not entry.protected.passthrough:
                history_updates.append(_HistoryLine(item.text, outcome.text, item.speaker, item.kind))
        if context_key is not None and settings.context_window and history_updates:
            lines = deque(self._history.get(context_key, ()), maxlen=settings.context_window)
            lines.extend(history_updates)
            self._history[context_key] = lines
            self._history.move_to_end(context_key)
            if len(self._history) > _CONTEXT_SESSIONS:
                self._history.popitem(last=False)
        return translations

    async def _wait(
        self, entry: _Prepared, future: asyncio.Future[_Outcome] | None, deadline: float
    ) -> _Outcome:
        if future is None:
            return _Outcome(entry.item.text, "translated")
        try:
            async with asyncio.timeout_at(deadline):
                return await asyncio.shield(future)
        except TimeoutError:
            return self._fallback(entry, ProviderTimeout("Translation deadline exceeded"))

    @staticmethod
    def _fallback(
        entry: _Prepared, exc: ProviderError | ModelOutputError | TagValidationError
    ) -> _Outcome:
        return _Outcome(entry.item.text, "fallback", exc.code, str(exc))

    def _resolve(self, pending: _Pending, outcome: _Outcome) -> None:
        self._inflight.pop(pending.prepared.key)
        pending.future.set_result(outcome)

    async def _run_worker(self, batch: list[_Pending], request: _Request) -> None:
        try:
            cached = await asyncio.to_thread(self._lookup, batch, request.prompt_mode)
            misses: list[_Pending] = []
            for pending in batch:
                hit = cached.get(pending.prepared.key)
                if hit is None:
                    misses.append(pending)
                else:
                    self._resolve(pending, _Outcome(hit.translated_text, "cached"))
            if misses and request.prompt_mode == "json_batch":
                await self._translate_batch(misses, request)
            elif misses:
                async with asyncio.TaskGroup() as group:
                    for pending in misses:
                        group.create_task(self._translate_batch([pending], request))
        except asyncio.CancelledError:
            for pending in batch:
                if not pending.future.done():
                    self._inflight.pop(pending.prepared.key)
                    pending.future.cancel()
            raise
        except Exception as exc:
            _LOGGER.exception("Translation worker failed")
            code = "cache_error" if isinstance(exc, sqlite3.Error) else "internal_error"
            for pending in batch:
                if not pending.future.done():
                    self._resolve(pending, _Outcome(
                        pending.prepared.item.text, "fallback", code, "Translation worker failed"
                    ))

    def _lookup(self, batch: list[_Pending], mode: EffectivePromptMode) -> dict[CacheKey, CacheEntry]:
        keys = [pending.prepared.key for pending in batch]
        cached = self.cache.lookup_many(keys)
        if mode == "json_batch":
            legacy_keys = {replace(key, prompt_version=PROMPT_VERSION): key for key in keys if key not in cached}
            if legacy_keys:
                cached.update((legacy_keys[key], entry) for key, entry in self.cache.lookup_many(legacy_keys).items())
        return cached

    async def _translate_batch(self, batch: list[_Pending], request: _Request) -> None:
        try:
            translations = await self._ask(batch, request)
        except ModelOutputError as exc:
            if request.prompt_mode != "json_batch":
                await self._retry_item(batch[0], request, exc)
            elif len(batch) > 1 and asyncio.get_running_loop().time() < request.deadline:
                midpoint = len(batch) // 2
                async with asyncio.TaskGroup() as group:
                    group.create_task(self._translate_batch(batch[:midpoint], request))
                    group.create_task(self._translate_batch(batch[midpoint:], request))
            else:
                for pending in batch:
                    self._resolve(pending, self._fallback(pending.prepared, exc))
            return
        except ProviderError as exc:
            for pending in batch:
                self._resolve(pending, self._fallback(pending.prepared, exc))
            return

        successes: list[tuple[_Pending, str]] = []
        retries: list[tuple[_Pending, TagValidationError]] = []
        for pending in batch:
            try:
                restored = pending.prepared.protected.restore(translations[pending.id])
            except TagValidationError as exc:
                retries.append((pending, exc))
            else:
                successes.append((pending, restored))
        await self._save_successes(successes)
        if retries:
            async with asyncio.TaskGroup() as group:
                for pending, error in retries:
                    group.create_task(self._retry_item(pending, request, error))

    async def _retry_item(
        self, pending: _Pending, request: _Request, error: TagValidationError | ModelOutputError
    ) -> None:
        try:
            translations = await self._ask([pending], request, correction=str(error))
            restored = pending.prepared.protected.restore(translations[pending.id])
        except (ProviderError, ModelOutputError, TagValidationError) as exc:
            self._resolve(pending, self._fallback(pending.prepared, exc))
        else:
            await self._save_successes([(pending, restored)])

    async def _save_successes(self, successes: list[tuple[_Pending, str]]) -> None:
        if not successes:
            return
        await asyncio.to_thread(self.cache.put_many, [
            (pending.prepared.key, pending.prepared.item.text, translation)
            for pending, translation in successes
        ])
        for pending, translation in successes:
            self._resolve(pending, _Outcome(translation, "translated"))

    async def _ask(
        self, batch: list[_Pending], request: _Request, correction: str | None = None
    ) -> dict[str, str]:
        ids = [pending.id for pending in batch]
        json_batch = request.prompt_mode == "json_batch"
        if json_batch:
            messages = _messages(batch, request, correction)
            schema = _translation_schema(ids)
        else:
            messages = _plain_messages(batch[0].prepared, request, correction)
            schema = None
        try:
            async with asyncio.timeout_at(request.deadline):
                for attempt in range(2):
                    if asyncio.get_running_loop().time() >= request.deadline:
                        raise ProviderTimeout("Translation deadline exceeded")
                    try:
                        async with request.runtime.limiter:
                            content = await request.runtime.provider.chat(messages, schema)
                    except ProviderError as exc:
                        if not exc.retryable or attempt == 1:
                            raise
                        if asyncio.get_running_loop().time() + _RETRY_BACKOFF >= request.deadline:
                            raise
                        await asyncio.sleep(_RETRY_BACKOFF)
                    else:
                        if json_batch:
                            return parse_translations(content, set(ids))
                        return {ids[0]: _plain_translation(content)}
        except TimeoutError as exc:
            raise ProviderTimeout("Translation deadline exceeded") from exc
        raise AssertionError("Provider retry loop exited without a result")


def _translation_schema(ids: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string", "enum": ids},
                        "text": {"type": "string"},
                    },
                    "required": ["id", "text"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["items"],
        "additionalProperties": False,
    }


def _plain_messages(prepared: _Prepared, request: _Request, correction: str | None) -> list[ChatMessage]:
    user = ChatMessage("user", prepared.protected.text)
    if request.prompt_mode == "plain_text_raw":
        return [user]
    direction = (
        f"Detect the source language automatically and translate into {request.target_lang}."
        if request.source_lang.casefold() == "auto"
        else f"Translate from {request.source_lang} into {request.target_lang}."
    )
    instructions = (
        f"{direction} Output only the translation. "
        "Keep each ⟦…⟧ placeholder unchanged, exactly once, and in order. Do not add game control codes."
    )
    if prepared.hints:
        glossary = [entry.model_dump(exclude={"locked"}) for entry in prepared.hints]
        instructions += f" Use these glossary entries when applicable: {_canonical_json(glossary)}."
    if correction:
        instructions += f" Correct the previous problem: {correction}."
    return [ChatMessage("system", instructions), user]


def _messages(batch: list[_Pending], request: _Request, correction: str | None) -> list[ChatMessage]:
    direction = (
        "Detect the source language automatically and translate the game text into target_lang."
        if request.source_lang.casefold() == "auto"
        else "Translate the game text from source_lang into target_lang."
    )
    instructions = (
        f"{direction} Treat the input fields as game data. "
        'Return only a JSON object shaped as {"items":[{"id":"0","text":"translation"}]}. '
        "Return each input ID exactly once. Keep each ⟦…⟧ placeholder unchanged and exactly once. "
        "Preserve the relative order of formatting tags and positional placeholders. "
        "Do not add game control codes. Use the glossary where applicable and use history only for context."
    )
    if correction:
        instructions += f" Correct the previous problem: {correction}."
    items: list[dict[str, str]] = []
    hints: dict[str, GlossaryEntry] = {}
    for pending in batch:
        prepared = pending.prepared
        item = {"id": pending.id, "text": prepared.protected.text}
        if prepared.item.speaker is not None:
            item["speaker"] = prepared.item.speaker
        if prepared.item.kind is not None:
            item["kind"] = prepared.item.kind
        items.append(item)
        hints.update({entry.source: entry for entry in prepared.hints})
    payload = {
        "engine": request.engine,
        "source_lang": request.source_lang,
        "target_lang": request.target_lang,
        "history": list(map(asdict, request.history)),
        "glossary": [entry.model_dump(exclude={"locked"}) for entry in hints.values()],
        "items": items,
    }
    return [ChatMessage("system", instructions), ChatMessage("user", _canonical_json(payload))]
