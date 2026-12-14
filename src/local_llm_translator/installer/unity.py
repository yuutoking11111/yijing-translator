from __future__ import annotations

import ipaddress
import re
from codecs import BOM_UTF8, BOM_UTF16_BE, BOM_UTF16_LE
from collections.abc import Iterable
from dataclasses import dataclass
from importlib.resources import files as resource_files
from pathlib import Path
from typing import Literal

from .assets import (
    NOTO_FONT, NOTO_LICENSES, TMP_FONT, asset_directory, asset_files, font_license, matches_tmp_provenance,
    select_tmp_font, tmp_font_license, tmp_manifest_files, unity_bundle,
)
from .detector import (
    BEPINEX_INI, BEPINEX_PLUGIN, PROTECTED_BINARY, REIPATCHER_INI, XUNITY_CORE, DetectedGame, pe_architecture,
)
from .managed_metadata import managed_assembly
from .manifest import InstalledAdapter, ManifestError, ManifestSummary, checked_path, deploy, read_manifest

UnityMode = Literal["auto", "v2", "get"]
_PLUGIN = BEPINEX_PLUGIN
_REDIRECTOR = "BepInEx/plugins/XUnity.ResourceRedirector"
_CUSTOM_DLL = f"{_PLUGIN}/Translators/CustomTranslate.dll"
_REVEAL_COMPANION = "BepInEx/plugins/LLGT.UnityCompat/LLGT.UnityCompat.dll"
_FONT_SETTINGS = {"overridefont", "overridefontsize", "overridefonttextmeshpro", "fallbackfonttextmeshpro"}
_BOOTSTRAP = {"winhttp.dll", "doorstop_config.ini", ".doorstop_version", "license", "license.txt", "changelog.txt"}
_DOCUMENTS = {"license", "license.txt", "changelog.txt", "thirdpartynotices.txt"}
_CORE = frozenset("""
0harmony 0harmony20 asmresolver asmresolver.dotnet asmresolver.pe asmresolver.pe.file assetripper.cil
assetripper.primitives bepinex bepinex.core bepinex.harmony bepinex.preloader bepinex.preloader.core
bepinex.unity.common bepinex.unity.il2cpp bepinex.unity.mono cpp2il.core disarm dobby
gee.external.capstone harmonyxinterop iced il2cppinterop.common il2cppinterop.generator
il2cppinterop.harmonysupport il2cppinterop.runtime libcpp2il microsoft.extensions.logging.abstractions
mono.cecil mono.cecil.mdb mono.cecil.pdb mono.cecil.rocks monomod.backports monomod.ilhelpers
monomod.runtimedetour monomod.utils monomod.core monomod.iced monomod.runtimedetour.hookgen
semanticversioning stablenamedotnet system.buffers system.memory system.numerics.vectors
system.runtime.compilerservices.unsafe system.valuetuple terrafx.interop.windows wasmdisassembler
xunity.common
""".split())
_AUTO_TRANSLATOR = frozenset("""
exini xunity.common xunity.autotranslator.plugin.bepinex xunity.autotranslator.plugin.bepinex-il2cpp
xunity.autotranslator.plugin.core xunity.autotranslator.plugin.extprotocol
""".split())
_REDIRECTOR_ASSEMBLIES = frozenset("""
xunity.common xunity.resourceredirector xunity.resourceredirector.bepinex
xunity.resourceredirector.bepinex-il2cpp
""".split())
_ENDPOINTS = frozenset("""
baidutranslate bingtranslate bingtranslatelegitimate customtranslate deepltranslate eztransxp
googletranslate googletranslatecompat googletranslatelegitimate lecpowertranslator15 lectranslator15 lingocloudtranslate
papagotranslate watsontranslate yandextranslate
""".split())
_EXT_PROTOCOL = frozenset("""
common.extprotocol deepltranslate.extprotocol googletranslatecompat.extprotocol http.extprotocol
newtonsoft.json xunity.autotranslator.plugin.extprotocol
""".split())
# Assemblies from the bundled open-source .NET runtime, plus its standard host library.
_DOTNET = frozenset("""
clretwrc clrjit coreclr dbgshim hostfxr hostpolicy microsoft.bcl.asyncinterfaces microsoft.csharp
microsoft.diasymreader.native.amd64 microsoft.diasymreader.native.x86
microsoft.extensions.dependencyinjection microsoft.extensions.dependencyinjection.abstractions
microsoft.extensions.logging microsoft.extensions.logging.abstractions
microsoft.extensions.options microsoft.extensions.primitives microsoft.visualbasic
microsoft.visualbasic.core microsoft.win32.primitives microsoft.win32.registry mscordaccore
mscordbi mscorlib mscorrc msquic netstandard system system.appcontext system.buffers
system.collections system.collections.concurrent system.collections.immutable
system.collections.nongeneric system.collections.specialized system.componentmodel
system.componentmodel.annotations system.componentmodel.dataannotations
system.componentmodel.eventbasedasync system.componentmodel.primitives
system.componentmodel.typeconverter system.configuration system.console system.core system.data
system.data.common system.data.datasetextensions system.diagnostics.contracts
system.diagnostics.debug system.diagnostics.diagnosticsource system.diagnostics.fileversioninfo
system.diagnostics.process system.diagnostics.stacktrace
system.diagnostics.textwritertracelistener system.diagnostics.tools
system.diagnostics.tracesource system.diagnostics.tracing system.drawing
system.drawing.primitives system.dynamic.runtime system.formats.asn1 system.globalization
system.globalization.calendars system.globalization.extensions system.io system.io.compression
system.io.compression.brotli system.io.compression.filesystem system.io.compression.native
system.io.compression.zipfile system.io.filesystem system.io.filesystem.accesscontrol
system.io.filesystem.driveinfo system.io.filesystem.primitives system.io.filesystem.watcher
system.io.isolatedstorage system.io.memorymappedfiles system.io.pipes
system.io.pipes.accesscontrol system.io.unmanagedmemorystream system.linq
system.linq.expressions system.linq.parallel system.linq.queryable system.memory system.net
system.net.http system.net.http.json system.net.httplistener system.net.mail
system.net.nameresolution system.net.networkinformation system.net.ping system.net.primitives
system.net.quic system.net.requests system.net.security system.net.servicepoint
system.net.sockets system.net.webclient system.net.webheadercollection system.net.webproxy
system.net.websockets system.net.websockets.client system.numerics system.numerics.vectors
system.objectmodel system.private.corelib system.private.datacontractserialization
system.private.uri system.private.xml system.private.xml.linq system.reflection
system.reflection.dispatchproxy system.reflection.emit system.reflection.emit.ilgeneration
system.reflection.emit.lightweight system.reflection.extensions system.reflection.metadata
system.reflection.primitives system.reflection.typeextensions system.resources.reader
system.resources.resourcemanager system.resources.writer system.runtime
system.runtime.compilerservices.unsafe system.runtime.compilerservices.visualc
system.runtime.extensions system.runtime.handles system.runtime.interopservices
system.runtime.interopservices.runtimeinformation system.runtime.intrinsics
system.runtime.loader system.runtime.numerics system.runtime.serialization
system.runtime.serialization.formatters system.runtime.serialization.json
system.runtime.serialization.primitives system.runtime.serialization.xml system.security
system.security.accesscontrol system.security.claims system.security.cryptography.algorithms
system.security.cryptography.cng system.security.cryptography.csp
system.security.cryptography.encoding system.security.cryptography.openssl
system.security.cryptography.primitives system.security.cryptography.x509certificates
system.security.principal system.security.principal.windows system.security.securestring
system.servicemodel.web system.serviceprocess system.text.encoding
system.text.encoding.codepages system.text.encoding.extensions system.text.encodings.web
system.text.json system.text.regularexpressions system.threading system.threading.channels
system.threading.overlapped system.threading.tasks system.threading.tasks.dataflow
system.threading.tasks.extensions system.threading.tasks.parallel system.threading.thread
system.threading.threadpool system.threading.timer system.transactions
system.transactions.local system.valuetuple system.web system.web.httputility system.windows
system.xml system.xml.linq system.xml.readerwriter system.xml.serialization
system.xml.xdocument system.xml.xmldocument system.xml.xmlserializer system.xml.xpath
system.xml.xpath.xdocument windowsbase
""".split())
_ASSEMBLY_FILE = re.compile(r"(.+?)\.(?:dll(?:\.config)?|xml|pdb|deps\.json|runtimeconfig\.json)$")


