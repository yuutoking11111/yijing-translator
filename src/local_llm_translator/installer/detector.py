from __future__ import annotations

import hashlib
import re
import stat
import struct
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

Architecture = Literal["x86", "x64"]
InstallationStatus = Literal["installed", "external", "not_installed", "invalid"]
UnityLoaderKind = Literal["none", "bepinex", "reipatcher", "both"]

MANIFEST_NAME = ".llgt_manifest.json"
XUNITY_CORE = "XUnity.AutoTranslator.Plugin.Core.dll"
BEPINEX_PLUGIN = "BepInEx/plugins/XUnity.AutoTranslator"
BEPINEX_INI = "BepInEx/config/AutoTranslatorConfig.ini"
REIPATCHER_INI = "AutoTranslator/Config.ini"
PROFILE_PATTERN = r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}"
PROTECTED_BINARY = re.compile(
    r"^(?:renpythief(?:launcher)?\.exe|renpyvoiceagent\.exe|cli\.exe|"
    r"(?:renpyhook|rpgmakerhook).*\.dll)$", re.IGNORECASE,
)
_UNITY_VERSION = re.compile(rb"\b((?:5|20[1-3]\d|60\d\d)\.\d+\.\d+[a-z]\d+)\b")
_NON_GAME_EXE = {"unitycrashhandler32.exe", "unitycrashhandler64.exe", "unins000.exe"}


