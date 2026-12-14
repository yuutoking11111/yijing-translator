from __future__ import annotations

import json
import os
import re
import shutil
import socket
import struct
import subprocess
import zlib
from collections.abc import Callable
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace

import httpx
import pytest
from PySide6.QtCore import QEvent, QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QDragEnterEvent, QDropEvent, QIcon, QImage
from PySide6.QtTest import QTest
from PySide6.QtWebEngineCore import QWebEnginePage
from PySide6.QtWidgets import QApplication, QFileDialog

from local_llm_translator import cli
from local_llm_translator.api.app import create_app
from local_llm_translator.desktop import app as desktop_app
from local_llm_translator.desktop import web_window
from local_llm_translator.desktop.server_runner import ServerRunner
from local_llm_translator.desktop.web_window import DesktopBridge, WebMainWindow, _LocalPage
from local_llm_translator.installer.icons import _PEResources

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src/local_llm_translator"


@pytest.fixture(scope="module")
def qt_app():
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("QT_QPA_PLATFORM", "offscreen")
        if not web_window.os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS"):
            patch.setenv("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu")
        app = QApplication.instance() or desktop_app.create_application()
        yield app


def wait_for(condition: Callable[[], bool], timeout: float = 10) -> None:
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        QApplication.processEvents()
        if condition():
            return
        sleep(0.01)
    assert condition(), "桌面工作台未在预期时间内更新"


def run_js(window: WebMainWindow, source: str):
    results = []
    window.page.runJavaScript(source, results.append)
    wait_for(lambda: bool(results))
    return results[0]


def close_window(window: WebMainWindow, data_dir: Path) -> None:
    profile = Path(window.profile.persistentStoragePath()) if not window.profile.isOffTheRecord() else None
    window.close()
    wait_for(lambda: not window.isVisible())
    window.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    if profile is None or os.name != "nt":
        return
    profile = profile.resolve()
    assert profile.is_relative_to(data_dir.resolve()) and profile.name == "web_profile"

    def remove_profile() -> bool:
        try:
            shutil.rmtree(profile)
        except FileNotFoundError:
            pass
        except OSError as exc:
            if exc.winerror not in {32, 145}:
                raise
            return False
        return True

    # The Windows Chromium network service can finish writing after the profile is destroyed.
    QTest.qWait(750)
    wait_for(remove_profile)


@pytest.mark.asyncio
async def test_web_assets(data_dir: Path) -> None:
    transport = httpx.ASGITransport(app=create_app(data_dir))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        index = await client.get("/")
        assert index.status_code == 200
        assert index.headers["content-type"] == "text/html; charset=utf-8"
        assert index.headers["cache-control"] == "no-store"
        assert all(value in index.text for value in ('id="workbench"', 'id="navigation"', 'id="view"', "译境", "<h1>游戏</h1>"))
        assert "<title>译境</title>" in index.text
        assert '<link rel="icon" type="image/png" href="/ui/logo.png">' in index.text
        assert set(index.headers["content-security-policy"].split("; ")) == {
            "default-src 'self'", "img-src 'self' data: blob:", "object-src 'none'", "base-uri 'none'", "frame-ancestors 'none'",
        }
        scripts = ["app.js", "api.js", "icons.js", "ui.js", "motion.js", "theme.js", "components/drawer.js", *(
            f"views/{view}.js" for view in ("games", "models", "assets", "library", "logs")
        )]
        for asset in ["styles.css", *scripts]:
            response = await client.get(f"/ui/{asset}")
            assert response.status_code == 200, asset
            content_type = "text/css" if asset.endswith(".css") else "text/javascript"
            assert response.headers["content-type"] == f"{content_type}; charset=utf-8"
            assert response.headers["cache-control"] == "no-store"
        chevron = await client.get("/ui/chevron.svg")
        assert chevron.status_code == 200
        assert chevron.headers["content-type"] == "image/svg+xml"
        logo = await client.get("/ui/logo.png")
        assert logo.status_code == 200
        assert logo.headers["content-type"] == "image/png"
        assert logo.content.startswith(b"\x89PNG\r\n\x1a\n")
        assert struct.unpack_from(">IIBB", logo.content, 16) == (256, 256, 8, 6)
        image = QImage.fromData(logo.content)
        assert (image.width(), image.height()) == (256, 256)
        assert all(image.pixelColor(x, y).alpha() == 0 for x in (0, 255) for y in (0, 255))
        assert image.pixelColor(128, 128).alpha() == 255
        assert any(0 < image.pixelColor(x, 16).alpha() < 255 for x in range(64))
        for path in ("/ui/../config.py", "/ui/%2e%2e/config.py", "/ui/%2e%2e/web/app.js", "/ui/%5capp.js",
                     "/ui/config.py", "/ui/__init__.py", "/ui/missing.js", "/ui/%00.js"):
            assert (await client.get(path)).status_code == 404, path