def _font_path(parts: list[str]) -> bool:
    name = parts[-1]
    if len(parts) == 1:
        return bool(NOTO_FONT.fullmatch(name) or name in NOTO_LICENSES)
    return parts[0] == "customfont" and bool(
        NOTO_FONT.fullmatch(name) or TMP_FONT.fullmatch(name)
        or name in NOTO_LICENSES | {"license.txt"}
        or (name.endswith(".ofl.txt") and TMP_FONT.fullmatch(name[:-8]))
    )


def _is_package_file(relative: str, il2cpp: bool) -> bool:
    parts = relative.lower().split("/")
    name = parts[-1]
    if PROTECTED_BINARY.fullmatch(name):
        return False
    if len(parts) == 1:
        return name in _BOOTSTRAP
    if parts == ["bepinex", "plugins", "readme (autotranslator).md"]:
        return True
    assembly = _ASSEMBLY_FILE.fullmatch(name)
    stem = assembly[1] if assembly else ""
    folder = "/".join(parts[:-1])
    if parts[0] == "dotnet":
        return il2cpp and len(parts) == 2 and (
            stem in _DOTNET or name in _DOCUMENTS | {".version", "microsoft.netcore.app.deps.json",
                                                      "microsoft.netcore.app.runtimeconfig.json"}
            or re.fullmatch(r"mscordaccore_(?:amd64_amd64|x86_x86)_[0-9.]+\.dll", name) is not None
        )
    known = {
        "bepinex/core": _CORE,
        _PLUGIN.lower(): _AUTO_TRANSLATOR,
        f"{_PLUGIN.lower()}/translators": _ENDPOINTS,
        f"{_PLUGIN.lower()}/translators/fullnet": _EXT_PROTOCOL,
        _REDIRECTOR.lower(): _REDIRECTOR_ASSEMBLIES,
    }.get(folder)
    return known is not None and (stem in known or name in _DOCUMENTS)


