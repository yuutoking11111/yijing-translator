from __future__ import annotations

import json
import os
import subprocess
from base64 import b64encode
from html import escape
from pathlib import Path
from threading import Thread

from PySide6.QtCore import QEvent, QFile, QIODevice, QObject, QSaveFile, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import QWebEngineNewWindowRequest, QWebEnginePage, QWebEngineProfile, QWebEngineScript
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QFileDialog, QMainWindow, QWidget

from ..config import resolve_data_dir
from ..installer.detector import detect_game, game_location
from .branding import APP_NAME, LOGO_PATH, load_app_icon
from .server_runner import ServerRunner

_CANVAS = "#FAFAFA"
_DRAG_EVENTS = {QEvent.Type.DragEnter, QEvent.Type.DragMove, QEvent.Type.DragLeave, QEvent.Type.Drop}


def _result(error: str | None = None, **values: object) -> str:
    return json.dumps({"ok": error is None, "error": error, **values}, ensure_ascii=False)


class DesktopBridge(QObject):
    gameDropped = Signal(str)
    dragActiveChanged = Signal(bool)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._pending_drop = ""
        self._receiving_drops = False

    @Slot(result=str)
    def beginDrops(self) -> str:
        self._receiving_drops = True
        path, self._pending_drop = self._pending_drop, ""
        return path

    def deliver_drop(self, path: str) -> None:
        if not self._receiving_drops:
            self._pending_drop = path
        self.gameDropped.emit(path)

    @Slot(result=str)
    @Slot(str, result=str)
    def pickFolder(self, start_dir: str = "") -> str:
        return QFileDialog.getExistingDirectory(self.parent(), "选择游戏文件夹", start_dir)

    @Slot(result=str)
    @Slot(str, result=str)
    def pickExe(self, start_dir: str = "") -> str:
        path, _ = QFileDialog.getOpenFileName(self.parent(), "选择游戏程序", start_dir, "游戏程序 (*.exe)")
        return path

    @Slot(str, result=str)
    def launchGame(self, path: str) -> str:
        if not path.strip():
            return _result("请选择游戏程序。")
        try:
            root, exe = game_location(path)
            if exe is None:
                exe = detect_game(root).executable
            if exe is None:
                return _result("未找到游戏程序，请选择游戏的 EXE。")
            checked_root, exe = game_location(exe)
            if checked_root != root or exe is None:
                return _result("请选择游戏目录内的 EXE。")
            options = (
                {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
                if os.name == "nt" else {"start_new_session": True}
            )
            process = subprocess.Popen([str(exe)], cwd=str(root), **options)
            Thread(target=process.wait, name="llgt-game-process", daemon=True).start()
        except FileNotFoundError:
            return _result("找不到游戏程序，请检查路径。")
        except ValueError:
            return _result("请选择游戏本身的 EXE，工具程序和链接不受支持。")
        except OSError:
            return _result("无法启动游戏，请确认程序可正常打开。")
        return _result()

    @Slot(str, result=str)
    def openFolder(self, path: str) -> str:
        try:
            if not path.strip():
                return _result("请选择要打开的目录。")
            directory = Path(path).expanduser().resolve(strict=True)
            if not directory.is_dir():
                return _result("请选择要打开的目录。")
            if os.name == "nt":
                os.startfile(str(directory))
            elif not QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory))):
                return _result("无法打开目录，请检查系统的文件管理器。")
        except (OSError, ValueError, RuntimeError):
            return _result("无法打开目录，请检查路径与访问权限。")
        return _result()

    @Slot(str, str, result=str)
    def saveExportFile(self, default_name: str, content: str) -> str:
        name = Path(default_name).name or "translations.jsonl"
        path, _ = QFileDialog.getSaveFileName(self.parent(), "导出译文缓存", name, "JSONL 文件 (*.jsonl)")
        if not path:
            return _result(cancelled=True)
        output = QSaveFile(path)
        if not output.open(QIODevice.OpenModeFlag.WriteOnly):
            return _result("无法保存导出文件，请检查目录写入权限。")
        data = content.encode("utf-8")
        if output.write(data) != len(data):
            output.cancelWriting()
            return _result("写入导出文件失败，请检查可用空间。")
        if not output.commit():
            return _result("无法保存导出文件，请检查目录写入权限。")
        return _result()