def test_app_icon_and_windows_launcher(qt_app, tmp_path: Path) -> None:
    icon_path = PACKAGE / "desktop/app_icon.ico"
    ico = icon_path.read_bytes()
    assert struct.unpack_from("<HHH", ico) == (0, 1, 7)
    expected_sizes = (16, 24, 32, 48, 64, 128, 256)
    frames = []
    for index, size in enumerate(expected_sizes):
        width, height, colors, reserved, planes, depth, length, offset = struct.unpack_from(
            "<BBBBHHII", ico, 6 + 16 * index,
        )
        assert (width or 256, height or 256, colors, reserved, planes, depth) == (size, size, 0, 0, 1, 32)
        assert length > 0 and 6 + 16 * len(expected_sizes) <= offset < offset + length <= len(ico)
        frames.append(ico[offset:offset + length])

    icon = QIcon(str(icon_path))
    assert not icon.isNull()
    assert sorted((size.width(), size.height()) for size in icon.availableSizes()) == [
        (size, size) for size in expected_sizes
    ]
    for size in expected_sizes:
        image = icon.pixmap(size, size).toImage()
        assert (image.width(), image.height()) == (size, size)
        assert image.pixelColor(0, 0).alpha() == 0
        assert image.pixelColor(size // 2, size // 2).alpha() == 255

    executable = ROOT / "译境.exe"
    if not executable.is_file():
        compiler = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")
        if os.name != "nt" or not compiler.is_file():
            return
        executable = tmp_path / "译境.exe"
        subprocess.run(
            [
                str(compiler), "/nologo", "/langversion:5", "/codepage:65001",
                "/target:winexe", "/platform:anycpu", "/optimize+", "/warnaserror+",
                "/reference:System.Windows.Forms.dll", f"/win32icon:{icon_path}",
                f"/out:{executable}", str(ROOT / "launcher/YijingLauncher.cs"),
            ],
            check=True,
        )
    with executable.open("rb") as stream:
        resources = _PEResources(stream, executable.stat().st_size)
        pe_offset, = struct.unpack("<I", resources.read(60, 4))
        assert struct.unpack("<H", resources.read(pe_offset + 24 + 68, 2)) == (2,)
        assert resources.icon() == ((PACKAGE / "web/logo.png").read_bytes(), "image/png")
        icon_directory = dict(resources.entries(0))[3] & 0x7fffffff
        embedded = []
        for _, entry in resources.entries(icon_directory):
            offset, length = resources.payload(entry)
            embedded.append(resources.resource(offset, length))
        assert sorted(embedded) == sorted(frames)


def test_module_imports_and_syntax() -> None:
    web = Path(__file__).resolve().parents[1] / "src/local_llm_translator/web"
    node = shutil.which("node")
    graph = {}
    for script in web.rglob("*.js"):
        source = script.read_text(encoding="utf-8")
        imports = re.findall(r'^import\s+.+?\s+from\s+"([^"]+)";', source, flags=re.MULTILINE)
        graph[script] = []
        for name in imports:
            target = (script.parent / name).resolve()
            assert target.is_relative_to(web) and target.is_file(), (script, name)
            graph[script].append(target)
        if node:
            subprocess.run([node, "--input-type=module", "--check"], input=source.encode("utf-8"), check=True)
    entry_points = re.findall(r'<script[^>]+src="/ui/([^"]+)"', (web / "index.html").read_text(encoding="utf-8"))
    pending = [web / script for script in entry_points]
    reached = set()
    while pending:
        script = pending.pop()
        if script not in reached:
            reached.add(script)
            pending.extend(graph[script])
    assert reached == set(graph)


def icon_png(size: int, pixel: bytes = b"\x23\x69\x84\xff") -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress((b"\0" + pixel * size) * size)) + chunk(b"IEND", b""))