def is_link(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def pe_architecture(path: Path) -> Architecture | None:
    if PROTECTED_BINARY.fullmatch(path.name) or is_link(path):
        return None
    try:
        with path.open("rb") as executable:
            header = executable.read(64)
            if len(header) != 64 or header[:2] != b"MZ":
                return None
            offset = struct.unpack_from("<I", header, 60)[0]
            if offset < 64:
                return None
            executable.seek(offset)
            pe = executable.read(6)
            if len(pe) == 6 and pe[:4] == b"PE\0\0":
                return {0x014C: "x86", 0x8664: "x64"}.get(struct.unpack_from("<H", pe, 4)[0])
    except OSError:
        pass
    return None


def safe_profile(name: str) -> str:
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")
    if slug and name.isascii() and len(slug) <= 64:
        return slug
    suffix = hashlib.sha256(name.encode()).hexdigest()[:10]
    return f"{slug[:48].rstrip('-') or 'game'}-{suffix}"


def game_location(path: str | Path) -> tuple[Path, Path | None]:
    supplied = Path(path).expanduser()
    if is_link(supplied):
        raise ValueError("Game path is a symbolic link or reparse point")
    selected = supplied.resolve(strict=True)
    if selected.is_dir():
        return selected, None
    if selected.is_file() and selected.suffix.lower() == ".exe":
        if PROTECTED_BINARY.fullmatch(selected.name):
            raise ValueError("The selected executable is outside the supported game files")
        return selected.parent, selected
    raise ValueError("Game path must be a directory or an .exe file")


def _directory(path: Path) -> bool:
    return not is_link(path) and path.is_dir()


def _file_below(root: Path, relative: str) -> bool:
    from .manifest import ManifestError, checked_path

    try:
        return checked_path(root, relative).is_file()
    except ManifestError:
        return False


def _unity_version(data_dir: Path) -> str | None:
    for name in ("globalgamemanagers", "data.unity3d", "mainData"):
        path = data_dir / name
        if not _file_below(data_dir, name):
            continue
        try:
            with path.open("rb") as stream:
                match = _UNITY_VERSION.search(stream.read(4096))
        except OSError:
            continue
        if match:
            return match[1].decode("ascii")
    return None


def _renpy_data(root: Path) -> bool:
    game = root / "game"
    if not _directory(game):
        return False
    for folder, directories, files in game.walk():
        directories[:] = [name for name in directories if not is_link(folder / name)]
        if any(name.lower().endswith((".rpyc", ".rpa")) and not is_link(folder / name) for name in files):
            return True
    return False


def _launcher_name(name: str) -> str:
    return "".join(character for character in unicodedata.normalize("NFKC", name).casefold() if character.isalnum())


def _renpy_executable(root: Path, children: list[Path], candidates: list[Path]) -> Path | None:
    if len(candidates) <= 1:
        return candidates[0] if candidates else None
    scripts = {
        path.stem.casefold() for path in children
        if path.suffix.lower() in {".py", ".sh"} and not is_link(path) and path.is_file()
    }
    matches = [path for path in candidates if path.stem.casefold() in scripts]
    if not matches and (folder_name := _launcher_name(root.name)):
        matches = [path for path in candidates if _launcher_name(path.stem) == folder_name]
    return matches[0] if len(matches) == 1 else None


@dataclass(frozen=True, slots=True)
class DetectedGame:
    game_root: Path
    executable: Path | None
    engine: Literal["unity", "renpy", "unknown"]
    engine_type: str
    architecture: Architecture | None
    profile_id: str
    installation_status: InstallationStatus
    warnings: list[str] = field(default_factory=list)
    unity_data_dir: Path | None = None
    installed_files: int = 0
    can_rollback: bool = False
    unity_loader_kind: UnityLoaderKind = "none"
    unity_adapter_kind: Literal["bepinex", "reipatcher"] | None = None
    unity_bepinex_managed: bool = False
    unity_recommended_asset_source: Path | None = None
    unity_version: str | None = None


def detect_game(path: str | Path) -> DetectedGame:
    from .manifest import ManifestError, read_manifest

    root, executable = game_location(path)
    warnings = []
    children = sorted(root.iterdir(), key=lambda item: (item.name.casefold(), item.name))
    candidates = [
        item for item in children
        if item.suffix.lower() == ".exe" and item.name.casefold() not in _NON_GAME_EXE
        and not PROTECTED_BINARY.fullmatch(item.name) and not is_link(item) and item.is_file()
    ]
    executables = {item.stem.casefold(): item for item in candidates}
    data_dirs = [item for item in children if item.name.lower().endswith("_data") and _directory(item)]
    if executable is not None:
        matching = [item for item in data_dirs if item.name[:-5].casefold() == executable.stem.casefold()]
        data_dirs = matching or data_dirs
    else:
        matching = [item for item in data_dirs if item.name[:-5].casefold() in executables]
        data_dirs = matching or data_dirs

    data_dir = None
    unity_runtime = None
    for item in data_dirs:
        if (root / "GameAssembly.dll").is_file() or _directory(item / "il2cpp_data"):
            data_dir, unity_runtime = item, "il2cpp"
            break
        if _directory(item / "Managed"):
            data_dir, unity_runtime = item, "mono"
            break

    if unity_runtime:
        engine = "unity"
        if executable is None:
            executable = executables.get(data_dir.name[:-5].casefold())
        if executable is None and len(executables) == 1:
            executable = next(iter(executables.values()))
    else:
        lib = root / "lib"
        versions = {
            item.name[:3].lower() for item in lib.iterdir()
            if item.name.lower().startswith(("py3-", "py2-")) and _directory(item)
        } if _directory(lib) else set()
        if _directory(root / "game") and (_directory(root / "renpy") or versions or _renpy_data(root)):
            engine = "renpy"
            if executable is None:
                executable = _renpy_executable(root, children, candidates)
            engine_type = "renpy_8" if "py3" in versions else "renpy_7" if "py2" in versions else "renpy_unknown"
            if engine_type == "renpy_unknown":
                warnings.append("Ren'Py runtime version could not be determined.")
            if len(versions) > 1:
                warnings.append("Both Python 2 and Python 3 runtimes were found.")
        else:
            engine = engine_type = "unknown"
            if executable is None:
                executable = executables.get(root.name.casefold())
                if executable is None and len(executables) == 1:
                    executable = next(iter(executables.values()))
            warnings.append("No supported game engine was detected.")

    architecture = pe_architecture(executable) if executable else None
    if unity_runtime:
        engine_type = f"unity_{unity_runtime}_{architecture or 'unknown'}"
        if architecture is None:
            warnings.append("Unity bitness could not be determined. Select the game's x86 or x64 executable.")
        if len(data_dirs) > 1:
            warnings.append(f"Multiple Unity data directories found. Selected {data_dir.name}.")

    profile = safe_profile(root.name)
    status: InstallationStatus = "not_installed"
    has_bepinex = has_bepinex_xunity = has_reipatcher = False
    if engine == "unity":
        has_bepinex_xunity = _file_below(root, f"{BEPINEX_PLUGIN}/{XUNITY_CORE}")
        has_bepinex = _directory(root / "BepInEx") or _file_below(root, "winhttp.dll")
        has_reipatcher = _file_below(data_dir, f"Managed/{XUNITY_CORE}") or (
            _directory(root / "ReiPatcher") and _file_below(root, REIPATCHER_INI)
        )
        if has_bepinex or has_reipatcher:
            status = "external"
        if has_reipatcher:
            warnings.append("检测到 ReiPatcher 或托管层 XUnity.AutoTranslator。")
        if has_bepinex_xunity:
            warnings.append("检测到 BepInEx 与 XUnity.AutoTranslator。")
        elif has_bepinex:
            warnings.append("检测到 BepInEx 加载器文件。")
        loader_entries = (root / "BepInEx").iterdir() if _directory(root / "BepInEx") else ()
        if any(re.fullmatch(r"preloader_.*\.log", entry.name, re.I)
               and not is_link(entry) and entry.is_file() for entry in (*children, *loader_entries)):
            warnings.append("检测到 BepInEx 启动错误日志，可能与游戏内已有插件冲突。")
    if engine == "renpy" and (root / "game/zzz_llgt_local_translator.rpy").exists():
        status = "external"
        warnings.append("An existing Ren'Py translation script was found.")
    manifest = None
    try:
        manifest = read_manifest(root)
        if manifest is not None and manifest.install is not None:
            status = "installed"
            profile = manifest.install.profile_id
            warnings = [warning for warning in warnings if not warning.startswith("An existing Ren'Py")]
        elif manifest is not None:
            warnings.append("Restorable offline translations were found.")
    except (ManifestError, OSError, ValueError) as exc:
        status = "invalid"
        warnings.append(str(exc))
    loader_kind: UnityLoaderKind = "none"
    adapter_kind: Literal["bepinex", "reipatcher"] | None = None
    # Older manifests recorded the bootstrap but had no loader kind field.
    managed_bepinex = (
        engine == "unity" and manifest is not None and manifest.install is not None
        and manifest.install.unity_loader_kind in {None, "bepinex"}
        and any(name.casefold() == "winhttp.dll" for name in manifest.files)
    )
    if has_reipatcher:
        loader_kind = "both" if has_bepinex else "reipatcher"
        adapter_kind = "bepinex" if managed_bepinex else "reipatcher"
        if loader_kind == "both":
            config_path = BEPINEX_INI if adapter_kind == "bepinex" else REIPATCHER_INI
            warnings.append(f"检测到两种加载器，将配置 {config_path}。")
    elif has_bepinex or managed_bepinex:
        loader_kind = "bepinex"
        if has_bepinex_xunity or managed_bepinex:
            adapter_kind = "bepinex"
    return DetectedGame(
        root, executable, engine, engine_type, architecture, profile, status, warnings, data_dir,
        installed_files=sum(not entry.generated for entry in manifest.files.values()) if manifest and manifest.install else 0,
        can_rollback=manifest is not None,
        unity_loader_kind=loader_kind,
        unity_adapter_kind=adapter_kind,
        unity_bepinex_managed=managed_bepinex,
        unity_version=_unity_version(data_dir) if data_dir is not None else None,
    )