class _LocalPage(QWebEnginePage):
    def __init__(self, port: int, parent: QObject | None = None, *, profile: QWebEngineProfile | None = None):
        if profile is None:
            super().__init__(parent)
        else:
            super().__init__(profile, parent)
        self.port = port
        self._local_channel: QWebChannel | None = None
        self._channel_host: str | None = None
        self.setBackgroundColor(QColor(_CANVAS))
        self.newWindowRequested.connect(self._open_link)

    @Slot(QWebEngineNewWindowRequest)
    def _open_link(self, request: QWebEngineNewWindowRequest) -> None:
        url = request.requestedUrl()
        if self._is_gateway(url):
            self.setUrl(url)
        elif url.scheme() == "https" and request.isUserInitiated():
            QDesktopServices.openUrl(url)

    def _is_gateway(self, url: QUrl) -> bool:
        return (
            url.scheme() == "http" and url.host() in {"127.0.0.1", "::1"}
            and url.port(80) == self.port and not url.userInfo()
        )

    def install_bridge(self, bridge: DesktopBridge, origin: QUrl) -> None:
        source = QFile(":/qtwebchannel/qwebchannel.js")
        if not source.open(QIODevice.OpenModeFlag.ReadOnly):
            return
        self._local_channel = QWebChannel(self)
        self._channel_host = origin.host()
        self._local_channel.registerObject("llgtDesktop", bridge)
        script = QWebEngineScript()
        script.setName("llgt-web-channel")
        script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
        script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
        script.setSourceCode(bytes(source.readAll()).decode("utf-8"))
        self.scripts().insert(script)

    def acceptNavigationRequest(self, url: QUrl, navigation_type, is_main_frame: bool) -> bool:
        if self._is_gateway(url):
            if is_main_frame and self._local_channel is not None:
                channel = self._local_channel if (
                    url.host() == self._channel_host and url.path() in {"", "/", "/ui/index.html"}
                ) else None
                self.setWebChannel(channel)
            return True
        if url.toString() == "about:blank" or url.scheme() == "data":
            if is_main_frame and self._local_channel is not None:
                self.setWebChannel(None)
            return True
        if is_main_frame and url.scheme() == "https":
            QDesktopServices.openUrl(url)
        return False


class _GameDropFilter(QObject):
    def __init__(self, window: QWidget, bridge: DesktopBridge):
        super().__init__(window)
        self.bridge = bridge
        self.active = False
        self.revision = 0
        self.attach(window)

    def attach(self, widget: QWidget) -> None:
        widget.setAcceptDrops(True)
        widget.installEventFilter(self)
        for child in widget.findChildren(QWidget):
            child.setAcceptDrops(True)
            child.installEventFilter(self)

    def _set_active(self, active: bool) -> None:
        self.revision += 1
        if active != self.active:
            self.active = active
            self.bridge.dragActiveChanged.emit(active)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        kind = event.type()
        if kind in {QEvent.Type.ChildAdded, QEvent.Type.ChildPolished}:
            child = event.child()
            if isinstance(child, QWidget):
                if kind == QEvent.Type.ChildPolished:
                    self.attach(child)
                else:
                    QTimer.singleShot(0, child, lambda: self.attach(child))
        if kind not in _DRAG_EVENTS:
            return False
        if kind == QEvent.Type.DragLeave:
            # Moving between Chromium's render widget and its parent sends a leave/enter pair.
            revision = self.revision
            QTimer.singleShot(0, self, lambda: self._end_drag(revision))
            event.accept()
            return True
        urls = event.mimeData().urls()
        if not urls:
            return False
        path = urls[0].toLocalFile()
        local = Path(path)
        valid = bool(path) and local.is_absolute() and (local.is_dir() or local.suffix.lower() == ".exe")
        if kind == QEvent.Type.Drop:
            self._set_active(False)
            if valid:
                self.bridge.deliver_drop(path)
        else:
            self._set_active(valid)
        if valid:
            event.acceptProposedAction()
        else:
            event.ignore()
        return True

    def _end_drag(self, revision: int) -> None:
        if revision == self.revision:
            self._set_active(False)