def icon_dib(size: int) -> bytes:
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    return header + b"\x84\x69\x23\xff" * (size * size) + bytes((size + 31) // 32 * 4 * size)


def write_icon_pe(path: Path, *, pe_plus: bool, icons: list[tuple[int, int, bytes]]) -> None:
    resources = bytearray()

    def alloc(length: int) -> int:
        offset = len(resources)
        resources.extend(bytes(length))
        return offset

    def directory(entries: list[tuple[int, int]], offset: int | None = None) -> int:
        if offset is None:
            offset = alloc(16 + len(entries) * 8)
        struct.pack_into("<H", resources, offset + 14, len(entries))
        for index, (identifier, branch) in enumerate(entries):
            struct.pack_into("<II", resources, offset + 16 + index * 8, identifier, branch)
        return offset | 0x80000000

    def language(payload: bytes) -> int:
        entry = alloc(16)
        offset = alloc(len(payload))
        resources[offset:offset + len(payload)] = payload
        struct.pack_into("<II", resources, entry, 0x1000 + offset, len(payload))
        return directory([(1033, entry)])

    root = alloc(32)
    group = struct.pack("<HHH", 0, 1, len(icons))
    entries = []
    for identifier, (size, depth, payload) in enumerate(icons, 1):
        group += struct.pack("<BBBBHHIH", size % 256, size % 256, 0, 0, 1, depth, len(payload), identifier)
        entries.append((identifier, language(payload)))
    group_dir = directory([(1, language(group))])
    directory([(3, directory(entries)), (14, group_dir)], root)

    header = bytearray(512)
    header[:2] = b"MZ"
    struct.pack_into("<I", header, 60, 128)
    header[128:132] = b"PE\0\0"
    optional_size = 240 if pe_plus else 224
    struct.pack_into("<HHIIIHH", header, 132, 0x8664 if pe_plus else 0x014C, 1, 0, 0, 0, optional_size, 0)
    start = 152
    struct.pack_into("<H", header, start, 0x20B if pe_plus else 0x10B)
    directories = start + (112 if pe_plus else 96)
    struct.pack_into("<I", header, directories - 4, 16)
    struct.pack_into("<II", header, directories + 16, 0x1000, len(resources))
    struct.pack_into("<8sIIII", header, start + optional_size, b".rsrc", len(resources), 0x1000, len(resources), 512)
    path.write_bytes(header + resources)


@pytest.mark.asyncio
async def test_renpy_icon_priority_revision_and_missing(data_dir: Path, renpy_game: Path) -> None:
    transport = httpx.ASGITransport(app=create_app(data_dir))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        params = {"path": str(renpy_game)}
        assert (await client.get("/admin/games/icon", params=params)).status_code == 404
        icon_file = renpy_game / "icon.png"
        icon_file.write_bytes(png := icon_png(32))
        for _ in range(2):
            response = await client.get("/admin/games/icon", params=params)
            assert response.status_code == 200 and response.content == png
            assert response.headers["content-type"] == "image/png"
            assert response.headers["cache-control"] == "private, max-age=300"
            assert response.headers["x-content-type-options"] == "nosniff"
        icon_file.write_bytes(replacement := icon_png(64))
        assert (await client.get("/admin/games/icon", params=params)).content == replacement
        preferred = renpy_game / "game/gui/window_icon.png"
        preferred.parent.mkdir()
        preferred.write_bytes(b"unrecognized")
        assert (await client.get("/admin/games/icon", params=params)).content == replacement
        preferred.write_bytes(png)
        assert (await client.get("/admin/games/icon", params=params)).content == png
        preferred.write_bytes(png + bytes(4 * 1024 * 1024))
        assert (await client.get("/admin/games/icon", params=params)).content == replacement
        protected = renpy_game / "RenPyThiefLauncher.exe"
        protected.write_bytes(b"")
        for path in (str(protected), str(renpy_game / "game/.."), "../icon.png", str(renpy_game) + "\0"):
            assert (await client.get("/admin/games/icon", params={"path": path})).status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("pe_plus", [False, True], ids=["PE32", "PE32+"])
async def test_pe_icon_selection_and_ico(data_dir: Path, renpy_game: Path, pe_plus: bool) -> None:
    exe = renpy_game / "Story.exe"
    large = icon_png(256)
    small_dib = icon_dib(32)
    write_icon_pe(exe, pe_plus=pe_plus, icons=[(64, 32, icon_png(64)), (256, 32, icon_dib(256)), (256, 32, large)])
    transport = httpx.ASGITransport(app=create_app(data_dir))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        params = {"path": str(exe)}
        response = await client.get("/admin/games/icon", params=params)
        assert response.status_code == 200 and response.content == large
        assert response.headers["content-type"] == "image/png"
        write_icon_pe(exe, pe_plus=pe_plus, icons=[(32, 24, icon_png(32)), (32, 32, small_dib)])
        response = await client.get("/admin/games/icon", params={"path": str(renpy_game)})
        assert response.status_code == 200 and response.headers["content-type"] == "image/x-icon"
        assert struct.unpack("<HHHBBBBHHII", response.content[:22]) == (0, 1, 1, 32, 32, 0, 0, 1, 32, len(small_dib), 22)
        assert response.content[22:] == small_dib
        exe.write_bytes(exe.read_bytes()[:-12])
        assert (await client.get("/admin/games/icon", params=params)).status_code == 404


@pytest.mark.asyncio
async def test_icon_rejects_links(data_dir: Path, renpy_game: Path) -> None:
    outside = data_dir / "outside"
    outside.mkdir()
    (outside / "icon.png").write_bytes(icon_png(32))
    target = renpy_game / "icon.png"
    target.write_bytes(icon_png(32))
    parent_link = data_dir / "linked-parent"
    exe_link = renpy_game / "linked.exe"
    link_available = True

    def directory_link(link: Path, pointed_to: Path) -> None:
        if link_available:
            link.symlink_to(pointed_to, target_is_directory=True)
        else:
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(pointed_to)], check=True, capture_output=True)

    try:
        directory_link(parent_link, data_dir)
    except OSError:
        if os.name != "nt":
            raise
        link_available = False
        directory_link(parent_link, data_dir)
    if link_available:
        (outside / "Story.exe").write_bytes(b"")
        exe_link.symlink_to(outside / "Story.exe")
    transport = httpx.ASGITransport(app=create_app(data_dir))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/admin/games/icon", params={"path": str(renpy_game)})).status_code == 200
        for path in (parent_link / renpy_game.name, parent_link / renpy_game.name / "Story.exe"):
            assert (await client.get("/admin/games/icon", params={"path": str(path)})).status_code == 404
        target.unlink()
        if link_available:
            assert (await client.get("/admin/games/icon", params={"path": str(exe_link)})).status_code == 404
            target.symlink_to(outside / "icon.png")
        (outside / "window_icon.png").write_bytes(icon_png(32))
        directory_link(renpy_game / "game/gui", outside)
        assert (await client.get("/admin/games/icon", params={"path": str(renpy_game)})).status_code == 404


