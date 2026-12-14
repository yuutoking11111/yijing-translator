import hashlib
import json
import os
import re
from collections.abc import Iterator
from pathlib import Path

from ..config import AppConfig
from .detector import is_link

NOTO_FONT = re.compile(r"(Noto(?:Sans|Serif)(?:CJK)?(?:SC|TC))(?:[-_][a-z0-9_-]+)?\.(?:ttf|otf)", re.I)
NOTO_LICENSES = {"ofl.txt", "license"} | {
    f"{family}-ofl.txt"
    for family in ("notosanssc", "notosanstc", "notosanscjksc", "notosanscjktc", "notoserifsc", "notoseriftc")
}
TMP_FONT = re.compile(
    r"(noto(?:sans|serif)(?:sc|tc)|arialuni|sourcehansans[a-z0-9_-]*?)[-_]?sdf[a-z0-9_-]*"
    r"(?:\.(?:bundle|assetbundle))?", re.I,
)
TMP_ARCHIVE_URL = (
    "https://github.com/bbepis/XUnity.AutoTranslator/releases/download/v5.6.4/TMP_Font_AssetBundles_2026-12-01.7z"
)
TMP_PROVENANCE = "XUnity.AutoTranslator TMP font bundles\nSource: " + TMP_ARCHIVE_URL + "\n"


def managed_asset_root(data_dir: Path) -> Path:
    return (data_dir / "runtime_assets").resolve()


def asset_candidates(data_dir: Path) -> Iterator[Path]:
    yield managed_asset_root(data_dir)
    configured = os.environ.get("LLGT_UNITY_ASSET_DIR")
    if configured:
        yield Path(configured).expanduser()
    yield data_dir / "assets"
    yield Path(__file__).resolve().parents[3] / "assets"
    # Existing desktop installations may already have a local asset folder with this name.
    yield data_dir / "trans"


def resolve_asset_source(data_dir: Path, config: AppConfig, explicit: Path | None) -> Path | None:
    if explicit is not None:
        return explicit.expanduser().absolute()
    configured = config.unity_assets.unity_asset_source_dir
    if configured is not None and configured.expanduser().is_dir():
        return configured.expanduser().absolute()
    managed = data_dir / "runtime_assets"
    if managed.is_dir():
        return managed if is_link(managed) else managed_asset_root(data_dir)
    return None


def asset_files(root: Path) -> Iterator[Path]:
    """Enumerate regular files without descending into links or junctions."""
    if not root.is_dir() or is_link(root):
        return
    for directory, folders, files in root.walk():
        folders[:] = sorted(name for name in folders if not is_link(directory / name))
        for name in sorted(files):
            path = directory / name
            if not is_link(path) and path.is_file() and path.stat().st_nlink == 1:
                yield path


def asset_directory(path: Path, game_root: Path) -> Path:
    path = path.expanduser()
    if is_link(path):
        raise ValueError("Asset source directory is a link or reparse point")
    path = path.resolve(strict=True)
    if not path.is_dir():
        raise ValueError("Asset source must be a directory")
    if path == game_root or path in game_root.parents or game_root in path.parents:
        raise ValueError("The asset source and game directory must be separate")
    return path


def regular_file(path: Path) -> bool:
    return not is_link(path) and path.is_file() and path.stat().st_nlink == 1


def has_ofl(path: Path, *, require_noto: bool = False) -> bool:
    if not regular_file(path):
        return False
    with path.open("rb") as stream:
        text = stream.read(16384).lower()
    return b"sil open font license" in text and (not require_noto or b"noto" in text)


def ofl_license(path: Path, family: str, *, dedicated: bool = False) -> Path | None:
    specific = [f"{family}-OFL.txt"]
    if dedicated:
        specific.insert(0, f"{path.name}.OFL.txt")
        if family.casefold() == "notosanssc":
            specific.append("OFL.txt")
    else:
        specific.extend(("OFL.txt", "LICENSE"))
    files = {candidate.name.casefold(): candidate for candidate in path.parent.iterdir()}
    for name in specific:
        key = name.casefold()
        candidate = files.get(key)
        if candidate and has_ofl(candidate, require_noto=key in {"ofl.txt", "license"}):
            return candidate
    return None