def is_unity_managed_file(relative: str) -> bool:
    lower = relative.lower()
    return (
        _is_package_file(relative, True) or _font_path(lower.split("/"))
        or lower in {BEPINEX_INI.lower(), REIPATCHER_INI.lower(), _REVEAL_COMPANION.lower()}
        or re.fullmatch(r"bepinex/translation/[a-z0-9_-]+/text/_llgt_[a-z0-9_.-]+\.txt", lower) is not None
    )


def unity_asset_plan(
    source: Path, game: DetectedGame, *, include_fonts: bool = True,
) -> tuple[dict[str, Path], str | None]:
    """Select approved files only. Source files are opened solely for read and validation."""
    il2cpp = game.engine_type.startswith("unity_il2cpp_")
    variant = ("" if il2cpp else "mono_") + str(game.architecture)
    if (source / variant).exists():
        package = checked_path(source, variant)
    else:
        package = source
    files = {}
    for path in package.iterdir():
        if path.name.lower() in _BOOTSTRAP and path.is_file() and path.stat().st_nlink == 1:
            checked_path(package, path.name)
            files[path.name] = path
    trees = ("BepInEx/core", _PLUGIN, _REDIRECTOR) + (("dotnet",) if il2cpp else ())
    for tree in trees:
        for path in asset_files(checked_path(package, tree)):
            relative = path.relative_to(package).as_posix()
            if _is_package_file(relative, il2cpp):
                files[relative] = path
    upstream_readme = checked_path(package, "BepInEx/plugins/README (AutoTranslator).md")
    if upstream_readme.is_file() and upstream_readme.stat().st_nlink == 1:
        files[upstream_readme.relative_to(package).as_posix()] = upstream_readme
    if not include_fonts:
        return files, None

    tmp_fonts = []
    customfont = checked_path(source, "customfont")
    provenance = None
    for path in (*source.iterdir(), *asset_files(customfont)):
        relative = path.relative_to(source).as_posix()
        if not _font_path(relative.lower().split("/")):
            continue
        license_file = font_license(path)
        if license_file:
            files[relative] = path
            files[license_file.relative_to(source).as_posix()] = license_file
        elif path.is_relative_to(customfont) and TMP_FONT.fullmatch(path.name) and unity_bundle(path):
            license_file = tmp_font_license(path, customfont)
            if license_file:
                files[license_file.relative_to(source).as_posix()] = license_file
            else:
                if provenance is None:
                    provenance = tmp_manifest_files(source)
                if not matches_tmp_provenance(path, relative, provenance):
                    continue
            files[relative] = path
            tmp_fonts.append(relative)
    return files, select_tmp_font(tmp_fonts, game.unity_version)