def test_native_launch_and_open(qt_app, renpy_game: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge = DesktopBridge()
    exe = renpy_game / "Story.exe"
    protected = renpy_game / "RenPyThiefLauncher.exe"
    protected.touch()
    launched = []
    opened = []

    def popen(argv, *, cwd, **options):
        launched.append((argv, cwd, options))
        return SimpleNamespace(wait=lambda: 0)

    monkeypatch.setattr(web_window.subprocess, "Popen", popen)
    if web_window.os.name == "nt":
        monkeypatch.setattr(web_window.os, "startfile", opened.append)
    else:
        monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile()) or True)
    for path in ("", str(protected), str(renpy_game / "missing.exe")):
        assert not json.loads(bridge.launchGame(path))["ok"]
    assert not launched
    assert json.loads(bridge.launchGame(str(renpy_game)))["ok"]
    assert launched[0][:2] == ([str(exe)], str(renpy_game))
    assert json.loads(bridge.launchGame(str(exe)))["ok"]
    for path in ("", str(exe), str(renpy_game / "missing")):
        assert not json.loads(bridge.openFolder(path))["ok"]
    assert json.loads(bridge.openFolder(str(renpy_game)))["ok"]
    assert opened == [str(renpy_game)]


def test_native_save_atomic_and_drop_signal(qt_app, data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge = DesktopBridge()
    target = data_dir / "导出.jsonl"
    target.write_bytes(b"old")
    content = '{"translated_text":"汉化"}\n'
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(target), ""))
    assert json.loads(bridge.saveExportFile("translations.jsonl", content))["ok"]
    assert target.read_bytes() == content.encode("utf-8")
    assert list(data_dir.iterdir()) == [target]
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: ("", ""))
    assert json.loads(bridge.saveExportFile("translations.jsonl", ""))["cancelled"]
    assert target.read_bytes() == content.encode("utf-8")
    drops = []
    bridge.gameDropped.connect(drops.append)
    bridge.deliver_drop(str(data_dir))
    assert drops == [str(data_dir)]
    assert bridge.beginDrops() == str(data_dir)
    assert bridge.beginDrops() == ""


