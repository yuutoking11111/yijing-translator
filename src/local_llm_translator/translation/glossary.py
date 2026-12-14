from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from threading import RLock

from pydantic import ConfigDict, Field, model_validator

from ..config import Identifier, SettingsModel, write_json_atomic


class GlossaryEntry(SettingsModel):
    model_config = ConfigDict(frozen=True)
    source: Identifier
    target: Identifier
    note: str = ""
    locked: bool = False


class GlossaryConfig(SettingsModel):
    global_entries: list[GlossaryEntry] = Field(
        default_factory=list, alias="global", validation_alias="global",
    )
    profiles: dict[Identifier, list[GlossaryEntry]] = Field(default_factory=dict)
    model_config = ConfigDict(validate_by_alias=True, validate_by_name=True)

    @model_validator(mode="after")
    def validate_unique_sources(self) -> GlossaryConfig:
        for entries in (self.global_entries, *self.profiles.values()):
            if len({entry.source for entry in entries}) != len(entries):
                raise ValueError("Glossary sources must be unique within each scope")
        return self


@dataclass(frozen=True, slots=True)
class GlossaryMatch:
    start: int
    end: int
    entry: GlossaryEntry


@dataclass(frozen=True, slots=True)
class GlossarySnapshot:
    version: str
    _entries: dict[str, GlossaryEntry] = field(repr=False)
    _pattern: re.Pattern[str] | None = field(repr=False)

    @classmethod
    def for_entries(cls, entries: dict[str, GlossaryEntry]) -> GlossarySnapshot:
        canonical = [entries[source].model_dump() for source in sorted(entries)]
        encoded = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        options = sorted(entries, key=lambda source: (-len(source), source))
        pattern = re.compile("|".join(map(re.escape, options))) if options else None
        return cls(hashlib.sha256(encoded.encode("utf-8")).hexdigest(), entries, pattern)

    def matches(
        self, text: str, ranges: Iterable[tuple[int, int]] | None = None
    ) -> Iterator[GlossaryMatch]:
        if self._pattern is None:
            return
        for start, end in ranges if ranges is not None else ((0, len(text)),):
            for match in self._pattern.finditer(text, start, end):
                yield GlossaryMatch(match.start(), match.end(), self._entries[match.group()])


class GlossaryStore:
    def __init__(self, data_dir: Path) -> None:
        self.path = data_dir / "glossary.json"
        self._lock = RLock()
        self._config = (
            GlossaryConfig.model_validate_json(self.path.read_text(encoding="utf-8"))
            if self.path.exists()
            else GlossaryConfig()
        )
        self._snapshots: dict[str, GlossarySnapshot] = {}

    def get(self) -> GlossaryConfig:
        with self._lock:
            return self._config.model_copy(deep=True)

    def save(self, config: GlossaryConfig) -> GlossaryConfig:
        validated = GlossaryConfig.model_validate(config.model_dump())
        with self._lock:
            write_json_atomic(self.path, validated.model_dump(mode="json", by_alias=True))
            self._config = validated
            self._snapshots.clear()
            return validated.model_copy(deep=True)

    def snapshot(self, profile: str) -> GlossarySnapshot:
        with self._lock:
            scope = profile if profile in self._config.profiles else ""
            if scope not in self._snapshots:
                entries = {entry.source: entry for entry in self._config.global_entries}
                entries.update({entry.source: entry for entry in self._config.profiles.get(scope, [])})
                self._snapshots[scope] = GlossarySnapshot.for_entries(entries)
            return self._snapshots[scope]
