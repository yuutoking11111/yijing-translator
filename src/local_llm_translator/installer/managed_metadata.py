"""Read assembly identities and type definitions without loading executable code."""

from dataclasses import dataclass
from pathlib import Path
from struct import error as StructError, unpack_from


@dataclass(frozen=True, slots=True)
class ManagedAssembly:
    name: str
    version: tuple[int, int, int, int]
    types: frozenset[str]


def _metadata(data: bytes) -> dict[bytes, bytes]:
    pe, = unpack_from("<I", data, 60)
    if data[:2] != b"MZ" or data[pe:pe + 4] != b"PE\0\0":
        raise ValueError("Invalid PE header")
    section_count, = unpack_from("<H", data, pe + 6)
    optional_size, magic = unpack_from("<H2xH", data, pe + 20)
    directory = {0x10B: 96, 0x20B: 112}[magic] + 14 * 8
    if directory + 8 > optional_size:
        raise ValueError("Missing CLI directory")
    cli, = unpack_from("<I", data, pe + 24 + directory)
    sections = pe + 24 + optional_size

    def offset(rva: int, size: int) -> int:
        for index in range(section_count):
            address, raw_size, start = unpack_from("<III", data, sections + index * 40 + 12)
            delta = rva - address
            if 0 <= delta <= raw_size - size and start + delta + size <= len(data):
                return start + delta
        raise ValueError("CLI address outside PE sections")

    root, length = unpack_from("<II", data, offset(cli, 16) + 8)
    base = offset(root, length)
    if data[base:base + 4] != b"BSJB":
        raise ValueError("Invalid CLI metadata signature")
    version_size, = unpack_from("<I", data, base + 12)
    cursor = base + 16 + version_size
    count, = unpack_from("<H", data, cursor + 2)
    cursor += 4
    streams = {}
    for _ in range(count):
        start, size = unpack_from("<II", data, cursor)
        end = data.index(b"\0", cursor + 8, min(cursor + 40, base + length))
        if start + size > length:
            raise ValueError("CLI stream outside metadata")
        streams[data[cursor + 8:end]] = data[base + start:base + start + size]
        cursor = (end + 4) & ~3
    return streams


def _assembly(streams: dict[bytes, bytes]) -> ManagedAssembly:
    tables = streams.get(b"#~") or streams[b"#-"]
    strings = streams[b"#Strings"]
    heap_sizes = tables[6]
    present, = unpack_from("<Q", tables, 8)
    cursor = 24
    rows = [0] * 64
    for table in range(64):
        if present & (1 << table):
            rows[table], = unpack_from("<I", tables, cursor)
            cursor += 4

    string, guid, blob = (4 if heap_sizes & flag else 2 for flag in (1, 2, 4))
    if heap_sizes & 64:
        cursor += 4  # ExtraData

    def index(table: int) -> int:
        return 4 if rows[table] >= 65536 else 2

    def coded(bits: int, *targets: int) -> int:
        return 4 if max(rows[table] for table in targets) >= 1 << (16 - bits) else 2

    def read_string(position: int) -> str:
        address, = unpack_from("<I" if string == 4 else "<H", tables, position)
        return strings[address:strings.index(b"\0", address)].decode("utf-8")

    # ECMA-335 II.22 metadata table layouts from Module through ENCMap.
    type_ref = coded(2, 2, 1, 27)
    method_ref = coded(1, 6, 10)
    widths = (
        2 + string + 3 * guid,                              # Module
        coded(2, 0, 26, 35, 1) + 2 * string,                # TypeRef
        4 + 2 * string + type_ref + index(4) + index(6),     # TypeDef
        index(4), 2 + string + blob, index(6),               # FieldPtr, Field, MethodPtr
        8 + string + blob + index(8), index(8), 4 + string, # MethodDef, ParamPtr, Param
        index(2) + type_ref,                                # InterfaceImpl
        coded(3, 2, 1, 26, 6, 27) + string + blob,           # MemberRef
        2 + coded(2, 4, 8, 23) + blob,                       # Constant
        coded(5, 6, 4, 1, 2, 8, 9, 10, 0, 14, 23, 20, 17, 26, 27,
              32, 35, 38, 39, 40, 42, 44, 43) + coded(3, 6, 10) + blob,  # CustomAttribute
        coded(1, 4, 8) + blob, 2 + coded(2, 2, 6, 32) + blob,            # FieldMarshal, DeclSecurity
        6 + index(2), 4 + index(4), blob,                    # ClassLayout, FieldLayout, StandAloneSig
        index(2) + index(20), index(20), 2 + string + type_ref,  # EventMap, EventPtr, Event
        index(2) + index(23), index(23), 2 + string + blob,      # PropertyMap, PropertyPtr, Property
        2 + index(6) + coded(1, 20, 23), index(2) + 2 * method_ref,  # MethodSemantics, MethodImpl
        string, blob,                                       # ModuleRef, TypeSpec
        2 + coded(1, 4, 6) + string + index(26),             # ImplMap
        4 + index(4), 8, 4,                                  # FieldRVA, ENCLog, ENCMap
    )
    if rows[32] != 1:
        raise ValueError("Expected one Assembly row")
    definitions = cursor + widths[0] * rows[0] + widths[1] * rows[1]
    assembly = cursor + sum(width * count for width, count in zip(widths, rows))
    version = unpack_from("<HHHH", tables, assembly + 4)
    name = read_string(assembly + 16 + blob)
    types = set()
    for position in range(definitions, definitions + widths[2] * rows[2], widths[2]):
        type_name = read_string(position + 4)
        namespace = read_string(position + 4 + string)
        types.add(f"{namespace}.{type_name}" if namespace else type_name)
    return ManagedAssembly(name, version, frozenset(types))


def managed_assembly(path: Path) -> ManagedAssembly | None:
    """Return None for absent, native or malformed DLLs."""
    try:
        with path.open("rb") as source:
            data = source.read(16 * 1024 * 1024 + 1)
        if len(data) > 16 * 1024 * 1024:
            return None
        return _assembly(_metadata(data))
    except (OSError, StructError, ValueError, IndexError, KeyError):
        return None
