from __future__ import annotations

import hashlib
import os
import re
import shutil
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from tempfile import NamedTemporaryFile
from time import sleep
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..config import write_json_atomic
from .detector import MANIFEST_NAME, PROFILE_PATTERN, PROTECTED_BINARY, is_link

BACKUP_NAME = ".llgt_backup"
_JOURNAL = "pending.json"
_STAGE = "transaction"
_HASH = r"^[a-f0-9]{64}$"
_RESERVED = re.compile(r"(?:con|prn|aux|nul|conin\$|conout\$|com[0-9¹²³]|lpt[0-9¹²³])$", re.I)


class ManifestError(ValueError):
    pass


class FileConflict(ManifestError):
    def __init__(self, files: list[str]) -> None:
        self.files = files
        super().__init__("Files changed since they were recorded: " + ", ".join(files))


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class InstalledAdapter(_Record):
    engine_type: str
    profile_id: str = Field(pattern=f"^{PROFILE_PATTERN}$")
    unity_mode: Literal["v2", "get"] | None = None
    unity_loader_kind: Literal["bepinex", "reipatcher"] | None = None


class _ManagedFile(_Record):
    created: bool
    original_sha256: str | None = Field(pattern=_HASH)
    sha256: str | None = Field(pattern=_HASH)
    generated: bool = False


class Manifest(_Record):
    version: Literal[1] = 1
    transaction: str = Field(pattern=r"^[a-f0-9]{32}$")
    install: InstalledAdapter | None = None
    files: dict[str, _ManagedFile]
    directories: list[str]


RENPY_FONT_PATH = re.compile(r"game/fonts/llgt_notosans(?:sc|tc)(?:\.(?:ttf|otf)|-ofl\.txt)", re.I)


class _Journal(_Record):
    transaction: str = Field(pattern=r"^[a-f0-9]{32}$")
    rollback: bool
    snapshots: dict[str, str | None]
    new_backups: list[str]
    directories: list[str]
    retired: list[str] = Field(default_factory=list)
    retired_directories: list[str] = Field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ManifestSummary:
    game_root: Path
    installed: bool
    profile_id: str | None
    engine_type: str | None
    unity_mode: str | None
    files: int
    created: int
    backed_up: int
    manifest_path: Path
    written: int = 0


@dataclass(frozen=True, slots=True)
class RollbackSummary:
    game_root: Path
    restored: int = 0
    removed: int = 0


def checked_path(root: Path, relative: str) -> Path:
    """Resolve an ordinary path under root without accepting links, junctions or NTFS aliases."""
    parts = relative.split("/")
    if any(
        not part or part in {".", ".."} or part.endswith((" ", "."))
        or any(char in '<>:"\\|?*' or ord(char) < 32 for char in part)
        or _RESERVED.fullmatch(part.split(".", 1)[0])
        for part in parts
    ) or PureWindowsPath(relative).anchor:
        raise ManifestError(f"Unsafe path: {relative}")
    target = root
    for part in parts:
        target = target / part
        if is_link(target):
            raise ManifestError(f"Links and reparse points are unsupported: {target}")
    return target


def _managed_path(root: Path, name: str) -> Path:
    from .unity import is_unity_managed_file

    lower = name.lower()
    parts = lower.split("/")
    filename = parts[-1]
    allowed = (
        is_unity_managed_file(name)
        or lower in {"game/zzz_llgt_local_translator.rpy", "game/zzz_llgt_local_translator.rpyc"}
        or RENPY_FONT_PATH.fullmatch(name) is not None
        or (len(parts) == 2 and parts[0] == "game" and re.fullmatch(
            rf"llgt_cache_{PROFILE_PATTERN}\.json(?:\.tmp)?", filename
        ))
        or (len(parts) >= 4 and parts[:2] == ["game", "tl"] and filename.endswith(".rpy"))
    )
    if not allowed or PROTECTED_BINARY.fullmatch(filename):
        raise ManifestError(f"File is outside the installation scope: {name}")
    return checked_path(root, name)