def is_static_font(path: Path) -> bool:
    if regular_file(path):
        with path.open("rb") as stream:
            return stream.read(4) in {b"\0\1\0\0", b"OTTO"}
    return False


def font_license(path: Path) -> Path | None:
    match = NOTO_FONT.fullmatch(path.name)
    if not match or not is_static_font(path):
        return None
    family = match[1]
    return ofl_license(path, family) or (
        ofl_license(path, re.sub("cjk", "", family, flags=re.I)) if "cjk" in family.casefold() else None
    )


def find_renpy_font(asset_source: Path, *, target_lang: str = "zh-CN") -> tuple[Path, Path] | None:
    if not asset_source.is_dir() or is_link(asset_source):
        return None
    preference = ("sans-tc", "sans-sc", "serif-tc", "serif-sc") if target_lang.casefold() == "zh-tw" else (
        "sans-sc", "sans-tc", "serif-sc",
    )
    candidates = []
    for folder in (asset_source, asset_source / "fonts"):
        if not folder.is_dir() or is_link(folder):
            continue
        for path in folder.iterdir():
            match = NOTO_FONT.fullmatch(path.name)
            if match:
                name = match[1].casefold().replace("cjk", "")
                family = name[4:-2] + "-" + name[-2:]
                if family in preference:
                    regular = not re.search(r"(?:^|[-_])(?:regular|ui)$", path.stem, re.I)
                    candidates.append((preference.index(family), regular, path.name.casefold(), path))
    for _, _, _, path in sorted(candidates):
        if license_file := font_license(path):
            return path, license_file
    return None


def unity_bundle(path: Path) -> bool:
    if regular_file(path):
        with path.open("rb") as stream:
            return stream.read(8) == b"UnityFS\0"
    return False


def tmp_font_license(path: Path, customfont: Path) -> Path | None:
    match = TMP_FONT.fullmatch(path.name)
    if not match:
        return None
    license_file = ofl_license(path, match[1], dedicated=True)
    if license_file is not None:
        return license_file
    notice = customfont / "LICENSE.txt"
    if regular_file(notice):
        with notice.open("rb") as stream:
            title = stream.read(16384)
        if title.startswith(TMP_PROVENANCE.encode()) and b"sil open font license" in title.lower():
            return notice
        if match[1].casefold().startswith("noto") and has_ofl(notice, require_noto=True):
            return notice
    return None


def tmp_manifest_files(source: Path) -> dict[str, str]:
    manifest = source / "manifest.json"
    if not regular_file(manifest):
        return {}
    try:
        pack = json.loads(manifest.read_bytes())["packs"]["unity_tmp_fonts"]
        hashes = pack["file_sha256"]
        if TMP_ARCHIVE_URL in pack["urls"] and isinstance(hashes, dict):
            return hashes
    except (ValueError, KeyError, TypeError):
        pass
    return {}


def matches_tmp_provenance(path: Path, relative: str, hashes: dict[str, str]) -> bool:
    if digest := hashes.get(relative):
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest() == digest
    return False


def select_tmp_font(paths: list[str], unity_version: str | None) -> str | None:
    if not paths or unity_version is None:
        return min(paths, key=str.casefold, default=None)
    major = int(unity_version.split(".", 1)[0])

    def priority(path: str) -> tuple[int, int, str]:
        name = Path(path).name.casefold()
        years = {int(value) for value in re.findall(r"(?<!\d)(20[1-3]\d|60\d\d)(?!\d)", name)}
        compatible = max((year for year in years if year <= major), default=0)
        if major >= 2020 and name.startswith("notosanssc") and 2020 in years:
            return (0, 0, name)
        return (1 if compatible else 2 if not years else 3, -compatible, name)

    return min(paths, key=priority)