def gateway_url(host: str, port: int) -> str:
    if host in {"0.0.0.0", "::", "[::]"}:
        host = "127.0.0.1"
    if ":" in host:
        host = f"[{ipaddress.IPv6Address(host.strip('[]'))}]"
    elif not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*", host):
        raise ValueError("Invalid gateway host")
    if not 1 <= port <= 65535:
        raise ValueError("Invalid gateway port")
    return f"http://{host}:{port}"


_SECTION = re.compile(r"\s*\[([^\]]+)\]\s*(?:[;#].*)?$")
_KEY = re.compile(r"(\s*)([^#;=]+?)(\s*=\s*).*")


def _decode_ini(existing: bytes) -> tuple[bytes, str, str]:
    bom, encoding = next(
        ((marker, name) for marker, name in (
            (BOM_UTF8, "utf-8"), (BOM_UTF16_LE, "utf-16-le"), (BOM_UTF16_BE, "utf-16-be")
        ) if existing.startswith(marker)),
        (b"", "utf-8"),
    )
    return bom, encoding, existing[len(bom):].decode(encoding, errors="surrogateescape")


def _font_settings(existing: bytes) -> dict[str, str]:
    settings = {}
    behaviour = False
    for line in _decode_ini(existing)[2].splitlines():
        if header := _SECTION.fullmatch(line):
            behaviour = header[1].strip().casefold() == "behaviour"
        elif behaviour and (match := _KEY.fullmatch(line)):
            key = match[2].casefold()
            if key in _FONT_SETTINGS and (value := line[match.end(3):].strip()):
                settings[key] = value
    return settings


def _clear_bundle_override_font(root: Path, existing: bytes) -> bytes:
    bom, encoding, raw = _decode_ini(existing)
    lines = raw.splitlines(keepends=True)
    behaviour = False
    changed = False
    for index, line in enumerate(lines):
        body = line.rstrip("\r\n")
        if header := _SECTION.fullmatch(body):
            behaviour = header[1].strip().casefold() == "behaviour"
        elif behaviour and (match := _KEY.fullmatch(body)) and match[2].casefold() == "overridefont":
            value = body[match.end(3):].strip()
            if not value:
                continue
            path = Path(value.replace("\\", "/"))
            try:
                relative = path.relative_to(root) if path.is_absolute() else path
                candidate = checked_path(root, relative.as_posix())
                if candidate.is_file() and unity_bundle(candidate):
                    lines[index] = body[:match.end(3)] + line[len(body):]
                    changed = True
            except (OSError, ValueError, ManifestError):
                continue
    if not changed:
        return existing
    return bom + "".join(lines).encode(encoding, errors="surrogateescape")


def _supports_reveal_companion(game: DetectedGame, package: dict[str, Path]) -> bool:
    if not game.engine_type.startswith("unity_mono_") or game.unity_adapter_kind not in {None, "bepinex"}:
        return False
    available = {name.casefold(): path for name, path in package.items()}

    def core(name: str) -> Path:
        relative = f"BepInEx/core/{name}.dll"
        return available.get(relative.casefold()) or checked_path(game.game_root, relative)

    try:
        bepinex = managed_assembly(core("BepInEx"))
        harmony = managed_assembly(core("0Harmony"))
    except ManifestError:
        return False
    return bool(
        bepinex and bepinex.name == "BepInEx" and (5, 4, 0, 0) <= bepinex.version < (6, 0, 0, 0)
        and {"BepInEx.BaseUnityPlugin", "BepInEx.BepInPlugin"} <= bepinex.types
        and harmony and harmony.name == "0Harmony" and harmony.version[0] == 2
        and {"HarmonyLib.Harmony", "HarmonyLib.HarmonyMethod"} <= harmony.types
    )