def _read_record(path: Path, schema):
    if not path.exists():
        return None
    try:
        return schema.model_validate_json(path.read_bytes())
    except ValidationError as exc:
        raise ManifestError(f"Invalid deployment metadata: {path.name}") from exc


def _validate_directories(root: Path, directories: list[str], files: Mapping) -> None:
    parents = {parent.as_posix() for name in files for parent in Path(name).parents if parent != Path(".")}
    for name in directories:
        if name not in parents:
            raise ManifestError(f"Unexpected deployment directory: {name}")
        checked_path(root, name)


def read_manifest(root: Path) -> Manifest | None:
    manifest = _read_record(checked_path(root, MANIFEST_NAME), Manifest)
    if manifest is not None:
        if len(set(name.casefold() for name in manifest.files)) != len(manifest.files):
            raise ManifestError("Duplicate paths in the deployment manifest")
        for name, entry in manifest.files.items():
            _managed_path(root, name)
            if entry.created != (entry.original_sha256 is None) or not (entry.generated or entry.sha256):
                raise ManifestError(f"Inconsistent manifest entry: {name}")
        _validate_directories(root, manifest.directories, manifest.files)
    return manifest


def file_sha256(path: Path) -> str | None:
    try:
        with path.open("rb") as source:
            return hashlib.file_digest(source, "sha256").hexdigest()
    except FileNotFoundError:
        return None


def _backup_key(name: str) -> str:
    return hashlib.sha256(name.casefold().encode()).hexdigest()


def _retry_sharing(operation, *args, **kwargs):
    for delay in (0.025, 0.05, 0.1, 0.2, 0.4):
        try:
            return operation(*args, **kwargs)
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in {5, 32, 33}:
                raise
            sleep(delay)
    return operation(*args, **kwargs)


