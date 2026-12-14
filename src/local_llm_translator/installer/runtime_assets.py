"""Official release catalog, verified staging, and transactional publication."""

from __future__ import annotations

import hashlib
import json
import shutil
import stat
import subprocess
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from typing import Literal
from urllib.parse import urljoin, urlsplit
from uuid import uuid4

import httpx

from ..config import write_json_atomic
from .assets import (
    TMP_ARCHIVE_URL, TMP_FONT, TMP_PROVENANCE, asset_directory, find_renpy_font, font_license,
    has_ofl, managed_asset_root, regular_file, unity_bundle,
)
from .detector import BEPINEX_PLUGIN, PROTECTED_BINARY, DetectedGame, is_link, pe_architecture
from .manifest import _copy_atomic, checked_path, file_sha256, game_lock
from .unity import (
    _is_package_file, is_translator_file, managed_runtime_gaps, unity_asset_plan, unity_package_requirements,
)

_NOTO = "https://raw.githubusercontent.com/notofonts/noto-cjk/Sans2.004/"
_BEPINEX = "https://github.com/BepInEx/BepInEx/releases/download/"
_XUNITY = "https://github.com/bbepis/XUnity.AutoTranslator/releases/download/v5.6.4/"
_HOSTS = {"github.com", "raw.githubusercontent.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"}
_MAX_DOWNLOAD = 256 * 1024**2
_MAX_EXTRACTED = 512 * 1024**2
_MAX_FILES = 4096
_MANIFEST = "manifest.json"
_TMP_PACK = "unity_tmp_fonts"
_CUSTOM_DLL = f"{BEPINEX_PLUGIN}/Translators/CustomTranslate.dll"

Category = Literal["font", "unity_loader", "unity_translator", "unity_tmp_font"]
State = Literal["ready", "missing", "downloading", "extracting", "error"]


@dataclass(frozen=True, slots=True)
class RuntimePack:
    id: str
    name: str
    category: Category
    version: str
    license: str
    description: str
    optional: bool
    approx_size_mb: float
    urls: tuple[str, ...]
    variants: tuple[str, ...] = ()


def _noto(region: str, size: float) -> RuntimePack:
    family = f"NotoSans{region}"
    return RuntimePack(
        f"font_noto_{region.lower()}", f"Noto Sans {region}", "font", "2.004", "SIL OFL 1.1",
        "Static Ren'Py CJK fallback font", False, size,
        (f"{_NOTO}Sans/SubsetOTF/{region}/{family}-Regular.otf", f"{_NOTO}LICENSE"),
    )


def _loader(runtime: str, arch: str, size: float) -> RuntimePack:
    mono = runtime == "mono"
    version = "5.4.23.6" if mono else "6.0.0-pre.2"
    name = f"BepInEx_win_{arch}_{version}" if mono else f"BepInEx-Unity.IL2CPP-win-{arch}-{version}"
    return RuntimePack(
        f"unity_bepinex_{runtime}_{arch}", f"BepInEx {runtime.upper()} {arch}", "unity_loader",
        version, "MIT / LGPL", "Unity Windows loader and runtime dependencies", False, size,
        (f"{_BEPINEX}v{version}/{name}.zip",), (f"mono_{arch}" if mono else arch,),
    )


def _translator(mono: bool) -> RuntimePack:
    runtime = "mono" if mono else "il2cpp"
    suffix = "" if mono else "-IL2CPP"
    return RuntimePack(
        f"unity_xunity_{runtime}", f"XUnity.AutoTranslator {runtime.upper()}", "unity_translator",
        "5.6.4", "MIT", "XUnity translator, redirector, and translation endpoints", False, 0.76,
        (f"{_XUNITY}XUnity.AutoTranslator-BepInEx{suffix}-5.6.4.zip",),
        ("mono_x64", "mono_x86") if mono else ("x64", "x86"),
    )


CATALOG = {pack.id: pack for pack in (
    _noto("SC", 8.3), _noto("TC", 5.7),
    _loader("mono", "x64", 0.64), _loader("mono", "x86", 0.64),
    _loader("il2cpp", "x64", 34), _loader("il2cpp", "x86", 31),
    _translator(True), _translator(False),
    RuntimePack(
        _TMP_PACK, "XUnity TMP CJK font bundles", "unity_tmp_font", "2026-12-01",
        "MIT / SIL OFL 1.1 / Arial Unicode MS separate terms",
        "Versioned CJK font bundles distributed in the XUnity release", True, 190,
        (TMP_ARCHIVE_URL, f"{_NOTO}LICENSE"),
    ),
)}


