from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

_CONTROL_START = re.compile(
    r'(?P<escape>\{\{|\}\}|\[\[|\\[nrt\\]|\r\n|[\r\n])'
    r'|(?P<renpy>\{/?[a-zA-Z_][\w-]*(?:=[^{}\r\n]*)?\})'
    r'|(?P<unity><(?:#[0-9a-fA-F]{3,8}|/?[a-zA-Z][\w-]*)(?:'
    r'[^<>"\x27\r\n]|"[^"\r\n]*"|\x27[^\x27\r\n]*\x27)*>)'
    r'|(?P<indexed>\{\d+(?:,\s*[+-]?\d+)?(?::[^{}\r\n]+)?\})'
    r'|(?P<named>%\([^)\\\r\n]+\)[#0+\-]*\d*(?:\.\d+)?[diouxXeEfFgGcrsa])'
    r'|(?P<positional>%%|%[#0+\-]*\d*(?:\.\d+)?[diouxXeEfFgGcrsa])'
    r'|(?P<interpolation>\[(?=[^\W\d]\w*(?:[.!:[(]|\])))'
    r'|(?P<literal>⟦T+\d+⟧)'
)
_ORDERED = {"escape", "renpy", "unity", "positional"}
_NUMBER = re.compile(r"[+\-−]?\d+(?:[.,]\d+)*(?:[%％])?")
_OUTER_SPACING = re.compile(r"^[^\S\r\n]+|[^\S\r\n]+$")


@dataclass(frozen=True, slots=True)
class ControlSpan:
    start: int
    end: int
    ordered: bool


@dataclass(frozen=True, slots=True)
class Replacement:
    start: int
    end: int
    text: str


@dataclass(frozen=True, slots=True)
class Placeholder:
    token: str
    value: str
    control: bool
    ordered: bool


class TagValidationError(ValueError):
    def __init__(self, code: str, message: str, tokens: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.code = code
        self.tokens = tuple(tokens)


def _interpolation_end(text: str, start: int) -> int | None:
    depth = 1
    quote = ""
    escaped = False
    for index in range(start + 1, len(text)):
        character = text[index]
        if character in "\r\n":
            break
        if quote:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == quote:
                quote = ""
        elif character in {"'", '"'}:
            quote = character
        elif character == "[":
            depth += 1
        elif character == "]":
            depth -= 1
            if depth == 0:
                return index + 1
    return None


def control_spans(text: str) -> Iterator[ControlSpan]:
    position = 0
    while (match := _CONTROL_START.search(text, position)) is not None:
        position = match.end()
        if match.lastgroup == "interpolation":
            end = _interpolation_end(text, match.start())
            if end is None:
                continue
            position = end
        yield ControlSpan(match.start(), position, match.lastgroup in _ORDERED)


def plain_ranges(text: str, controls: Sequence[ControlSpan]) -> Iterator[tuple[int, int]]:
    start = 0
    for span in controls:
        if start < span.start:
            yield start, span.start
        start = span.end
    if start < len(text):
        yield start, len(text)


@dataclass(frozen=True, slots=True)
class ProtectedText:
    text: str
    leading: str
    trailing: str
    placeholders: tuple[Placeholder, ...]
    token_prefix: str
    passthrough: bool
    needs_text: bool

    def restore(self, translated: str) -> str:
        if self.passthrough:
            return self.text
        if not translated.strip():
            raise TagValidationError("empty_translation", "Translation contains no text")

        translated = _OUTER_SPACING.sub("", translated)
        placeholder_map = {placeholder.token: placeholder for placeholder in self.placeholders}
        pattern = re.compile(re.escape(self.token_prefix) + r"[^⟧\r\n]*⟧")
        matches = tuple(pattern.finditer(translated))
        counts = dict.fromkeys(placeholder_map, 0)
        for match in matches:
            token = match.group()
            if token not in counts:
                raise TagValidationError("unknown_placeholder", "Unexpected placeholder", (token,))
            counts[token] += 1
        invalid = tuple(token for token, count in counts.items() if count != 1)
        if invalid:
            raise TagValidationError(
                "placeholder_count", "Every placeholder must occur exactly once", invalid
            )

        ordered = tuple(placeholder.token for placeholder in self.placeholders if placeholder.ordered)
        actual_order = tuple(
            match.group() for match in matches if placeholder_map[match.group()].ordered
        )
        if actual_order != ordered:
            raise TagValidationError(
                "placeholder_order", "Control tags or positional formatting changed order", actual_order
            )

        if self.needs_text and not pattern.sub("", translated).strip():
            raise TagValidationError("empty_translation", "Translation omitted the translatable text")

        parts: list[str] = []
        expected_controls: list[tuple[int, int]] = []
        cursor = 0
        length = 0
        for match in matches:
            literal = translated[cursor:match.start()]
            placeholder = placeholder_map[match.group()]
            parts.extend((literal, placeholder.value))
            length += len(literal)
            end = length + len(placeholder.value)
            if placeholder.control:
                expected_controls.append((length, end))
            length = end
            cursor = match.end()
        parts.append(translated[cursor:])
        restored = "".join(parts)
        if [(span.start, span.end) for span in control_spans(restored)] != expected_controls:
            raise TagValidationError("unexpected_control", "Translation introduced or merged control tags")
        return self.leading + restored + self.trailing


def protect(
    text: str,
    replacements: Sequence[Replacement] = (),
    *,
    controls: Sequence[ControlSpan] | None = None,
) -> ProtectedText:
    if controls is None:
        controls = tuple(control_spans(text))
    plain = "".join(text[start:end] for start, end in plain_ranges(text, controls)).strip()
    prefix = "⟦T"
    while prefix in text:
        prefix += "T"
    if not plain or _NUMBER.fullmatch(plain):
        return ProtectedText(text, "", "", (), prefix, True, False)

    start = len(text) - len(text.lstrip())
    end = len(text.rstrip())
    spans = [
        (span.start, span.end, text[span.start:span.end], True, span.ordered)
        for span in controls
        if start <= span.start and span.end <= end
    ]
    spans.extend((item.start, item.end, item.text, False, False) for item in replacements)
    cursor = start
    parts: list[str] = []
    text_parts: list[str] = []
    placeholders: list[Placeholder] = []
    for index, (left, right, value, is_control, ordered) in enumerate(sorted(spans)):
        if not cursor <= left < right <= end:
            raise ValueError("Protection spans must be within the text and may not overlap")
        token = f"{prefix}{index}⟧"
        literal = text[cursor:left]
        parts.extend((literal, token))
        text_parts.append(literal)
        placeholders.append(Placeholder(token, value, is_control, ordered))
        cursor = right
    parts.append(text[cursor:end])
    text_parts.append(text[cursor:end])
    return ProtectedText(
        "".join(parts), text[:start], text[end:], tuple(placeholders), prefix, False,
        bool("".join(text_parts).strip()),
    )