def test_local_navigation_guard(qt_app, monkeypatch: pytest.MonkeyPatch) -> None:
    page = _LocalPage(8765)
    bridge = DesktopBridge(page)
    page.install_bridge(bridge, QUrl("http://127.0.0.1:8765/"))
    external = []
    monkeypatch.setattr(QDesktopServices, "openUrl", external.append)
    kind = QWebEnginePage.NavigationType.NavigationTypeLinkClicked
    for allowed in ["http://127.0.0.1:8765/", "http://[::1]:8765/ui/app.js", "about:blank", "data:text/html,ok"]:
        assert page.acceptNavigationRequest(QUrl(allowed), kind, True)
        assert (page.webChannel() is not None) == (allowed == "http://127.0.0.1:8765/")
    assert page.acceptNavigationRequest(QUrl("http://[::1]:8765/"), kind, True)
    assert page.webChannel() is None
    for denied in [
        "http://127.0.0.1:8766/", "http://localhost:8765/", "http://127.0.0.1.example.com:8765/",
        "http://example.com:8765/", "http://user@127.0.0.1:8765/", "file:///C:/games/",
    ]:
        assert not page.acceptNavigationRequest(QUrl(denied), kind, True)
    link = QUrl("https://example.org/")
    assert not page.acceptNavigationRequest(link, kind, False)
    assert not page.acceptNavigationRequest(link, kind, True)
    assert external == [link]