class AssetError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class DownloadProgress:
    state: State
    downloaded_bytes: int = 0
    total_bytes: int | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class PackStatus:
    id: str
    name: str
    category: Category
    version: str
    license: str
    description: str
    optional: bool
    approx_size_mb: float
    installed: bool
    state: State
    downloaded_bytes: int
    total_bytes: int | None
    error: str | None


@dataclass(frozen=True, slots=True)
class AssetStatus:
    managed_dir: Path
    legacy_source_dir: Path | None
    packs: list[PackStatus]


_progress: dict[tuple[Path, str], DownloadProgress] = {}
_progress_lock = Lock()


def _store_root(data_dir: Path) -> Path:
    checked_path(data_dir.resolve(), "runtime_assets")
    return managed_asset_root(data_dir)


def _set_progress(root: Path, pack: str, **changes) -> None:
    with _progress_lock:
        key = (root, pack)
        _progress[key] = replace(_progress.get(key, DownloadProgress("missing")), **changes)


def _read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_bytes())
    except FileNotFoundError:
        return {}
    except (ValueError, UnicodeError) as exc:
        raise AssetError(f"Invalid runtime asset metadata: {path.name}") from exc
    if not isinstance(value, dict):
        raise AssetError(f"Invalid runtime asset metadata: {path.name}")
    return value


def _records(manifest: dict) -> dict:
    records = manifest.get("packs", {})
    if not isinstance(records, dict) or any(not isinstance(record, dict) for record in records.values()):
        raise AssetError("Invalid runtime asset manifest pack records")
    return records


def _pack_path(root: Path, name: str, pack: RuntimePack) -> Path:
    if not isinstance(name, str):
        raise AssetError("Invalid runtime asset manifest filename")
    parts = name.split("/", 1)
    filename = parts[-1]
    if pack.category == "font":
        font = urlsplit(pack.urls[0]).path.rsplit("/", 1)[-1]
        allowed = name in {font, f"{font.split('-')[0]}-OFL.txt"}
    elif pack.category == "unity_tmp_font":
        allowed = len(parts) == 2 and parts[0] == "customfont" and (
            filename == "LICENSE.txt" or TMP_FONT.fullmatch(filename) is not None
        )
    else:
        allowed = (
            len(parts) == 2 and parts[0] in pack.variants
            and _is_package_file(filename, not pack.variants[0].startswith("mono_"))
            and is_translator_file(filename) == (pack.category == "unity_translator")
        )
    if not allowed:
        raise AssetError(f"File is outside runtime pack {pack.id}: {name}")
    return checked_path(root, name)


def _record_files(record: dict) -> list[str]:
    names = record.get("files", [])
    if (not isinstance(names, list) or not all(isinstance(name, str) for name in names)
            or len({name.casefold() for name in names}) != len(names)):
        raise AssetError("Invalid runtime asset manifest file list")
    return names


def _installed(root: Path, manifest: dict, pack: RuntimePack, *, verify: bool = False) -> bool:
    record = _records(manifest).get(pack.id, {})
    if record.get("version") != pack.version or not (names := _record_files(record)):
        return False
    sizes = record.get("file_sizes", {})
    hashes = record.get("file_sha256", {})
    if not isinstance(sizes, dict) or not isinstance(hashes, dict):
        raise AssetError("Invalid runtime asset manifest file metadata")
    for name in names:
        path = _pack_path(root, name, pack)
        if not regular_file(path) or path.stat().st_size != sizes.get(name):
            return False
        if verify and (not hashes.get(name) or file_sha256(path) != hashes[name]):
            return False
    return True


def asset_status(data_dir: Path, legacy_source_dir: Path | None = None) -> AssetStatus:
    root = _store_root(data_dir)
    manifest = _read_json(checked_path(root, _MANIFEST))
    with _progress_lock:
        progress = {pack: _progress.get((root, pack)) for pack in CATALOG}
    packs = []
    for pack in CATALOG.values():
        installed = _installed(root, manifest, pack)
        current = progress[pack.id]
        if current is None or current.state in {"ready", "missing"}:
            current = replace(current, state="ready" if installed else "missing") if current else (
                DownloadProgress("ready" if installed else "missing")
            )
        packs.append(PackStatus(
            pack.id, pack.name, pack.category, pack.version, pack.license, pack.description,
            pack.optional, pack.approx_size_mb, installed, current.state, current.downloaded_bytes,
            current.total_bytes, current.error,
        ))
    return AssetStatus(root, legacy_source_dir, packs)