def merge_ini(existing: bytes, updates: dict[str, dict[str, str]]) -> bytes:
    bom, encoding, raw = _decode_ini(existing)
    newline = "\r\n" if "\r\n" in raw else "\n"
    lines = raw.splitlines(keepends=True)
    result = []
    sections = {name.casefold(): name for name in updates}
    section = None
    encountered: dict[str, set[str]] = {}

    def append(line: str) -> None:
        if result and not result[-1].endswith(("\n", "\r")):
            result[-1] += newline
        result.append(line + newline)

    def add_missing() -> None:
        if section is not None:
            for key, value in updates[section].items():
                if key not in encountered[section]:
                    append(f"{key}={value}")
                    encountered[section].add(key)

    for line in lines:
        body = line.rstrip("\r\n")
        if header := _SECTION.fullmatch(body):
            add_missing()
            section = sections.get(header[1].strip().casefold())
            if section is not None:
                encountered.setdefault(section, set())
        elif section is not None and (match := _KEY.fullmatch(body)):
            for key, value in updates[section].items():
                if match[2].casefold() == key.casefold():
                    line = f"{match[1]}{key}{match[3]}{value}" + line[len(body):]
                    encountered[section].add(key)
                    break
        result.append(line)
    add_missing()
    for name, values in updates.items():
        if name not in encountered:
            if result:
                append("")
            append(f"[{name}]")
            for key, value in values.items():
                append(f"{key}={value}")
    return bom + "".join(result).encode(encoding, errors="surrogateescape")


def unity_package_requirements(il2cpp: bool) -> tuple[tuple[str, ...], tuple[str, ...]]:
    plugin = "BepInEx-IL2CPP" if il2cpp else "BepInEx"
    entry = "BepInEx.Unity.IL2CPP" if il2cpp else "BepInEx.Preloader"
    return (
        ("winhttp.dll", "doorstop_config.ini", f"BepInEx/core/{entry}.dll",
         *(("dotnet/coreclr.dll",) if il2cpp else ())),
        (_CUSTOM_DLL, f"{_PLUGIN}/XUnity.AutoTranslator.Plugin.{plugin}.dll", f"{_PLUGIN}/{XUNITY_CORE}",
         f"{_REDIRECTOR}/XUnity.ResourceRedirector.{plugin}.dll", f"{_REDIRECTOR}/XUnity.ResourceRedirector.dll"),
    )


def is_translator_file(relative: str) -> bool:
    relative = relative.casefold()
    return relative.startswith("bepinex/plugins/") or relative == "bepinex/core/xunity.common.dll"


def managed_runtime_gaps(game: DetectedGame) -> tuple[tuple[str, ...], tuple[str, ...]]:
    if not game.unity_bepinex_managed:
        return (), ()
    il2cpp = game.engine_type.startswith("unity_il2cpp_")
    loader, translator = unity_package_requirements(il2cpp)
    files = {name.casefold(): name for name in (*loader, *translator)}
    manifest = read_manifest(game.game_root)
    if manifest:
        files.update((name.casefold(), name) for name in manifest.files
                     if name.casefold().endswith(".dll") and _is_package_file(name, il2cpp))
    missing = []
    for name in files.values():
        path = checked_path(game.game_root, name)
        if not path.is_file() or (name.casefold() == "winhttp.dll" and pe_architecture(path) != game.architecture):
            missing.append(name)
    return (tuple(name for name in missing if not is_translator_file(name)),
            tuple(name for name in missing if is_translator_file(name)))