def _copy_atomic(target: Path, source: bytes | Path, *, staging: Path | None = None) -> None:
    temporary = None
    try:
        with NamedTemporaryFile(dir=staging or target.parent, prefix=".llgt-", delete=False) as sink:
            temporary = Path(sink.name)
            if isinstance(source, bytes):
                sink.write(source)
            else:
                with source.open("rb") as stream:
                    shutil.copyfileobj(stream, sink)
            sink.flush()
            os.fsync(sink.fileno())
        _retry_sharing(temporary.replace, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


@contextmanager
def game_lock(root: Path) -> Iterator[None]:
    """Serialize gateway and CLI operations on the same game, including across processes."""
    if os.name != "nt":
        import fcntl

        descriptor = os.open(root, os.O_RDONLY)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            os.close(descriptor)
        return

    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.ReleaseMutex.argtypes = kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    key = _backup_key(os.path.normcase(str(root)))
    handle = kernel.CreateMutexW(None, False, f"Local\\LLGT-{key}")
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if kernel.WaitForSingleObject(handle, 0xFFFFFFFF) not in {0, 0x80}:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            yield
        finally:
            kernel.ReleaseMutex(handle)
    finally:
        kernel.CloseHandle(handle)


def _remove_empty(path: Path) -> None:
    if path.is_dir() and not any(path.iterdir()):
        path.rmdir()


def _remove_directories(root: Path, directories: list[str]) -> None:
    for name in sorted(directories, key=lambda item: item.count("/"), reverse=True):
        _remove_empty(checked_path(root, name))


def recover_pending(root: Path) -> None:
    """Finish cleanup or undo an interrupted transaction while holding the game lock."""
    backup = checked_path(root, BACKUP_NAME)
    journal_path = checked_path(backup, _JOURNAL)
    stage = checked_path(backup, _STAGE)
    journal = _read_record(journal_path, _Journal)
    manifest_path = checked_path(root, MANIFEST_NAME)
    if journal is not None:
        _validate_directories(root, journal.directories, journal.snapshots)
        _validate_directories(root, journal.retired_directories, journal.snapshots)
        if any(name not in journal.snapshots for name in (*journal.new_backups, *journal.retired)):
            raise ManifestError("Invalid pending backup list")
        manifest = _read_record(manifest_path, Manifest)
        committed = manifest is None if journal.rollback else (
            manifest is not None and manifest.transaction == journal.transaction
        )
        if not committed:
            targets = {name: _managed_path(root, name) for name in journal.snapshots}
            for name, sha in journal.snapshots.items():
                if sha is not None and file_sha256(checked_path(stage, _backup_key(name))) != sha:
                    raise ManifestError(f"Transaction snapshot failed SHA-256 validation: {name}")
            for name, sha in journal.snapshots.items():
                target = targets[name]
                if file_sha256(target) == sha:
                    continue
                if sha is None:
                    _retry_sharing(target.unlink, missing_ok=True)
                else:
                    _copy_atomic(target, checked_path(stage, _backup_key(name)), staging=stage)
            for name in journal.new_backups:
                checked_path(backup, _backup_key(name)).unlink(missing_ok=True)
        if not committed or journal.rollback:
            _remove_directories(root, journal.directories)
        if committed and journal.rollback:
            for name in journal.snapshots:
                checked_path(backup, _backup_key(name)).unlink(missing_ok=True)
        if committed:
            for name in journal.retired:
                checked_path(backup, _backup_key(name)).unlink(missing_ok=True)
            _remove_directories(root, journal.retired_directories)
        journal_path.unlink()
    if stage.exists():
        if not stage.resolve().is_relative_to(root):
            raise ManifestError(f"Transaction directory is outside the game: {stage}")
        shutil.rmtree(stage)
    _remove_empty(backup)


def _apply(
    root: Path,
    changes: Mapping[str, bytes | Path | None],
    snapshots: dict[str, str | None],
    new_backups: list[str],
    directories: list[str],
    after: Manifest | None,
    *,
    retired: list[str] | None = None,
    retired_directories: list[str] | None = None,
) -> None:
    backup = checked_path(root, BACKUP_NAME)
    backup.mkdir(exist_ok=True)
    stage = checked_path(backup, _STAGE)
    stage.mkdir()
    try:
        for name, sha in snapshots.items():
            target = _managed_path(root, name)
            if sha is not None:
                saved = checked_path(stage, _backup_key(name))
                _copy_atomic(saved, target)
                if file_sha256(saved) != sha:
                    raise FileConflict([name])
            elif target.exists():
                raise FileConflict([name])
        journal = _Journal(
            transaction=after.transaction if after else uuid4().hex,
            rollback=after is None, snapshots=snapshots, new_backups=new_backups, directories=directories,
            retired=retired or [], retired_directories=retired_directories or [],
        )
        write_json_atomic(checked_path(backup, _JOURNAL), journal.model_dump())
        if after is not None:
            for name in sorted(directories, key=lambda item: item.count("/")):
                checked_path(root, name).mkdir(exist_ok=True)
        for name in new_backups:
            key = _backup_key(name)
            _copy_atomic(checked_path(backup, key), checked_path(stage, key), staging=stage)
        for name, content in changes.items():
            target = _managed_path(root, name)
            if content is None:
                _retry_sharing(target.unlink, missing_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                _copy_atomic(target, content, staging=stage)
                entry = after.files.get(name) if after else None
                expected = entry.sha256 if entry is not None else file_sha256(content)
                if file_sha256(target) != expected:
                    raise FileConflict([name])
        if after is None:
            checked_path(root, MANIFEST_NAME).unlink()
        else:
            write_json_atomic(checked_path(root, MANIFEST_NAME), after.model_dump())
    finally:
        recover_pending(root)


def deploy(
    root: Path,
    files: Mapping[str, bytes | Path],
    *,
    install: InstalledAdapter | None = None,
    generated: tuple[str, ...] = (),
    expected: Mapping[str, str] | None = None,
    retire: tuple[str, ...] = (),
) -> ManifestSummary:
    """Record the first snapshot and publish all changes as one transaction under game_lock."""
    previous = read_manifest(root)
    entries = dict(previous.files) if previous else {}
    directories = set(previous.directories) if previous else set()
    new_dirs = set()
    new_backups = []
    snapshots = {}
    for name in [*files, *generated]:
        target = _managed_path(root, name)
        current = file_sha256(target)
        entry = entries.get(name)
        runtime = name not in files
        required = expected.get(name) if expected else None
        if required is not None and current != required:
            raise FileConflict([name])
        if entry is not None and entry.original_sha256 is not None:
            stored = checked_path(checked_path(root, BACKUP_NAME), _backup_key(name))
            if file_sha256(stored) != entry.original_sha256:
                raise ManifestError(f"Original backup failed SHA-256 validation: {name}")
        if entry is None and current is not None:
            new_backups.append(name)
        snapshots[name] = current
        original = entry.original_sha256 if entry else current
        sha = current
        if not runtime:
            content = files[name]
            sha = hashlib.sha256(content).hexdigest() if isinstance(content, bytes) else file_sha256(content)
        for parent in target.parents:
            if parent == root:
                break
            if not parent.exists():
                new_dirs.add(parent.relative_to(root).as_posix())
            elif not parent.is_dir():
                raise ManifestError(f"Expected a deployment directory: {parent}")
        entries[name] = _ManagedFile(
            created=original is None, original_sha256=original, sha256=sha, generated=runtime,
        )

    changes: dict[str, Path | bytes | None] = dict(files)
    retired = []
    for name in retire:
        if name in files or name in generated or name not in entries:
            raise ManifestError(f"Invalid retired deployment file: {name}")
        entry = entries.pop(name)
        snapshots[name] = file_sha256(_managed_path(root, name))
        original = None
        if entry.original_sha256 is not None:
            original = checked_path(checked_path(root, BACKUP_NAME), _backup_key(name))
            if file_sha256(original) != entry.original_sha256:
                raise ManifestError(f"Original backup failed SHA-256 validation: {name}")
            retired.append(name)
        changes[name] = original
    active_parents = {parent.as_posix() for name in entries for parent in Path(name).parents}
    retired_directories = sorted(directories - active_parents)
    directories.intersection_update(active_parents)

    if len({name.casefold() for name in entries}) != len(entries):
        raise ManifestError("Deployment contains case-insensitive path aliases")
    settings = install or (previous.install if previous else None)
    after = Manifest(transaction=uuid4().hex, install=settings, files=entries,
                     directories=sorted(directories | new_dirs))
    _apply(root, changes, snapshots, new_backups, sorted(new_dirs), after,
           retired=retired, retired_directories=retired_directories)
    created = sum(entry.created for entry in entries.values())
    return ManifestSummary(
        root, settings is not None, settings.profile_id if settings else None,
        settings.engine_type if settings else None, settings.unity_mode if settings else None,
        len(entries), created, len(entries) - created, root / MANIFEST_NAME, written=len(changes),
    )


def rollback(root: Path, *, force: bool = False) -> RollbackSummary:
    with game_lock(root):
        recover_pending(root)
        manifest = read_manifest(root)
        if manifest is None:
            return RollbackSummary(root)
        changes = {}
        snapshots = {}
        conflicts = []
        restored = removed = 0
        backup = checked_path(root, BACKUP_NAME)
        for name, entry in manifest.files.items():
            current = file_sha256(_managed_path(root, name))
            snapshots[name] = current
            if not entry.generated and current != entry.sha256:
                conflicts.append(name)
            if entry.created:
                changes[name] = None
                removed += current is not None
            else:
                saved = checked_path(backup, _backup_key(name))
                if file_sha256(saved) != entry.original_sha256:
                    raise ManifestError(f"Original backup failed SHA-256 validation: {name}")
                changes[name] = saved
                restored += 1
        if conflicts and not force:
            raise FileConflict(sorted(conflicts))
        _apply(root, changes, snapshots, [], manifest.directories, None)
        return RollbackSummary(root, restored, removed)