def _trusted_url(url: str) -> None:
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or parsed.hostname not in _HOSTS or parsed.port not in {None, 443}
            or parsed.username is not None or parsed.password is not None or parsed.fragment):
        raise AssetError("Runtime assets require HTTPS URLs on official GitHub hosts")


def _download(
    client: httpx.Client, url: str, output: Path, root: Path, pack: str, offset: int,
) -> tuple[str, int]:
    digest = hashlib.sha256()
    for _ in range(8):
        _trusted_url(url)
        with client.stream("GET", url, follow_redirects=False) as response:
            if response.is_redirect and "location" in response.headers:
                url = urljoin(url, response.headers["location"])
                continue
            if not response.is_success:
                raise AssetError(f"Official download for {pack} returned HTTP {response.status_code}")
            header = response.headers.get("content-length", "")
            total = int(header) if header.isascii() and header.isdecimal() else None
            if total is not None and total > _MAX_DOWNLOAD:
                raise AssetError(f"Download for {pack} exceeds the size limit")
            downloaded = 0
            _set_progress(root, pack, total_bytes=None if total is None else offset + total)
            with output.open("wb") as stream:
                for chunk in response.iter_bytes(chunk_size=128 * 1024):
                    downloaded += len(chunk)
                    if downloaded > _MAX_DOWNLOAD:
                        raise AssetError(f"Download for {pack} exceeds the size limit")
                    stream.write(chunk)
                    digest.update(chunk)
                    _set_progress(root, pack, downloaded_bytes=offset + downloaded)
            return digest.hexdigest(), offset + downloaded
    raise AssetError(f"Too many redirects downloading {pack}")


def _member_path(name: str, root: Path) -> str:
    relative = name.removesuffix("/")
    checked_path(root, relative)
    if any(PROTECTED_BINARY.fullmatch(part) for part in relative.split("/")):
        raise AssetError(f"Protected binary in runtime archive: {relative}")
    return relative


def _check_limits(count: int, size: int) -> None:
    if count > _MAX_FILES or size > _MAX_EXTRACTED:
        raise AssetError("Runtime archive exceeds the extracted size or file count limit")