def _check_bepinex_package(game: DetectedGame, files: dict[str, Path]) -> Path:
    if game.architecture is None:
        raise ValueError("Unity requires a known executable architecture")
    available = {name.casefold(): path for name, path in files.items()}

    def package_file(name: str) -> Path:
        return available.get(name.casefold()) or checked_path(game.game_root, name)

    loader, translator = unity_package_requirements(game.engine_type.startswith("unity_il2cpp_"))
    missing = [name for name in (*loader, *translator) if not package_file(name).is_file()]
    if missing:
        raise ValueError("Missing compatible Unity assets: " + ", ".join(missing))
    if pe_architecture(package_file("winhttp.dll")) != game.architecture:
        raise ValueError("winhttp.dll does not match the game's executable architecture")
    return package_file(_CUSTOM_DLL)


def recommend_unity_assets(game: DetectedGame, candidates: Iterable[Path]) -> Path | None:
    if game.engine == "unity" and game.architecture and game.unity_adapter_kind is None:
        for candidate in candidates:
            try:
                source = asset_directory(candidate, game.game_root)
                package, _ = unity_asset_plan(source, game, include_fonts=False)
                _check_bepinex_package(game, package)
            except (OSError, ValueError):
                continue
            return source
    return None


@dataclass(frozen=True, slots=True)
class UnityInstallPlan:
    files: dict[str, Path | bytes]
    install: InstalledAdapter
    generated: tuple[str, ...]
    ini: str
    original: bytes


