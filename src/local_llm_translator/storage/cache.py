from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterable
from contextlib import closing
from dataclasses import asdict, astuple, dataclass
from datetime import UTC, datetime
from pathlib import Path

from pydantic import TypeAdapter, ValidationError


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class CacheKey:
    text_hash: str
    profile: str
    engine: str
    source_lang: str
    target_lang: str
    provider_sig: str
    glossary_version: str
    prompt_version: str
    context_hash: str


@dataclass(frozen=True, slots=True)
class CacheRecord(CacheKey):
    source_text: str
    translated_text: str
    hit_count: int
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class CacheEntry(CacheRecord):
    id: int


@dataclass(frozen=True, slots=True)
class CachePage:
    items: list[CacheEntry]
    total: int
    limit: int
    offset: int


_KEY_COLUMNS = ", ".join(CacheKey.__dataclass_fields__)
_KEY_WHERE = " AND ".join(f"{column} = ?" for column in CacheKey.__dataclass_fields__)
_KEY_VALUES = ", ".join("?" for _ in CacheKey.__dataclass_fields__)
_INSERT = f"""
    INSERT INTO translations ({_KEY_COLUMNS}, source_text, translated_text,
                              hit_count, created_at, updated_at)
    VALUES ({_KEY_VALUES}, ?, ?, ?, ?, ?)
    ON CONFLICT ({_KEY_COLUMNS})
"""
_RECORD_ADAPTER = TypeAdapter(CacheRecord)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


class TranslationCache:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute(
                f"""
                CREATE TABLE IF NOT EXISTS translations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    text_hash TEXT NOT NULL,
                    profile TEXT NOT NULL,
                    engine TEXT NOT NULL,
                    source_lang TEXT NOT NULL,
                    target_lang TEXT NOT NULL,
                    provider_sig TEXT NOT NULL,
                    glossary_version TEXT NOT NULL,
                    prompt_version TEXT NOT NULL,
                    context_hash TEXT NOT NULL,
                    source_text TEXT NOT NULL,
                    translated_text TEXT NOT NULL,
                    hit_count INTEGER NOT NULL DEFAULT 0 CHECK (hit_count >= 0),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE ({_KEY_COLUMNS})
                )
                """
            )

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        return db

    def get(self, key: CacheKey) -> CacheEntry | None:
        return self.lookup_many([key]).get(key)

    def lookup_many(self, keys: Iterable[CacheKey]) -> dict[CacheKey, CacheEntry]:
        found: dict[CacheKey, CacheEntry] = {}
        with closing(self._connect()) as db, db:
            for key in dict.fromkeys(keys):
                with closing(db.execute(
                    f"UPDATE translations SET hit_count = hit_count + 1 WHERE {_KEY_WHERE} RETURNING *",
                    astuple(key),
                )) as cursor:
                    row = cursor.fetchone()
                if row is not None:
                    found[key] = CacheEntry(**dict(row))
        return found

    def put(self, key: CacheKey, source: str, translation: str) -> None:
        self.put_many([(key, source, translation)])

    def put_many(self, translations: Iterable[tuple[CacheKey, str, str]]) -> None:
        now = _now()
        rows = [(*astuple(key), source, translation, 0, now, now)
                for key, source, translation in translations]
        if rows:
            with closing(self._connect()) as db, db:
                db.executemany(_INSERT + " DO NOTHING", rows)

    def search(self, keyword: str = "", *, limit: int = 50, offset: int = 0) -> CachePage:
        criteria = (
            "WHERE instr(lower(source_text), lower(?)) > 0 "
            "OR instr(lower(translated_text), lower(?)) > 0"
        )
        with closing(self._connect()) as db, db:
            db.execute("BEGIN")
            total = db.execute(f"SELECT count(*) FROM translations {criteria}", (keyword, keyword))
            count = total.fetchone()[0]
            rows = db.execute(
                f"SELECT * FROM translations {criteria} ORDER BY id DESC LIMIT ? OFFSET ?",
                (keyword, keyword, limit, offset),
            )
            return CachePage([CacheEntry(**dict(row)) for row in rows], count, limit, offset)

    def update(self, entry_id: int, translated_text: str) -> CacheEntry | None:
        with closing(self._connect()) as db, db:
            with closing(db.execute(
                "UPDATE translations SET translated_text = ?, updated_at = ? WHERE id = ? RETURNING *",
                (translated_text, _now(), entry_id),
            )) as cursor:
                row = cursor.fetchone()
            return CacheEntry(**dict(row)) if row is not None else None

    def delete(self, entry_id: int) -> bool:
        with closing(self._connect()) as db, db:
            return db.execute("DELETE FROM translations WHERE id = ?", (entry_id,)).rowcount == 1

    def export_jsonl(self) -> str:
        with closing(self._connect()) as db:
            rows = db.execute("SELECT * FROM translations ORDER BY id")
            return "".join(
                json.dumps(asdict(CacheEntry(**dict(row))), ensure_ascii=False) + "\n" for row in rows
            )

    def import_jsonl(self, content: str) -> int:
        records: list[CacheRecord] = []
        for number, line in enumerate(content.split("\n"), 1):
            if not line.strip():
                continue
            try:
                record = _RECORD_ADAPTER.validate_json(line, strict=True)
                if record.hit_count < 0 or text_hash(record.source_text) != record.text_hash:
                    raise ValueError("invalid hit count or source hash")
            except (ValidationError, ValueError) as exc:
                raise ValueError(f"Invalid cache record on JSONL line {number}") from exc
            records.append(record)
        with closing(self._connect()) as db, db:
            db.executemany(
                _INSERT + """
                DO UPDATE SET translated_text = excluded.translated_text,
                              hit_count = excluded.hit_count,
                              updated_at = excluded.updated_at
                """,
                map(astuple, records),
            )
        return len(records)
