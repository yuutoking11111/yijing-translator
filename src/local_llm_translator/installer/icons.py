from __future__ import annotations

import os
import stat
import struct
from functools import lru_cache
from pathlib import Path
from typing import BinaryIO

from .detector import detect_game
from .manifest import checked_path

_PNG = b"\x89PNG\r\n\x1a\n"
_MAX_ICON = 4 * 1024 * 1024
_ICON_PATHS = ("game/gui/window_icon.png", "icon.png", "game/icon.png", "game/gui/icon.png")


class _PEResources:
    def __init__(self, stream: BinaryIO, size: int):
        self.stream = stream
        self.size = size
        dos = self.read(0, 64)
        pe, = struct.unpack_from("<I", dos, 60)
        coff = self.read(pe, 24)
        if dos[:2] != b"MZ" or pe < 64 or coff[:4] != b"PE\0\0":
            raise ValueError("Invalid PE header")
        sections, = struct.unpack_from("<H", coff, 6)
        optional_size, = struct.unpack_from("<H", coff, 20)
        if not 1 <= sections <= 96 or not 2 <= optional_size <= 4096:
            raise ValueError("Invalid PE section table")
        optional = self.read(pe + 24, optional_size)
        directories = {0x10B: 96, 0x20B: 112}.get(struct.unpack_from("<H", optional)[0])
        if directories is None or struct.unpack_from("<I", optional, directories - 4)[0] < 3:
            raise ValueError("PE has no resource directory")
        self.base, self.length = struct.unpack_from("<II", optional, directories + 16)
        table = self.read(pe + 24 + optional_size, sections * 40)
        for offset in range(0, len(table), 40):
            _, address, length, raw = struct.unpack_from("<IIII", table, offset + 8)
            if table[offset:offset + 8].rstrip(b"\0") != b".rsrc":
                continue
            if self.length >= 16 and address <= self.base and self.base + self.length <= address + length:
                self.offset = raw + self.base - address
                if self.offset + self.length <= self.size:
                    return
        raise ValueError("Invalid PE resource section")

    def read(self, offset: int, length: int) -> bytes:
        if offset < 0 or offset + length > self.size:
            raise ValueError("PE read outside file")
        self.stream.seek(offset)
        data = self.stream.read(length)
        if len(data) != length:
            raise ValueError("Truncated PE")
        return data

    def resource(self, offset: int, length: int) -> bytes:
        if offset < 0 or offset + length > self.length:
            raise ValueError("PE read outside resources")
        return self.read(self.offset + offset, length)

    def entries(self, offset: int) -> list[tuple[int, int]]:
        named, numbered = struct.unpack_from("<HH", self.resource(offset, 16), 12)
        if named + numbered > 4096:
            raise ValueError("Oversized PE resource directory")
        return list(struct.iter_unpack("<II", self.resource(offset + 16, (named + numbered) * 8)))

    def payload(self, directory: int) -> tuple[int, int]:
        if not directory & 0x80000000:
            raise ValueError("Missing resource language directory")
        for _, entry in self.entries(directory & 0x7fffffff):
            if entry & 0x80000000:
                continue
            rva, length = struct.unpack_from("<II", self.resource(entry, 16))
            offset = rva - self.base
            if 0 <= offset and 8 <= length <= _MAX_ICON and offset + length <= self.length:
                return offset, length
        raise ValueError("Missing resource payload")

    def icon(self) -> tuple[bytes, str] | None:
        types = dict(self.entries(0))
        if not all(types.get(kind, 0) & 0x80000000 for kind in (3, 14)):
            return None
        _, group = self.entries(types[14] & 0x7fffffff)[0]
        offset, length = self.payload(group)
        group_data = self.resource(offset, min(length, 6 + 1024 * 14))
        reserved, kind, count = struct.unpack_from("<HHH", group_data)
        if reserved or kind != 1 or not 0 < count <= 1024 or 6 + count * 14 > len(group_data):
            return None
        icons = dict(self.entries(types[3] & 0x7fffffff))
        candidates = []
        for entry in struct.iter_unpack("<BBBBHHIH", group_data[6:6 + count * 14]):
            width, height, _, reserved, _, bits, _, resource_id = entry
            if reserved or resource_id not in icons:
                continue
            try:
                offset, length = self.payload(icons[resource_id])
                png = self.resource(offset, 8) == _PNG
            except (ValueError, struct.error):
                continue
            candidates.append(((width or 256) * (height or 256), bits, png, offset, length, entry))
        for _, _, png, offset, length, entry in sorted(candidates, reverse=True):
            if png:
                return self.resource(offset, length), "image/png"
            header = self.resource(offset, min(length, 40))
            header_size, = struct.unpack_from("<I", header)
            if header_size not in {12, 40, 52, 56, 64, 108, 124} or header_size >= length:
                continue
            width, height, colors, _, planes, bits, _, _ = entry
            if header_size == 12:
                dib_width, dib_height, dib_planes, dib_bits = struct.unpack_from("<HHHH", header, 4)
            else:
                dib_width, dib_height, dib_planes, dib_bits = struct.unpack_from("<iiHH", header, 4)
            if (dib_width != (width or 256) or abs(dib_height) != 2 * (height or 256)
                    or dib_planes != 1 or dib_bits not in {1, 4, 8, 16, 24, 32}):
                continue
            icon_header = struct.pack("<HHHBBBBHHII", 0, 1, 1, width, height, colors, 0, planes, bits, length, 22)
            return icon_header + self.resource(offset, length), "image/x-icon"
        return None


@lru_cache(maxsize=64)
def _detected_location(selected: Path, mtime_ns: int) -> tuple[Path, Path | None]:
    game = detect_game(selected)  # Resolves and validates the selection with game_location.
    return game.game_root, game.executable


@lru_cache(maxsize=32)
def _read_icon(path: Path, mtime_ns: int) -> tuple[bytes, str] | None:
    with path.open("rb") as stream:
        if path.suffix.lower() == ".png":
            data = stream.read(_MAX_ICON + 1)
            return (data, "image/png") if len(data) <= _MAX_ICON and data.startswith(_PNG) else None
        try:
            return _PEResources(stream, os.fstat(stream.fileno()).st_size).icon()
        except (ValueError, IndexError, struct.error):
            return None


def extract_game_icon(path: str | Path) -> tuple[bytes, str] | None:
    """Read and cache game icons by source revision, checking path safety on cache hits too."""
    try:
        supplied = Path(path)
        if not supplied.is_absolute() or not supplied.name or supplied.anchor.startswith(("\\\\?\\", "\\\\.\\")):
            return None
        # game_location resolves the input. Check every original component before that can hide a link.
        checked_path(Path(supplied.anchor), "/".join(supplied.parts[1:]))
        root, executable = _detected_location(supplied, supplied.stat().st_mtime_ns)
        for relative in _ICON_PATHS:
            try:
                candidate = checked_path(root, relative)
                info = candidate.stat()
                if stat.S_ISREG(info.st_mode) and len(_PNG) <= info.st_size <= _MAX_ICON:
                    if result := _read_icon(candidate, info.st_mtime_ns):
                        return result
            except (OSError, ValueError):
                continue
        if executable is not None and executable.suffix.lower() == ".exe":
            executable = checked_path(root, executable.relative_to(root).as_posix())
            info = executable.stat()
            if stat.S_ISREG(info.st_mode):
                return _read_icon(executable, info.st_mtime_ns)
    except (OSError, ValueError, RuntimeError):
        pass
    return None