def _extract_zip(archive: Path, output: Path, pack: RuntimePack) -> None:
    il2cpp = not pack.variants[0].startswith("mono_")
    with zipfile.ZipFile(archive) as source:
        members = source.infolist()
        _check_limits(len(members), sum(member.file_size for member in members))
        selected = []
        seen = set()
        for member in members:
            name = _member_path(member.orig_filename, output)
            kind = stat.S_IFMT(member.external_attr >> 16)
            if (kind not in {0, stat.S_IFDIR if member.is_dir() else stat.S_IFREG}
                    or member.external_attr & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise AssetError(f"Archive links and special files are unsupported: {name}")
            if name.casefold() in seen:
                raise AssetError(f"Duplicate runtime archive path: {name}")
            seen.add(name.casefold())
            if not member.is_dir() and _is_package_file(name, il2cpp):
                selected.append((name, member))
        # A translator ZIP shares the variant directory with the loader ZIP.
        # Limit each pack to its own namespace so a later install cannot overwrite the other pack.
        selected = [
            (name, member) for name, member in selected
            if is_translator_file(name) == (pack.category == "unity_translator")
        ]
        requirements = unity_package_requirements(il2cpp)[pack.category == "unity_translator"]
        if not {name.casefold() for name, _ in selected}.issuperset(name.casefold() for name in requirements):
            raise AssetError(f"Official archive is missing required runtime files for {pack.id}")
        for name, member in selected:
            dest = checked_path(output, f"{pack.variants[0]}/{name}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            with source.open(member) as stream, dest.open("wb") as sink:
                shutil.copyfileobj(stream, sink)
        if pack.category == "unity_loader":
            arch = pack.variants[0].removeprefix("mono_")
            if pe_architecture(output / pack.variants[0] / "winhttp.dll") != arch:
                raise AssetError(f"Downloaded Unity loader does not match {arch}")
        for variant in pack.variants[1:]:
            shutil.copytree(output / pack.variants[0], output / variant)


def _tar(*args: str) -> bytes:
    command = "tar.exe" if shutil.which("tar.exe") else "tar"
    try:
        result = subprocess.run([command, *args], check=True, capture_output=True, timeout=300)
    except (OSError, subprocess.SubprocessError) as exc:
        raise AssetError("Could not process the TMP .7z archive. Install or update bsdtar (Windows tar.exe) with 7z support.") from exc
    return result.stdout


def _extract_tmp(archive: Path, license_file: Path, output: Path, isolated: Path) -> None:
    names = _tar("-tf", str(archive)).splitlines()
    _check_limits(len(names), 0)
    entries = _tar("-tvf", str(archive)).splitlines()
    if len(names) != len(entries):
        raise AssetError("Inconsistent listing for the TMP .7z archive")
    seen = set()
    regular = {}
    for raw, entry in zip(names, entries, strict=True):
        name = _member_path(raw.decode("utf-8"), isolated)
        fields = entry.split(maxsplit=8)
        if (len(fields) != 9 or fields[0][:1] not in {b"-", b"d"}
                or not fields[4].isdigit() or fields[8] != raw or name.casefold() in seen):
            raise AssetError(f"Unsafe TMP archive entry (links and special files are unsupported): {name}")
        seen.add(name.casefold())
        if fields[0].startswith(b"-"):
            regular[name] = int(fields[4])
    _check_limits(len(names), sum(regular.values()))
    if not has_ofl(license_file):
        raise AssetError("Missing SIL Open Font License for Noto TMP font bundles")
    isolated.mkdir()
    _tar("-xf", str(archive), "-C", str(isolated), "--no-same-owner", "--no-same-permissions")
    fonts = checked_path(output, "customfont")
    fonts.mkdir()
    installed = set()
    for name, size in regular.items():
        path = checked_path(isolated, name)
        if not regular_file(path) or path.stat().st_size != size:
            raise AssetError(f"TMP archive extraction did not match its listing: {name}")
        if TMP_FONT.fullmatch(path.name) and unity_bundle(path):
            if path.name.casefold() in installed:
                raise AssetError(f"Duplicate TMP bundle filename: {path.name}")
            shutil.copyfile(path, fonts / path.name)
            installed.add(path.name.casefold())
    if not installed:
        raise AssetError("No valid UnityFS TMP font bundles in the official archive")
    (fonts / "LICENSE.txt").write_text(
        TMP_PROVENANCE + "\nXUnity.AutoTranslator is released under the MIT license.\n"
        "Arial Unicode MS bundles retain the font's separate licensing terms.\n"
        "https://learn.microsoft.com/en-us/typography/font-list/arial-unicode-ms\n\n"
        "Noto Sans CJK fonts are covered by the SIL Open Font License below.\n\n"
        + license_file.read_text(encoding="utf-8"), encoding="utf-8", newline="\n",
    )


def _prepare_pack(client: httpx.Client, root: Path, pack: RuntimePack, stage: Path) -> tuple[Path, str]:
    output = stage / "files"
    output.mkdir()
    if pack.category == "font":
        name = urlsplit(pack.urls[0]).path.rsplit("/", 1)[-1]
        targets = (output / name, output / (name.split("-")[0] + "-OFL.txt"))
    else:
        targets = (stage / "archive", stage / "noto-license")[:len(pack.urls)]
    digests = []
    downloaded = 0
    for url, dest in zip(pack.urls, targets, strict=True):
        digest, downloaded = _download(client, url, dest, root, pack.id, downloaded)
        digests.append(digest)
    _set_progress(root, pack.id, state="extracting", total_bytes=downloaded)
    if pack.category == "font":
        if font_license(targets[0]) != targets[1]:
            raise AssetError(f"Invalid static font or SIL Open Font License in {pack.id}")
    elif pack.category == "unity_tmp_font":
        _extract_tmp(*targets, output, stage / "extracted")
    else:
        _extract_zip(targets[0], output, pack)
    digest = digests[0] if len(digests) == 1 else hashlib.sha256("".join(digests).encode("ascii")).hexdigest()
    return output, digest


def _recover(root: Path, staging: Path) -> None:
    transaction = checked_path(staging, "transaction")
    if not transaction.exists():
        return
    pending = _read_json(checked_path(transaction, "pending.json"))
    manifest = _read_json(checked_path(root, _MANIFEST))
    if pending and manifest.get("transaction") != pending.get("transaction"):
        pack = CATALOG.get(pending.get("pack"))
        snapshots = pending.get("snapshots")
        directories = pending.get("directories")
        if pack is None or not isinstance(snapshots, dict) or not isinstance(directories, list):
            raise AssetError("Invalid runtime asset recovery journal")
        targets = {name: _pack_path(root, name, pack) for name in snapshots}
        parents = {parent for target in targets.values() for parent in target.parents if parent.is_relative_to(root)}
        if any(not isinstance(name, str) or checked_path(root, name) not in parents for name in directories):
            raise AssetError("Invalid runtime asset recovery directories")
        for name, saved in snapshots.items():
            target = targets[name]
            if saved is None:
                target.unlink(missing_ok=True)
            else:
                if not isinstance(saved, str) or not saved.isascii() or not saved.isdecimal():
                    raise AssetError("Invalid runtime asset recovery backup name")
                _copy_atomic(target, checked_path(transaction, saved), staging=transaction)
        for name in directories:
            directory = checked_path(root, name)
            if directory.is_dir() and not any(directory.iterdir()):
                directory.rmdir()
    if transaction.resolve().is_relative_to(staging):
        shutil.rmtree(transaction)


def _publish(root: Path, staging: Path, pack: RuntimePack, source: Path, digest: str) -> None:
    manifest_path = checked_path(root, _MANIFEST)
    manifest = _read_json(manifest_path)
    records = _records(manifest)
    files = {
        path.relative_to(source).as_posix(): path for path in sorted(source.rglob("*")) if path.is_file()
    }
    current = {name.casefold() for name in files}
    previous = [name for name in _record_files(records.get(pack.id, {})) if name.casefold() not in current]
    targets = {name: _pack_path(root, name, pack) for name in sorted(set(previous) | files.keys())}
    transaction = checked_path(staging, "transaction")
    transaction.mkdir()
    try:
        snapshots = {}
        directories = set()
        for index, (name, target) in enumerate(targets.items()):
            snapshots[name] = None
            if target.exists():
                saved = str(index)
                shutil.copy2(target, transaction / saved)
                snapshots[name] = saved
            if name in files:
                directories.update(parent.relative_to(root).as_posix() for parent in target.parents
                                   if parent != root and parent.is_relative_to(root) and not parent.exists())
        token = uuid4().hex
        write_json_atomic(transaction / "pending.json", {
            "transaction": token, "pack": pack.id, "snapshots": snapshots,
            "directories": sorted(directories, key=lambda name: name.count("/"), reverse=True),
        })
        records[pack.id] = {
            "version": pack.version, "installed_at": datetime.now(UTC).isoformat(),
            "sha256": digest, "files": list(files), "license": pack.license, "urls": list(pack.urls),
            "file_sizes": {name: path.stat().st_size for name, path in files.items()},
            "file_sha256": {name: file_sha256(path) for name, path in files.items()},
        }
        for name, target in targets.items():
            if name in files:
                target.parent.mkdir(parents=True, exist_ok=True)
                files[name].replace(target)
            else:
                target.unlink(missing_ok=True)
        write_json_atomic(manifest_path, {"version": 1, "transaction": token, "packs": records})
    finally:
        _recover(root, staging)


def download_packs(
    data_dir: Path, packs: Iterable[str], *, force: bool = False, client: httpx.Client | None = None,
    transport: httpx.BaseTransport | None = None,
) -> None:
    ids = list(dict.fromkeys(packs))
    if unknown := [name for name in ids if name not in CATALOG]:
        raise AssetError("Unknown runtime asset packs: " + ", ".join(unknown))
    if not ids:
        return
    if client is not None and transport is not None:
        raise ValueError("Provide a runtime asset client or a transport")
    root = _store_root(data_dir)
    root.mkdir(parents=True, exist_ok=True)
    if client is None:
        with httpx.Client(transport=transport, timeout=60, trust_env=transport is None) as session:
            _download_packs(root, ids, force, session)
    else:
        _download_packs(root, ids, force, client)


def _download_packs(root: Path, ids: list[str], force: bool, client: httpx.Client) -> None:
    with game_lock(root):
        staging = checked_path(root, ".staging")
        staging.mkdir(exist_ok=True)
        _recover(root, staging)
        for path in staging.iterdir():
            if path.is_dir() and any(path.name.startswith(f"{name}-") for name in CATALOG):
                checked_path(staging, path.name)
                if path.resolve().is_relative_to(staging):
                    shutil.rmtree(path)
        for name in ids:
            pack = CATALOG[name]
            if not force and _installed(root, _read_json(checked_path(root, _MANIFEST)), pack, verify=True):
                _set_progress(root, name, state="ready", error=None)
                continue
            _set_progress(root, name, state="downloading", downloaded_bytes=0, total_bytes=None, error=None)
            try:
                with TemporaryDirectory(dir=staging, prefix=f"{name}-") as directory:
                    files, digest = _prepare_pack(client, root, pack, Path(directory))
                    _publish(root, staging, pack, files, digest)
            except (OSError, ValueError, httpx.HTTPError, zipfile.BadZipFile, RuntimeError) as exc:
                error = (f"Could not download {name} from GitHub: {type(exc).__name__}"
                         if isinstance(exc, httpx.HTTPError) else str(exc))
                _set_progress(root, name, state="error", error=error)
                raise AssetError(error) from exc
            _set_progress(root, name, state="ready")


def required_packs_for_game(
    game: DetectedGame, *, target_lang: str, override_font: bool, include_optional_tmp_fonts: bool = False,
) -> list[str]:
    if game.engine == "renpy" and override_font:
        return ["font_noto_tc" if target_lang.casefold() == "zh-tw" else "font_noto_sc"]
    if game.engine != "unity" or game.architecture is None:
        return []
    runtime = "il2cpp" if game.engine_type.startswith("unity_il2cpp_") else "mono"
    required = []
    if game.unity_adapter_kind is None:
        required.extend((f"unity_bepinex_{runtime}_{game.architecture}", f"unity_xunity_{runtime}"))
    elif game.unity_adapter_kind == "bepinex":
        loader, translator = managed_runtime_gaps(game)
        if loader:
            required.append(f"unity_bepinex_{runtime}_{game.architecture}")
        if translator or not checked_path(game.game_root, _CUSTOM_DLL).is_file():
            required.append(f"unity_xunity_{runtime}")
    if include_optional_tmp_fonts and override_font and game.unity_adapter_kind != "reipatcher":
        required.append(_TMP_PACK)
    return required


def missing_packs_for_game(
    game: DetectedGame, *, target_lang: str, override_font: bool, asset_source: Path | None = None,
    fallback_asset_source: Path | None = None, include_optional_tmp_fonts: bool = True,
) -> tuple[list[str], list[str]]:
    requested = required_packs_for_game(
        game, target_lang=target_lang, override_font=override_font,
        include_optional_tmp_fonts=include_optional_tmp_fonts,
    )
    sources = [asset_directory(path, game.game_root) for path in (fallback_asset_source, asset_source)
               if path is not None and path.is_dir()]
    if game.engine == "renpy":
        font = any(find_renpy_font(source, target_lang=target_lang) for source in sources)
        return ([] if font else requested), []
    if game.engine != "unity" or not requested:
        return [], []
    assets: dict[str, Path] = {}
    tmp_available = False
    for source in sources:
        selected, fallback = unity_asset_plan(source, game, include_fonts=_TMP_PACK in requested)
        bootstrap = next((path for name, path in selected.items() if name.casefold() == "winhttp.dll"), None)
        compatible = (fallback_asset_source is None or bootstrap is None
                      or pe_architecture(bootstrap) == game.architecture)
        assets.update((name.casefold(), path) for name, path in selected.items()
                      if compatible or is_translator_file(name))
        tmp_available |= fallback is not None
    installed_assets, installed_fallback = unity_asset_plan(
        game.game_root, game, include_fonts=_TMP_PACK in requested,
    )
    for name, path in installed_assets.items():
        assets.setdefault(name.casefold(), path)
    loader, translator = unity_package_requirements(game.engine_type.startswith("unity_il2cpp_"))
    if game.unity_bepinex_managed:
        loader, translator = managed_runtime_gaps(game)
    elif game.unity_adapter_kind is not None:
        translator = (_CUSTOM_DLL,)
    missing = []
    for name in requested:
        if name == _TMP_PACK:
            continue
        is_loader = CATALOG[name].category == "unity_loader"
        members = loader if is_loader else translator
        bootstrap = assets.get("winhttp.dll")
        if (not all(member.casefold() in assets for member in members)
                or (is_loader and (bootstrap is None or pe_architecture(bootstrap) != game.architecture))):
            missing.append(name)
    optional = [_TMP_PACK] if _TMP_PACK in requested and not (tmp_available or installed_fallback) else []
    return missing, optional
