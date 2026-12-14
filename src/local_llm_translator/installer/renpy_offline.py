from __future__ import annotations

import asyncio
import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from ..translation.service import TranslationItem, TranslationService
from .detector import is_link
from .manifest import checked_path, deploy, file_sha256, game_lock, recover_pending

_QUOTE = "|".join(
    (r"(?!" + re.escape(quote * 3) + ")" if len(delimiter) == 1 else "")
    + re.escape(delimiter) + r"(?:\\[\s\S]|(?!" + re.escape(delimiter) + r")[^\\])*" + re.escape(delimiter)
    for quote in ('"', "'", "`") for delimiter in (quote * 3, quote)
)
_STRING = re.compile(r"r?(?:" + _QUOTE + ")")
_CODE_TOKEN = re.compile(r"#[^\r\n]*|\r\n|[\r\n]|" + _QUOTE)
_LINE_BREAK = re.compile(r"\r\n|[\r\n]")
_INDENT = re.compile(r"[ \t]*")
_HEADER = re.compile(r"translate[ \t]+(\w+)[ \t]+([\w.]+)[ \t]*:[ \t]*(?:#.*)?$")
_PAIR = re.compile(r"(old|new)[ \t]+(?=r?[\x22\x27\x60])")
_SAY = re.compile(r"(?:(?P<speaker>[\w.@-]+(?:[ \t]+[\w.@-]+)*)[ \t]+)?(?=r?[\x22\x27\x60])")
_NONSAY = {"call", "jump", "play", "queue", "scene", "show", "hide", "voice", "pause", "with",
           "text", "textbutton", "label", "image", "define", "default", "translate", "python", "window"}
_ESCAPES = re.compile(r"\\(u[0-9a-fA-F]{1,4}|.)", re.DOTALL)
_ESCAPE_VALUES = {"n": "\n", "{": "{{", "[": "[[", "%": "%%"}