def plan_unity(
    game: DetectedGame, *, profile: str, source_lang: str, target_lang: str, base_url: str,
    asset_source: Path | None = None, fallback_asset_source: Path | None = None,
    mode: UnityMode = "auto", override_font: bool = True,
) -> UnityInstallPlan:
    root = game.game_root
    existing = game.unity_adapter_kind is not None
    reipatcher = game.unity_adapter_kind == "reipatcher"
    ini = REIPATCHER_INI if reipatcher else BEPINEX_INI
    config = checked_path(root, ini)
    original = config.read_bytes() if config.exists() else b""
    repaired = _clear_bundle_override_font(root, original)
    font_settings = _font_settings(repaired)
    current_fallback = font_settings.get("fallbackfonttextmeshpro", "").replace("\\", "/")
    managed_font = (
        game.unity_bepinex_managed
        and font_settings.keys() <= {"overridefont", "fallbackfonttextmeshpro"}
        and font_settings.get("overridefont", "") in {"", "Microsoft YaHei"}
        and (not current_fallback or (
            current_fallback.casefold().startswith("customfont/")
            and TMP_FONT.fullmatch(Path(current_fallback).name)
        ))
    )
    set_font = override_font and (managed_font or not font_settings) and repaired == original
    package: dict[str, Path] = {}
    fallback = None
    if not existing and game.architecture is None:
        raise ValueError("Unity requires a known executable architecture")
    if not reipatcher and game.architecture:
        loader_gaps, translator_gaps = managed_runtime_gaps(game)
        gaps = {name.casefold(): name for name in (*loader_gaps, *translator_gaps)}
        selections: dict[str, tuple[str, Path]] = {}
        for asset_dir in (fallback_asset_source, asset_source):
            if asset_dir is None:
                continue
            try:
                source = asset_directory(asset_dir, root)
            except FileNotFoundError:
                if not existing and fallback_asset_source is None:
                    raise
                continue
            selected, selected_font = unity_asset_plan(source, game, include_fonts=set_font)
            bootstrap = next((path for name, path in selected.items() if name.casefold() == "winhttp.dll"), None)
            compatible = (fallback_asset_source is None or bootstrap is None
                          or pe_architecture(bootstrap) == game.architecture)
            for relative, path in selected.items():
                if TMP_FONT.fullmatch(path.name) and relative != selected_font:
                    continue
                if not compatible and _is_package_file(relative, True) and not is_translator_file(relative):
                    continue
                key = relative.casefold()
                selections[key] = (gaps.get(key, relative), path)
            fallback = selected_font or fallback
        package = dict(selections.values())
        if existing:
            package = {
                name: path for name, path in package.items()
                if name.casefold() in gaps or (
                    (is_translator_file(name) or _font_path(name.lower().split("/")))
                    and not checked_path(root, name).exists()
                )
            }
        if managed_font and current_fallback and unity_bundle(checked_path(root, current_fallback)):
            fallback = fallback or current_fallback
    if existing and not managed_font and game.installation_status == "installed" and not fallback:
        set_font = False
    if reipatcher:
        assert game.unity_data_dir is not None
        managed = game.unity_data_dir.relative_to(root).as_posix()
        custom = checked_path(root, f"{managed}/Managed/Translators/CustomTranslate.dll")
    elif existing:
        custom = next((path for name, path in package.items() if name.casefold() == _CUSTOM_DLL.lower()),
                      checked_path(root, _CUSTOM_DLL))
    else:
        custom = _check_bepinex_package(game, package)
    if not custom.is_file():
        raise ValueError("检测到已有 XUnity，但缺少 Translators/CustomTranslate.dll，无法接入本地网关。")
    endpoint = custom.read_bytes() if mode == "auto" else b""
    marker = "CustomTranslateV2"
    v2 = mode == "v2" or (mode == "auto" and any(
        marker.encode(encoding) in endpoint for encoding in ("ascii", "utf-16-le", "utf-16-be")
    ))
    route = f"{base_url}/xunity/{profile}"
    updates = {
        "Service": {"Endpoint": marker if v2 else "CustomTranslate", "FallbackEndpoint": ""},
        "General": {"Language": target_lang, "FromLanguage": source_lang},
    }
    if v2:
        updates["CustomV2"] = {
            "Url": route + "/v2", "ContentType": "application/json; charset=utf-8",
            "Accept": "application/json", "FromField": "from", "ToField": "to", "TextsField": "texts",
            "MaxBatchSize": "8", "EnableShortDelay": "True", "DisableSpamChecks": "True",
            "ResponsePath": "translations", "StaticFields": "", "Headers": "",
        }
    else:
        updates["Custom"] = {"Url": route + "/get"}
    generated = ()
    if not existing or game.unity_bepinex_managed:
        updates["Behaviour"] = {"EnableBatching": "True"}
        if not override_font and (managed_font or not font_settings) and repaired == original:
            updates["Behaviour"].update(OverrideFont="", FallbackFontTextMeshPro="")
        updates["Files"] = {"OutputFile": rf"Translation\{{Lang}}\Text\_LLGT_{profile}.txt"}
        generated = (f"BepInEx/Translation/{target_lang}/Text/_LLGT_{profile}.txt",)
    if set_font:
        behaviour = updates.setdefault("Behaviour", {})
        behaviour["OverrideFont"] = "Microsoft YaHei"
        if fallback:
            behaviour["FallbackFontTextMeshPro"] = fallback.replace("/", "\\")
            if not existing or managed_font:
                updates["TextFrameworks"] = {"EnableTextMeshPro": "True"}
        elif current_fallback and managed_font:
            behaviour["FallbackFontTextMeshPro"] = ""
    files: dict[str, Path | bytes] = {**package, ini: merge_ini(repaired, updates)}
    if _supports_reveal_companion(game, package):
        files[_REVEAL_COMPANION] = resource_files("local_llm_translator.adapters").joinpath(
            "unity_compat", "LLGT.UnityCompat.dll"
        ).read_bytes()
    install = InstalledAdapter(
        engine_type=game.engine_type, profile_id=profile, unity_mode="v2" if v2 else "get",
        unity_loader_kind="reipatcher" if reipatcher else "bepinex",
    )
    return UnityInstallPlan(files, install, generated, ini, original)


def install_unity(
    game: DetectedGame, *, profile: str, source_lang: str, target_lang: str, base_url: str,
    asset_source: Path | None = None, fallback_asset_source: Path | None = None,
    mode: UnityMode = "auto", override_font: bool = True,
) -> ManifestSummary:
    plan = plan_unity(
        game, profile=profile, source_lang=source_lang, target_lang=target_lang, base_url=base_url,
        asset_source=asset_source, fallback_asset_source=fallback_asset_source, mode=mode, override_font=override_font,
    )
    gaps = managed_runtime_gaps(game)
    provided = {name.casefold() for name in plan.files}
    unrepaired = [name for group in gaps for name in group if name.casefold() not in provided]
    if unrepaired:
        raise ValueError("Missing compatible Unity assets: " + ", ".join(unrepaired))
    return deploy(game.game_root, plan.files, install=plan.install, generated=plan.generated)