class WebMainWindow(QMainWindow):
    _ready = Signal(str)
    _failed = Signal(str)
    _stopped = Signal()

    def __init__(self, runner: ServerRunner | None = None) -> None:
        super().__init__()
        self.runner = runner if runner is not None else ServerRunner(graceful_shutdown=None)
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(load_app_icon())
        self.resize(1180, 780)
        self.setMinimumSize(900, 620)
        self.setStyleSheet(f"QMainWindow {{ background-color: {_CANVAS}; }}")
        self.web = QWebEngineView(self)
        self.setCentralWidget(self.web)
        self.profile = QWebEngineProfile(self)
        self.page = _LocalPage(0, self.web, profile=self.profile)
        self.web.setPage(self.page)
        self.bridge = DesktopBridge(self)
        self.drop_filter = _GameDropFilter(self, self.bridge)
        self._closing = False
        self._closed = False
        self._ready.connect(self._load_workspace)
        self._failed.connect(self._startup_error)
        self._stopped.connect(self._finish_close)
        self._present(APP_NAME, "正在连接本地翻译服务…")
        self.runner.start()
        self._startup = Thread(target=self._wait_ready, name="llgt-web-startup")
        self._startup.start()

    def _wait_ready(self) -> None:
        try:
            self.runner.wait_ready()
        except (RuntimeError, TimeoutError) as exc:
            message = str(exc)
            if message.startswith("无法启动翻译服务。"):
                message = "无法启动翻译服务，请检查监听地址、端口与配置文件。"
            self._failed.emit(message)
            return
        if self.runner.loopback_url is None:
            self._failed.emit("桌面工作台需要本机监听地址。请使用 127.0.0.1 或 ::1 重新启动。")
            return
        self._ready.emit(self.runner.loopback_url)

    @Slot(str)
    def _load_workspace(self, address: str) -> None:
        if self._closing:
            return
        url = QUrl(address + "/?desktop=1")
        startup_page, startup_profile = self.page, self.profile
        self.profile = QWebEngineProfile("llgt-workbench", self)
        self.profile.setPersistentStoragePath(str(resolve_data_dir(self.runner.data_dir) / "web_profile"))
        self.profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.MemoryHttpCache)
        self.page = _LocalPage(url.port(), self.web, profile=self.profile)
        self.web.setPage(self.page)
        startup_page.deleteLater()
        startup_profile.deleteLater()
        self.page.install_bridge(self.bridge, url)
        self.web.load(url)

    @Slot(str)
    def _startup_error(self, message: str) -> None:
        if not self._closing:
            self._present("翻译服务启动失败", message, error=True)

    def _present(self, title: str, message: str, *, error: bool = False) -> None:
        logo = b64encode(LOGO_PATH.read_bytes()).decode("ascii")
        title, message = escape(title), escape(message)
        if error:
            mode, rings = "error", ""
            status = f"""<div role="alert">
                <div class="error-title"><span class="error-dot" aria-hidden="true"></span><h1>{title}</h1></div>
                <p>{message}</p>
            </div>"""
        else:
            mode = "startup"
            rings = '<span class="orbit orbit-outer"></span><span class="orbit orbit-inner"></span>'
            status = f"""<h1>{title}</h1>
                <div class="tide-track" role="progressbar" aria-label="正在连接"><span></span></div>
                <p role="status">{message}</p>
                <p class="splash-note">服务就绪后将自动进入游戏画廊</p>"""
        self.web.setHtml(f"""<!doctype html>
        <html lang="zh-CN">
        <head>
          <meta charset="utf-8">
          <meta name="viewport" content="width=device-width, initial-scale=1">
          <title>{title}</title>
          <style>
            body {{
              background: {_CANVAS}; color: #18181B; margin: 0; min-height: 100vh;
              display: grid; place-items: center;
              font: 14px/1.5 "Segoe UI Variable Text", "Microsoft YaHei UI", sans-serif;
            }}
            main {{ width: min(420px, 84vw); text-align: center; }}
            .startup {{ animation: splash-in 320ms cubic-bezier(0.16, 1, 0.3, 1) both; }}
            .emblem {{
              position: relative; display: grid; place-items: center;
              width: 112px; height: 112px; margin: 0 auto 16px;
            }}
            .emblem::before {{
              content: ""; position: absolute; inset: -64px; pointer-events: none;
              background: radial-gradient(circle closest-side at 42% 40%, #7ec2f538 0%, #7ec2f514 48%, transparent 100%),
                          radial-gradient(circle closest-side at 58% 60%, #73dfc434 0%, #73dfc412 48%, transparent 100%);
            }}
            .emblem-logo {{
              position: relative; display: block;
              filter: drop-shadow(0 6px 14px #45779928) drop-shadow(0 1px 2px #365c7822);
            }}
            .orbit {{ position: absolute; border: 1px solid #6b9ea8; border-radius: 50%; }}
            .orbit-outer {{ inset: 2px; opacity: .28; animation: orbit-breathe 3.2s ease-out infinite; }}
            .orbit-inner {{ inset: 10px; border-color: #dce7ec; }}
            .orbit-inner::after {{
              content: ""; position: absolute; inset: -1px; border: 1px solid transparent;
              border-top-color: #6ea9cf; border-right-color: #79cbb8; border-radius: 50%;
              animation: orbit-spin 3.6s linear infinite;
            }}
            h1 {{ font-size: 22px; font-weight: 700; letter-spacing: -0.025em; margin: 0; }}
            p {{ margin: 0; color: #52525B; overflow-wrap: anywhere; }}
            .splash-note {{ color: #686870; font-size: 13px; margin-top: 4px; }}
            .tide-track {{
              width: 156px; height: 3px; margin: 18px auto 14px;
              overflow: hidden; border-radius: 999px; background: #e3eaee;
            }}
            .tide-track span {{
              display: block; width: 54px; height: 100%; border-radius: inherit;
              background: linear-gradient(90deg, #98c9f0, #68b8b8, #89d8c4);
              animation: tide-sweep 1.75s cubic-bezier(.42, 0, .58, 1) infinite;
            }}
            .error-title {{ display: flex; align-items: center; justify-content: center; gap: 9px; margin-bottom: 9px; }}
            .error-dot {{ flex: none; width: 8px; height: 8px; border-radius: 50%; background: #b7475b; }}
            @keyframes splash-in {{
              from {{ opacity: 0; transform: translateY(8px); }}
              to {{ opacity: 1; transform: translateY(0); }}
            }}
            @keyframes orbit-breathe {{
              from {{ opacity: .28; transform: scale(.96); }}
              to {{ opacity: 0; transform: scale(1.12); }}
            }}
            @keyframes orbit-spin {{ to {{ transform: rotate(1turn); }} }}
            @keyframes tide-sweep {{
              from {{ transform: translateX(-100%); }}
              to {{ transform: translateX(156px); }}
            }}
            @media (prefers-reduced-motion: reduce) {{
              *, *::after {{ animation: none !important; }}
              .tide-track span {{ margin: auto; }}
            }}
          </style>
        </head>
        <body>
          <main class="{mode}">
            <div class="emblem" aria-hidden="true">
              {rings}
              <img class="emblem-logo" src="data:image/png;base64,{logo}" width="68" height="68" alt="">
            </div>
            {status}
          </main>
        </body>
        </html>""")

    def closeEvent(self, event) -> None:
        if self._closed:
            event.accept()
            return
        event.ignore()
        if not self._closing:
            self._closing = True
            self.web.setEnabled(False)
            Thread(target=self._shutdown, name="llgt-web-shutdown").start()

    def _shutdown(self) -> None:
        self.runner.stop()
        self._startup.join()
        self._stopped.emit()

    @Slot()
    def _finish_close(self) -> None:
        self._closed = True
        self.close()