@dataclass(frozen=True, slots=True)
class _Literal:
    start: int
    end: int
    token: str

    @property
    def delimiter(self) -> str:
        value = self.token.removeprefix("r")
        return value[:3] if value[:3] == value[0] * 3 else value[0]

    def decode(self) -> str:
        delimiter = self.delimiter
        content = self.token.removeprefix("r")[len(delimiter):-len(delimiter)]
        if self.token.startswith("r"):
            return content
        content = content.replace("\r\n", "\n").replace("\r", "\n")
        content = re.sub(r"\\\\|\\\n", lambda match: "" if match[0].endswith("\n") else match[0], content)
        if len(delimiter) == 3:
            content = re.sub(r"[ \t]*\n[ \t]*", "\n", content).strip()
            content = re.sub(r" +", " ", content)
        else:
            content = re.sub(r"[ \t\n]+", " ", content)

        def decode_escape(match: re.Match[str]) -> str:
            value = match[1]
            if value.startswith("u") and len(value) > 1:
                return chr(int(value[1:], 16))
            return _ESCAPE_VALUES.get(value, value)

        return _ESCAPES.sub(decode_escape, content)

    def replace(self, value: str) -> str:
        delimiter = self.delimiter
        escaped = (value.replace("\\", "\\\\").replace(delimiter[0], "\\" + delimiter[0])
                   .replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n"))
        content = self.token.removeprefix("r")[len(delimiter):-len(delimiter)]
        if len(delimiter) == 3 and ("\n" in content or "\r" in content):
            opening = re.match(r"[ \t]*(?:\r\n|\r|\n)[ \t]*", content)
            closing = re.search(r"(?:\r\n|\r|\n)[ \t]*$", content)
            if opening and closing and opening.end() <= closing.start():
                escaped = opening[0] + escaped + closing[0]
        return delimiter + escaped + delimiter


@dataclass(frozen=True, slots=True)
class _Candidate:
    source: str
    target: _Literal
    speaker: str | None
    kind: str


def _literal(text: str, start: int) -> _Literal | None:
    if match := _STRING.match(text, start):
        return _Literal(start, match.end(), match[0])
    return None


def _code_end(text: str, start: int) -> tuple[int, int]:
    for match in _CODE_TOKEN.finditer(text, start):
        if match[0][0] in "\r\n":
            return match.start(), match.end()
    return len(text), len(text)


def _speaker(value: str | None) -> str | None:
    return " ".join(value.split()) if value else None


def _comment_say(text: str, start: int, indent: str) -> tuple[tuple[str | None, str] | None, int]:
    line_break = _LINE_BREAK.search(text, start)
    cursor = len(text) if line_break is None else line_break.end()
    snippet = text[start:cursor].rstrip("\r\n")
    prefix = _SAY.match(snippet)
    if prefix is None:
        return None, cursor
    while True:
        token = _literal(snippet, prefix.end())
        if token is not None:
            return (_speaker(prefix["speaker"]), token.decode()), cursor
        continuation = re.compile(re.escape(indent + "#") + r" ?([^\r\n]*)(?:\r\n|\n|\r|$)").match(text, cursor)
        if not continuation:
            return None, cursor
        snippet += "\n" + continuation[1]
        cursor = continuation.end()


def _entries(text: str, tl_lang: str) -> tuple[list[_Candidate], int]:
    candidates = []
    skipped = 0
    cursor = 0
    block = None
    block_indent = -1
    entry_indent = None
    previous = None
    while cursor < len(text):
        indent = _INDENT.match(text, cursor)[0]
        level = len(indent.expandtabs(8))
        start = cursor + len(indent)
        if start < len(text) and text[start] == "#":
            if block and block != "strings" and level > block_indent:
                previous, cursor = _comment_say(text, _INDENT.match(text, start + 1).end(), indent)
                entry_indent = level if entry_indent is None and previous is not None else entry_indent
            else:
                _, cursor = _code_end(text, start)
            continue

        end, cursor = _code_end(text, start)
        if start == end:
            continue
        if level <= block_indent:
            block, block_indent, entry_indent, previous = None, -1, None, None
        header = _HEADER.fullmatch(text, start, end)
        if header and header[1] == tl_lang and block is None and header[2] not in {"python", "style", "early"}:
            block, block_indent = header[2], level
            continue
        if block is None:
            continue
        entry_indent = level if entry_indent is None else entry_indent
        if level != entry_indent:
            previous = None
            continue
        if block == "strings":
            prefix = _PAIR.match(text, start, end)
            if prefix:
                token = _literal(text, prefix.end())
                if token and token.end <= end and not text[token.end:end].split("#", 1)[0].strip():
                    if prefix[1] == "old":
                        previous = (None, token.decode())
                        continue
                    if previous is not None:
                        source = previous[1]
                        target = token.decode()
                        if source.strip() and (not target.strip() or target == source):
                            candidates.append(_Candidate(source, token, None, "ui"))
                        else:
                            skipped += 1
        elif previous is not None:
            prefix = _SAY.match(text, start, end)
            if prefix:
                speaker = _speaker(prefix["speaker"])
                token = _literal(text, prefix.end())
                if (token and token.end <= end and speaker == previous[0]
                        and (not speaker or speaker.split()[0] not in _NONSAY)):
                    source, target = previous[1], token.decode()
                    if source.strip() and (not target.strip() or target == source):
                        candidates.append(_Candidate(source, token, speaker.split()[0] if speaker else None, "dialogue"))
                    else:
                        skipped += 1
        previous = None
    return candidates, skipped


@dataclass(slots=True)
class BatchSummary:
    game_root: Path
    profile_id: str
    tl_lang: str
    files_scanned: int = 0
    files_modified: int = 0
    translated: int = 0
    skipped: int = 0
    failed: int = 0
    errors: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class _Script:
    relative: str
    text: str
    bom: bool
    sha256: str
    entries: list[_Candidate]


def _read_scripts(directory: Path, summary: BatchSummary) -> list[_Script]:
    with game_lock(summary.game_root):
        recover_pending(summary.game_root)
    scripts = []
    for folder, directories, names in directory.walk():
        directories[:] = sorted(name for name in directories if not is_link(folder / name))
        for name in sorted(names):
            path = folder / name
            if path.suffix.lower() != ".rpy" or is_link(path) or not path.is_file():
                continue
            relative = path.relative_to(summary.game_root).as_posix()
            summary.files_scanned += 1
            try:
                data = checked_path(summary.game_root, relative).read_bytes()
                text = data.decode("utf-8-sig")
            except (OSError, ValueError) as exc:
                summary.failed += 1
                summary.errors.append(f"{relative}: {exc}")
                continue
            candidates, skipped = _entries(text, summary.tl_lang)
            summary.skipped += skipped
            if candidates:
                scripts.append(_Script(relative, text, data.startswith(b"\xef\xbb\xbf"),
                                       hashlib.sha256(data).hexdigest(), candidates))
    return scripts


def _commit(summary: BatchSummary, writes: dict[str, tuple[bytes, int, str]]) -> None:
    root = summary.game_root
    with game_lock(root):
        recover_pending(root)
        ready = {}
        expected = {}
        for name, (data, count, original_hash) in writes.items():
            try:
                current = file_sha256(checked_path(root, name))
            except (OSError, ValueError):
                current = None
            if current != original_hash:
                summary.failed += count
                summary.errors.append(f"{name}: file changed during translation")
            else:
                ready[name] = data
                expected[name] = original_hash
        if ready:
            deploy(root, ready, expected=expected)
    summary.files_modified = len(ready)
    summary.translated = sum(writes[name][1] for name in ready)


async def translate_renpy(
    root: Path, service: TranslationService, *, profile: str, tl_lang: str,
    source_lang: str, target_lang: str, batch_size: int,
) -> BatchSummary:
    directory = checked_path(root, f"game/tl/{tl_lang}")
    if not directory.is_dir():
        raise ValueError(f"Ren'Py translation directory not found: {directory}")
    summary = BatchSummary(root, profile, tl_lang)
    scripts = await asyncio.to_thread(_read_scripts, directory, summary)
    writes = {}
    for script in scripts:
        edits = []
        for start in range(0, len(script.entries), batch_size):
            group = script.entries[start:start + batch_size]
            items = [TranslationItem(str(index), entry.source, entry.speaker, entry.kind)
                     for index, entry in enumerate(group, start)]
            results = await service.translate(
                profile=profile, engine="renpy", source_lang=source_lang, target_lang=target_lang,
                scene=script.relative, items=items,
            )
            by_id = {result.id: result for result in results}
            for item, entry in zip(items, group, strict=True):
                result = by_id.get(item.id)
                if result is None or result.status not in {"translated", "cached"} or not result.text.strip():
                    summary.failed += 1
                elif result.text == entry.target.decode():
                    summary.skipped += 1
                else:
                    edits.append((entry.target.start, entry.target.end, entry.target.replace(result.text)))
        if edits:
            chunks = []
            previous = 0
            for start, end, replacement in edits:
                chunks.extend((script.text[previous:start], replacement))
                previous = end
            chunks.append(script.text[previous:])
            data = "".join(chunks).encode("utf-8-sig" if script.bom else "utf-8")
            if hashlib.sha256(data).hexdigest() != script.sha256:
                writes[script.relative] = (data, len(edits), script.sha256)
            else:
                summary.skipped += len(edits)
    if writes:
        await asyncio.to_thread(_commit, summary, writes)
    return summary
