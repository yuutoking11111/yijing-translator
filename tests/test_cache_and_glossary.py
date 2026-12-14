import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from local_llm_translator.config import AppConfig, ConfigStore
from local_llm_translator.storage.cache import CacheKey, TranslationCache, text_hash
from local_llm_translator.translation.glossary import GlossaryConfig, GlossaryEntry, GlossaryStore


def key_for(text: str) -> CacheKey:
    return CacheKey(text_hash(text), "game", "renpy", "ja", "zh-CN", "ollama", "v1", "p1", "")


def test_cache_wal_key_dimensions_search_and_edit(data_dir: Path) -> None:
    path = data_dir / "cache.db"
    cache = TranslationCache(path)
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    with closing(cache._connect()) as connection:
        assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 5000

    key = key_for("Go 50%_now")
    cache.put(key, "Go 50%_now", "走")
    cache.put(key, "Go 50%_now", "自动写入不应覆盖")
    stale_keys = [
        replace(key, **{field: "other"})
        for field in ("text_hash", "profile", "engine", "source_lang", "target_lang", "provider_sig",
                      "glossary_version", "prompt_version", "context_hash")
    ]
    assert cache.lookup_many(stale_keys) == {}
    first = cache.get(key)
    assert first is not None and first.translated_text == "走" and first.hit_count == 1
    edited = cache.update(first.id, "现在走")
    assert edited is not None and edited.created_at == first.created_at
    assert cache.search("50%_", limit=1).items == [edited]
    assert cache.search("50%_", offset=1).items == []
    assert cache.search("现在").total == 1
    reopened = TranslationCache(path)
    second = reopened.get(key)
    assert second is not None and second.translated_text == "现在走" and second.hit_count == 2
    assert reopened.delete(second.id)
    assert not reopened.delete(second.id)
    assert reopened.get(key) is None


def test_utf8_jsonl_transaction_and_upsert(data_dir: Path) -> None:
    cache = TranslationCache(data_dir / "cache.db")
    content = "勇者\n明日\u2028"
    key = key_for(content)
    cache.put(key, content, "英雄")
    assert cache.get(key) is not None
    exported = cache.export_jsonl()
    assert "勇者" in exported and "英雄" in exported
    other = TranslationCache(data_dir / "new.db")
    with pytest.raises(ValueError, match="line 2"):
        other.import_jsonl(exported + "{bad}")
    assert other.search().total == 0
    assert other.import_jsonl(exported) == 1
    other.put(key, content, "应保留现有译文")
    row = other.get(key)
    assert row is not None and row.translated_text == "英雄" and row.hit_count == 2
    assert other.update(row.id, "临时译文") is not None
    assert other.import_jsonl(exported) == 1
    assert other.search().items[0].translated_text == "英雄"


def test_glossary_longest_match_overlay_and_stable_versions(data_dir: Path) -> None:
    store = GlossaryStore(data_dir)
    city = GlossaryEntry(source="New York", target="纽约", note="city")
    york = GlossaryEntry(source="York", target="约克")
    local = GlossaryEntry(source="York", target="约克先生", locked=True)
    store.save(GlossaryConfig(global_entries=[york, city], profiles={"game": [local]}))
    game = store.snapshot("game")
    base = store.snapshot("elsewhere")
    assert [match.entry for match in game.matches("New York and York")] == [city, local]
    assert [match.entry for match in game.matches("New York", [(4, 8)])] == [local]
    assert [match.entry for match in base.matches("New York and York")] == [city, york]
    store.save(GlossaryConfig(global_entries=[city, york], profiles={"game": [local]}))
    assert store.snapshot("game").version == game.version
    assert GlossaryStore(data_dir).snapshot("game").version == game.version
    store.save(GlossaryConfig(global_entries=[city, york]))
    assert store.snapshot("game").version == base.version != game.version


def test_config_data_dir_and_snapshot_isolation(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LLGT_DATA_DIR", str(data_dir))
    store = ConfigStore()
    assert store.data_dir == data_dir
    config = store.get()
    config.active_provider = "openai_local"
    config.providers["openai_local"].model = "local-test"
    assert store.get().active_provider == "ollama"
    store.save(config)
    assert ConfigStore().get() == config
    with pytest.raises(ValueError, match="configured provider"):
        AppConfig(active_provider="missing")