def test_web_window_loads_and_handles_os_drop(qt_app, data_dir: Path, renpy_game: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (renpy_game / "icon.png").write_bytes(icon_png(64))
    runner = ServerRunner(data_dir / "web-hub", port=0, transport=httpx.MockTransport(lambda _: httpx.Response(503)))
    window = WebMainWindow(runner)
    window.show()
    launches = []

    def launch(argv, *, cwd, **options):
        launches.append((argv, cwd))
        return SimpleNamespace(wait=lambda: 0)

    monkeypatch.setattr(web_window.subprocess, "Popen", launch)
    try:
        wait_for(lambda: run_js(window, "Boolean(document.querySelector('.game-gallery'))"))
        wait_for(lambda: run_js(window, "document.querySelector('#brand .brand-logo')?.naturalWidth === 256"))
        assert run_js(window, "document.title") == "译境"
        assert run_js(window, "document.querySelectorAll('#brand img, #brand svg').length") == 1
        assert run_js(window, "document.querySelector('.brand-logo').getBoundingClientRect().width") == 26
        assert window.web.url().query() == "desktop=1"
        assert run_js(window, "typeof QWebChannel === 'function' && Boolean(window.qt.webChannelTransport)")
        target = window.web.focusProxy() or window.web
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(renpy_game))])
        enter = QDragEnterEvent(QPointF(10, 10), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(target, enter)
        assert enter.isAccepted()
        wait_for(lambda: run_js(window, "!document.querySelector('#drop-overlay').hidden"))
        drop = QDropEvent(QPointF(10, 10), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(target, drop)
        assert drop.isAccepted()
        wait_for(lambda: run_js(window, "Boolean(document.querySelector('.game-card img')?.naturalWidth)"))
        assert run_js(window, "document.querySelector('.game-card h2').textContent") == "RenPy Game"
        assert run_js(window, "document.querySelectorAll('.magnet-grid circle').length") == 28
        assert run_js(window, "document.querySelector('#drop-overlay').hidden")
        assert window.web.url().scheme() == "http"
        assert run_js(window, "document.querySelector('.game-stage').style.getPropertyValue('--icon-tint')")
        run_js(window, "document.querySelector('.card-settings').click()")
        wait_for(lambda: run_js(window, "document.querySelector('.drawer').classList.contains('is-open')"))
        assert run_js(window, "document.querySelector('.game-mini-icon + div h3').textContent") == "RenPy Game"
        assert run_js(window, "document.activeElement.getAttribute('aria-label')") == "关闭面板"
        run_js(window, "document.querySelector('.ink-switch').click()")
        assert run_js(window, "document.querySelector('.ink-switch').getAttribute('aria-checked')") == "false"
        assert run_js(window, "getComputedStyle(document.querySelector('.drawer select')).appearance") == "none"
        QTest.keyClick(target, Qt.Key.Key_Escape)
        wait_for(lambda: run_js(window, "!document.querySelector('.drawer').open"))
        assert run_js(window, "document.activeElement.classList.contains('card-settings')")

        wait_for(lambda: run_js(window, "document.querySelector('.game-primary').getAttribute('aria-disabled') === 'false'"))
        assert run_js(window, """(() => {
            const btn = document.querySelector('.game-primary');
            window.__ringStates = [];
            window.__ringObserver = new MutationObserver(() => window.__ringStates.push(btn.dataset.ring || ''));
            window.__ringObserver.observe(btn, {attributes: true, attributeFilter: ['data-ring']});
            btn.click();
            return btn.dataset.ring;
        })()""") == "running"
        wait_for(lambda: len(launches) == 1)
        assert "done" in json.loads(run_js(window, "(() => { window.__ringObserver.disconnect(); return JSON.stringify(window.__ringStates); })()"))
        assert launches[0] == ([str(renpy_game / "Story.exe")], str(renpy_game))
        wait_for(lambda: run_js(window, "document.querySelector('.game-primary').textContent.includes('启动游戏')"))
        script = renpy_game / "game/zzz_llgt_local_translator.rpy"
        original = script.read_bytes()
        run_js(window, "document.querySelector('.game-primary').click()")
        wait_for(lambda: len(launches) == 2)
        assert script.read_bytes() == original
        script.write_bytes(original + b"\n# A local change.\n")
        run_js(window, "document.querySelector('.card-settings').click(); document.querySelector('.hold-button').focus()")
        QTest.keyClick(target, Qt.Key.Key_Space)
        QTest.qWait(850)
        assert script.exists()
        assert run_js(window, "document.querySelector('.conflict-files').hidden")

        QTest.keyPress(target, Qt.Key.Key_Space)
        wait_for(lambda: run_js(window, "document.querySelector('.hold-button').textContent.includes('强制还原')"))
        QTest.keyRelease(target, Qt.Key.Key_Space)
        assert run_js(window, "document.querySelector('.conflict-files').textContent.includes('zzz_llgt_local_translator.rpy')")
        assert script.exists()
        run_js(window, "document.querySelector('.hold-button').focus()")
        QTest.keyPress(target, Qt.Key.Key_Return)
        wait_for(lambda: not script.exists())
        QTest.keyRelease(target, Qt.Key.Key_Return)
        run_js(window, "document.querySelector('.drawer-header button').click()")
        wait_for(lambda: run_js(window, "!document.querySelector('.drawer').open"))

        run_js(window, "document.querySelector('#gateway').click()")
        wait_for(lambda: run_js(window, "!document.querySelector('[data-action=start]').hidden"))
        run_js(window, "document.querySelector('#tab-openai_local').click()")
        assert run_js(window, "document.querySelector('#api-key').type") == "password"
        run_js(window, "document.querySelector('[data-action=key]').click()")
        assert run_js(window, "document.querySelector('#api-key').type") == "text"
        run_js(window, "document.querySelector('.drawer-header button').click()")
        wait_for(lambda: run_js(window, "!document.querySelector('.drawer').open"))
        run_js(window, "document.querySelector('#settings').click()")
        wait_for(lambda: run_js(window, "document.querySelectorAll('.asset-row').length === 9"))
        run_js(window, "document.querySelector('.drawer-header button').click()")
        wait_for(lambda: run_js(window, "!document.querySelector('.drawer').open"))

        window.setMinimumSize(0, 0)
        for theme in ("light", "dark"):
            assert run_js(window, "document.documentElement.dataset.theme") == theme
            for width, height in ((1280, 860), (900, 620), (390, 844)):
                window.resize(width, height)
                wait_for(lambda: run_js(window, "innerWidth") == width)
                for view in ("games", "library", "logs"):
                    run_js(window, f"document.querySelector('#tab-{view}').click()")
                    widths = json.loads(run_js(window, "JSON.stringify([document.documentElement.scrollWidth, document.documentElement.clientWidth])"))
                    assert widths[0] <= widths[1], (theme, view, width, widths)
                assert run_js(window, "document.querySelector('#tab-logs').getAttribute('aria-selected')") == "true"
            if theme == "light":
                run_js(window, "document.querySelector('#theme-toggle').click()")
        assert run_js(window, "localStorage.getItem('llgt-theme')") == "dark"
        loaded = []
        window.web.loadFinished.connect(loaded.append)
        window.web.reload()
        wait_for(lambda: bool(loaded))
        assert loaded[-1]
        wait_for(lambda: run_js(window, "Boolean(document.querySelector('#tab-logs'))"))
        assert run_js(window, "document.documentElement.dataset.theme") == "dark"
    finally:
        close_window(window, data_dir)
        assert not runner.is_alive


def test_web_window_shows_port_error(qt_app, data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    release_startup = Event()
    with socket.socket() as listener:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        runner = ServerRunner(data_dir, port=listener.getsockname()[1])
        wait_ready = runner.wait_ready

        def wait_until_splash_checked():
            release_startup.wait()
            return wait_ready()

        monkeypatch.setattr(runner, "wait_ready", wait_until_splash_checked)
        window = WebMainWindow(runner)
        window.show()
        try:
            assert window.windowTitle() == "译境"
            assert not window.windowIcon().isNull()
            assert qt_app.applicationName() == qt_app.applicationDisplayName() == "译境"
            assert not qt_app.windowIcon().isNull()
            wait_for(lambda: run_js(window, "document.querySelector('.emblem-logo')?.naturalWidth === 256"))
            assert run_js(window, "document.querySelector('.emblem-logo').src.startsWith('data:image/png;base64,')")
            assert run_js(window, "document.querySelector('h1').textContent") == "译境"
            assert run_js(window, "document.querySelector('[role=status]').textContent") == "正在连接本地翻译服务…"
            assert run_js(window, "document.querySelector('.splash-note').textContent") == "服务就绪后将自动进入游戏画廊"
            assert run_js(window, "document.querySelector('.tide-track').offsetWidth") == 156
            reduced = run_js(window, "matchMedia('(prefers-reduced-motion: reduce)').matches")
            for selector, pseudo, name in (
                (".orbit-outer", "", "orbit-breathe"),
                (".orbit-inner", "::after", "orbit-spin"),
                (".tide-track span", "", "tide-sweep"),
            ):
                assert run_js(window, f"getComputedStyle(document.querySelector('{selector}'), '{pseudo}').animationName") == (
                    "none" if reduced else name
                )

            loaded = []
            window.web.loadFinished.connect(loaded.append)
            release_startup.set()
            wait_for(lambda: bool(loaded))
            assert loaded[-1]
            assert run_js(window, "document.querySelector('h1').textContent") == "翻译服务启动失败"
            guidance = run_js(window, "document.querySelector('[role=alert] p').textContent")
            assert "已被占用" in guidance and "--port" in guidance
            assert run_js(window, "Boolean(document.querySelector('.error-dot'))")
            assert run_js(window, "document.querySelectorAll('.orbit, .tide-track').length") == 0
            assert run_js(window, "document.getAnimations().length") == 0
        finally:
            release_startup.set()
            close_window(window, data_dir)


def test_cli_classic_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    supplied = {}
    monkeypatch.setattr(desktop_app, "run", lambda **kwargs: supplied.update(kwargs) or 0)
    assert cli.main(["gui", "--classic"]) == 0
    assert supplied["classic"] is True
