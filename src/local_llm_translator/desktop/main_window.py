from __future__ import annotations

import os
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote, urlsplit

import httpx
from pydantic import ValidationError
from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QCloseEvent, QColor, QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QFileDialog, QFormLayout,
    QFrame, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMainWindow, QMessageBox,
    QPushButton, QScrollArea, QSpinBox, QTabWidget, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from ..config import ProviderConfig, resolve_data_dir
from ..installer.assets import asset_candidates
from ..providers.local_runtime import find_ollama, local_ollama_address
from .api_client import ApiClient, ApiError, JobQueue
from .branding import APP_NAME, load_app_icon
from .server_runner import ServerRunner

_PROVIDERS = {
    "ollama": "本地 Ollama",
    "openai_local": "本地 OpenAI 兼容（LM Studio / llama.cpp / vLLM）",
    "openai_cloud": "云端 OpenAI 兼容 API",
}
_ENGINE_TYPES = {
    "renpy_8": "Ren'Py 8 (Python 3)", "renpy_7": "Ren'Py 7 (Python 2)",
    "renpy_unknown": "Ren'Py（版本未知）", "unknown": "未识别",
}
_ERROR_TEXT = {
    "Could not reach the provider": "无法连接模型服务，请检查服务是否启动以及 Base URL 是否正确。",
    "Provider request timed out": "模型服务响应超时，请检查服务状态或调大超时秒数。",
    "Unknown provider": "这个后端已不存在，请重新打开设置。",
    "Unknown cache entry": "这条缓存已不存在，请重新搜索。",
    "No supported game engine was detected": "未识别到 Unity 或 Ren'Py 游戏。",
    "Unity requires a known executable architecture": "请直接选择 Unity 游戏的 32 位或 64 位 EXE。",
    "winhttp.dll does not match the game's executable architecture": "Unity 插件位数与游戏 EXE 不匹配。",
    "Game path must be a directory or an .exe file": "请选择游戏文件夹或 EXE。",
    "Game path is a symbolic link or reparse point": "请选择游戏本身所在的文件夹或 EXE。",
    "Asset source must be a directory": "请选择资源文件夹。",
    "The asset source and game directory must be separate": "请将资源文件夹放在游戏目录之外，两个目录不能互相包含。",
    "Provider returned invalid JSON": "模型服务返回了无法读取的数据，请核对 Base URL。",
    "Provider response is missing a model list": "模型服务未返回模型列表，可手动输入模型名称。",
    "Translation deadline exceeded": "模型翻译超时。",
    "No translation model is configured for this provider": "请在「大模型设置」中选择模型并保存。",
}
_DETECT_WARNINGS = {
    "Unity bitness could not be determined. Select the game's x86 or x64 executable.":
        "无法确定 Unity 游戏位数，请直接选择游戏的 32 位或 64 位 EXE。",
    "Ren'Py runtime version could not be determined.": "无法确定 Ren'Py 运行时版本。",
    "Both Python 2 and Python 3 runtimes were found.": "同时找到了 Python 2 和 Python 3 运行时。",
    "No supported game engine was detected.": "未识别到 Unity 或 Ren'Py 游戏，请核对路径。",
    "An existing Ren'Py translation script was found.": "游戏目录已有同名 Ren'Py 翻译脚本。",
    "Restorable offline translations were found.": "检测到可还原的离线翻译。",
}


def _message(message: str) -> str:
    if message.startswith("Provider returned HTTP "):
        status = message.rsplit(" ", 1)[-1]
        hint = {
            "401": "请核对 API Key。", "403": "请检查 API Key 的访问权限。",
            "404": "请核对 Base URL 以及模型服务的接口路径。", "429": "请求过于频繁，请稍后重试。",
        }.get(status, "请检查模型服务及其配置。")
        return f"模型服务返回 HTTP {status}。{hint}"
    for prefix, explanation in (
        ("Missing compatible Unity assets: ", "缺少与游戏匹配的 Unity 插件文件"),
        ("Ren'Py translation directory not found: ", "找不到 Ren'Py 语言目录，请先生成翻译脚本"),
        ("Multiple Unity data directories found. Selected ", "找到多个 Unity 数据目录，已选用"),
    ):
        if message.startswith(prefix):
            return f"{explanation}：{message.removeprefix(prefix)}"
    return _ERROR_TEXT.get(message, _DETECT_WARNINGS.get(message, message))


def _error_text(error: Exception) -> str:
    if isinstance(error, ApiError):
        detail = error.detail
        if isinstance(detail, dict):
            detail = detail.get("error")
        if isinstance(detail, str):
            return _message(detail)
        if error.status == 422 and isinstance(detail, list):
            fields = [" / ".join(map(str, item["loc"][1:])) for item in detail]
            return "请检查输入的字段：" + "、".join(dict.fromkeys(fields))
    if isinstance(error, httpx.TimeoutException):
        return "等待翻译服务响应超时，请稍后重试。"
    if isinstance(error, httpx.TransportError):
        return "无法连接内嵌翻译服务，请检查窗口顶部的服务状态。"
    return str(error)


def _label(text: str = "", *, role: str = "", wrap: bool = False) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(wrap)
    if role:
        label.setProperty("role", role)
    return label


def _button(text: str, action: Callable, *, role: str = "") -> QPushButton:
    button = QPushButton(text)
    button.clicked.connect(action)
    if role:
        button.setProperty("role", role)
    return button


def _row(*widgets: QWidget, stretch: bool = True) -> QHBoxLayout:
    row = QHBoxLayout()
    for widget in widgets:
        row.addWidget(widget, int(isinstance(widget, QLineEdit)))
    if stretch:
        row.addStretch()
    return row


def _combo(entries: dict[str, str]) -> QComboBox:
    combo = QComboBox()
    for key, text in entries.items():
        combo.addItem(text, key)
    return combo


def _choose(combo: QComboBox, value: str) -> None:
    index = combo.findData(value)
    if index < 0:
        combo.addItem(value, value)
        index = combo.count() - 1
    combo.setCurrentIndex(index)


def _scroll(widget: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setWidget(widget)
    return area


def _scrolling_layout(page: QWidget) -> tuple[QVBoxLayout, QVBoxLayout]:
    shell = QVBoxLayout(page)
    panel = QWidget()
    content = QVBoxLayout(panel)
    content.setContentsMargins(0, 0, 4, 0)
    shell.addWidget(_scroll(panel), 1)
    return shell, content


def _table(headers: list[str], stretch_columns: tuple[int, ...], *, editable: bool = False) -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().hide()
    table.verticalHeader().setDefaultSectionSize(36)
    table.setAlternatingRowColors(True)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    if not editable:
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    header = table.horizontalHeader()
    header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    for column in stretch_columns:
        header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
    return table


def _cell(text: object, *, editable: bool = False) -> QTableWidgetItem:
    item = QTableWidgetItem(str(text))
    if not editable:
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
    if text:
        item.setToolTip(str(text))
    return item


def _engine_name(engine_type: str) -> str:
    if engine_type.startswith("unity_"):
        _, runtime, arch = engine_type.split("_")
        bits = {"x64": "64位", "x86": "32位"}.get(arch, "位数未知")
        return f"Unity {'Mono' if runtime == 'mono' else 'IL2CPP'} ({bits})"
    return _ENGINE_TYPES.get(engine_type, engine_type)


class _GamePage(QWidget):
    def __init__(self, window: MainWindow) -> None:
        super().__init__()
        self.window = window
        self.game: dict | None = None

        shell, layout = _scrolling_layout(self)
        self.drop_hint = _label("把游戏文件夹或 EXE 拖到窗口内", role="drop")
        self.drop_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.drop_hint)
        self.path = QLineEdit(placeholderText="粘贴游戏路径并按 Enter")
        self.path.returnPressed.connect(self.detect_path)
        self.path.textEdited.connect(self._clear_game)
        self.folder = _button("选择文件夹", self._browse_folder)
        self.exe = _button("选择 EXE", self._browse_exe)
        self.detect_button = _button("识别游戏", self.detect_path)
        layout.addLayout(_row(self.path, self.folder, self.exe, self.detect_button, stretch=False))
        self.recent = QComboBox()
        self.recent.setMinimumWidth(195)
        self.recent.setMaximumWidth(500)
        self.recent.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.recent.activated.connect(self._recent_selected)
        layout.addLayout(_row(_label("最近游戏"), self.recent))

        info = QGroupBox("游戏识别")
        form = QFormLayout(info)
        self.game_name = _label("—")
        self.engine = _label("等待选择游戏")
        self.profile = _label("—")
        self.install_status = _label("—")
        for title, label in (
            ("游戏", self.game_name), ("引擎", self.engine), ("游戏配置 ID", self.profile),
            ("安装状态", self.install_status),
        ):
            form.addRow(title, label)
        self.warnings = _label(role="notice", wrap=True)
        self.warnings.hide()
        form.addRow(self.warnings)
        layout.addWidget(info)

        options = QGroupBox("翻译选项")
        form = QFormLayout(options)
        self.source = _combo({"auto": "自动检测 (auto)", "ja": "日语 (ja)", "en": "英语 (en)", "ko": "韩语 (ko)"})
        self.target = _combo({"zh-CN": "简体中文 (zh-CN)", "zh-TW": "繁体中文 (zh-TW)"})
        form.addRow("源语言 → 目标语言", _row(self.source, _label("→"), self.target))
        self.font_override = QCheckBox("自动替换字体")
        self.font_override.setChecked(True)
        form.addRow(self.font_override)
        layout.addWidget(options)

        self.unity_box = QGroupBox("Unity 插件")
        self.unity_box.setProperty("role", "engine")
        form = QFormLayout(self.unity_box)
        self.assets = QLineEdit(placeholderText="选择与游戏运行时和位数匹配的开源插件资源")
        self.assets.returnPressed.connect(self._save_assets)
        form.addRow("开源插件资源", _row(
            self.assets, _button("选择目录", self._browse_assets), _button("保存目录", self._save_assets),
            stretch=False,
        ))
        self.asset_note = _label("仅只读白名单提取开源 BepInEx/XUnity 与 OFL 字体。", wrap=True)
        self._recommended: Path | None = None
        self._auto_assets = ""
        form.addRow(self.asset_note)
        self.use_recommended = _button("使用推荐目录", self._use_recommended)
        self.use_recommended.hide()
        form.addRow(self.use_recommended)
        self.protocol = _combo({
            "auto": "自动优先 V2 批量", "v2": "CustomTranslateV2 批量", "get": "CustomTranslate GET 兼容",
        })
        form.addRow("翻译协议", self.protocol)
        self.unity_box.hide()
        layout.addWidget(self.unity_box)

        self.renpy_box = QGroupBox("Ren'Py 设置")
        self.renpy_box.setProperty("role", "engine")
        form = QFormLayout(self.renpy_box)
        self.wait_ms = QSpinBox(minimum=0, maximum=5000, value=800, suffix=" ms")
        form.addRow("首帧同步等待", _row(
            self.wait_ms, _label("本地模型快时直接出中文，超时后在后台补刷。", role="muted", wrap=True),
        ))
        self.renpy_font_source = _label(role="muted", wrap=True)
        form.addRow("中文字体", _row(
            self.renpy_font_source, _button("选择字体资源目录", self._browse_assets),
        ))
        self.renpy_recommended = _button("使用推荐目录", self._use_recommended)
        self.renpy_recommended.hide()
        form.addRow(self.renpy_recommended)
        self.tl_lang = QLineEdit("chinese")
        self.tl_lang.textChanged.connect(self._set_batch_label)
        self.batch = _button("离线批翻 game/tl/chinese", self._batch)
        form.addRow("离线翻译语言名", _row(self.tl_lang, self.batch, stretch=False))
        self.renpy_box.hide()
        layout.addWidget(self.renpy_box)

        self.install = _button("一键安装游戏内汉化", self._install, role="primary")
        self.launch = _button("启动游戏", self._launch)
        self.rollback = _button("一键还原游戏", self._rollback)
        shell.addLayout(_row(self.install, self.launch, self.rollback))
        self.feedback = _label(role="notice", wrap=True)
        shell.addWidget(self.feedback)
        layout.addStretch()

    @property
    def profile_id(self) -> str | None:
        return self.game["profile_id"] if self.game and self.game["engine"] != "unknown" else None

    def init_config(self, config: dict, recommended: Path | None) -> None:
        defaults = config["install_defaults"]
        _choose(self.source, defaults["default_source_lang"])
        _choose(self.target, defaults["default_target_lang"])
        self.wait_ms.setValue(defaults["renpy_hybrid_wait_ms"])
        self.assets.setText(config["unity_assets"]["unity_asset_source_dir"] or "")
        self.set_recents(defaults["recent_games"])
        self._recommended = recommended
        self._show_renpy_font_source()

    def set_recents(self, paths: list[str]) -> None:
        self.recent.clear()
        self.recent.addItem("选择已安装过的游戏", None)
        for path in paths:
            self.recent.addItem(path, path)

    def update_controls(self) -> None:
        jobs = self.window.jobs
        ready = self.window.ready and not (jobs.busy("game") or jobs.busy("config"))
        game = self.game or {}
        for widget in (self.path, self.folder, self.exe, self.detect_button, self.recent,
                       self.unity_box, self.renpy_box, self.source, self.target, self.font_override):
            widget.setEnabled(ready)
        supported = game.get("engine") in {"unity", "renpy"}
        installable = supported and (game["engine"] == "renpy" or bool(
            game["architecture"] or game.get("unity_adapter_kind")
        ))
        self.install.setEnabled(ready and installable)
        self.launch.setEnabled(ready and supported and bool(game["executable"]))
        self.rollback.setEnabled(ready and bool(game.get("can_rollback")))
        self.batch.setEnabled(ready and bool(self.tl_lang.text().strip()))

    def _show_game(self, game: dict | None) -> None:
        self.game = game
        self.game_name.setText(Path(game["game_root"]).name if game else "—")
        self.profile.setText(game["profile_id"] if game else "—")
        engine = _engine_name(game["engine_type"]) if game else "等待识别"
        status = "—"
        warnings = []
        if game:
            if game["engine"] == "unity":
                adapter = game.get("unity_adapter_kind")
                if adapter == "reipatcher":
                    engine += " · 已有 ReiPatcher/XUnity（直连配置）"
                elif adapter == "bepinex":
                    engine += " · 已有 BepInEx/XUnity（直连配置）"
                elif game["engine_type"].startswith("unity_mono_"):
                    engine += " · 需部署 BepInEx"
            status = {
                "installed": f"已安装，共 {game['installed_files']} 个文件",
                "not_installed": "未安装", "external": "检测到已有插件", "invalid": "安装记录异常",
            }[game["installation_status"]]
            warnings = game["warnings"]
            if game["engine"] != "unknown" and not game["executable"]:
                warnings = [*warnings, "未找到可启动的 EXE，请直接选择游戏主程序。"]
        self.install_status.setText(status)
        self.engine.setText(engine)
        self.warnings.setText("\n".join(map(_message, warnings)))
        self.warnings.setVisible(bool(warnings))
        self.unity_box.setVisible(bool(game and game["engine"] == "unity"))
        self.renpy_box.setVisible(bool(game and game["engine"] == "renpy"))
        self._show_unity_assets()
        self.window.library.glossary.set_profile(self.profile_id)
        self.update_controls()

    def _clear_game(self) -> None:
        self._show_game(None)
        self.feedback.clear()

    def _browse_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择游戏文件夹")
        if path:
            self.detect_path(path)

    def _browse_exe(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择游戏 EXE", filter="游戏程序 (*.exe)")
        if path:
            self.detect_path(path)

    def _recent_selected(self, index: int) -> None:
        if path := self.recent.itemData(index):
            self.detect_path(path)

    def detect_path(self, path: str | None = None, *, refresh: bool = False) -> None:
        if not self.window.ready or self.window.jobs.busy("game") or self.window.jobs.busy("config"):
            return
        path = (self.path.text() if path is None or isinstance(path, bool) else path).strip().strip('"')
        if not path:
            self.feedback.setText("请选择游戏文件夹或 EXE。")
            return
        self.path.setText(path)
        if not refresh:
            self._clear_game()
            self.feedback.setText("正在识别游戏…")

        def detected(game: dict) -> None:
            self._show_game(game)
            if not refresh:
                self.feedback.clear()

        self._request("detect", {"path": path}, detected)

    def _browse_assets(self) -> None:
        title = "选择含 OFL 许可的中文字体资源目录" if self.game["engine"] == "renpy" else "选择开源 Unity 插件资源目录"
        path = QFileDialog.getExistingDirectory(self, title, self.assets.text())
        if path:
            self.assets.setText(path)
            self._save_assets()

    def _use_recommended(self) -> None:
        recommended = self.game.get("unity_recommended_asset_source") if self.game["engine"] == "unity" else self._recommended
        if recommended:
            self.assets.setText(str(recommended))
            self._save_assets()

    def _save_assets(self) -> None:
        api = self.window.api
        source = self.assets.text().strip().strip('"')

        def save() -> dict:
            if source and not Path(source).expanduser().is_dir():
                raise ValueError("找不到资源目录，请重新选择。")
            return api.update_config(lambda config: config["unity_assets"].update(unity_asset_source_dir=source or None))

        def saved(config: dict) -> None:
            self.window.apply_config(config)
            self._auto_assets = ""
            self.assets.setText(config["unity_assets"]["unity_asset_source_dir"] or "")
            self._show_renpy_font_source()
            self.feedback.setText("已保存资源目录。" if source else "已清空资源目录。")

        self.window.run_job("config", save, saved, self._failed, write=True)

    def _show_renpy_font_source(self) -> None:
        source = self.assets.text()
        tooltip = "请选择含开源中文字体及 OFL 许可的目录。"
        if not source and self._recommended:
            tooltip += f"\n推荐目录 {self._recommended}，仅只读白名单提取 OFL 字体。"
        self.renpy_font_source.setText(source or tooltip)
        self.renpy_recommended.setVisible(bool(self._recommended and not source))

    def _show_unity_assets(self) -> None:
        game = self.game or {}
        recommended = game.get("unity_recommended_asset_source")
        if self._auto_assets and self.assets.text() == self._auto_assets:
            self.assets.clear()
        self._auto_assets = ""
        if recommended and not self.assets.text().strip():
            self.assets.setText(recommended)
            self._auto_assets = recommended
        self.use_recommended.setVisible(bool(recommended))
        if game.get("unity_adapter_kind"):
            self.asset_note.setText("已检测到游戏内现有 XUnity 插件，将直接备份并配置指向本地网关，保留原有字体。")
            self.assets.setPlaceholderText("可留空")
        else:
            note = "仅只读白名单提取开源 BepInEx/XUnity 与 OFL 字体。"
            self.asset_note.setText(f"推荐目录 {recommended}\n{note}" if recommended else note)
            self.assets.setPlaceholderText("选择与游戏运行时和位数匹配的开源插件资源")

    def _game_languages(self) -> dict:
        return {
            "path": self.path.text(),
            "source_lang": self.source.currentData(),
            "target_lang": self.target.currentData(),
        }

    def _install(self) -> None:
        body = self._game_languages()
        body["override_font"] = self.font_override.isChecked()
        if self.game["engine"] == "unity":
            source = self.assets.text().strip().strip('"')
            if not source:
                source = self.game.get("unity_recommended_asset_source")
            body.update(asset_source_dir=source, unity_mode=self.protocol.currentData())
        else:
            body["renpy_hybrid_wait_ms"] = self.wait_ms.value()
        self.feedback.setText("正在安装游戏内汉化…")

        def installed(summary: dict) -> None:
            protocol = {"v2": " · V2 批量", "get": " · GET 兼容"}.get(summary["unity_mode"], "")
            self.feedback.setText(f"安装成功，写入 {summary['written']} 个文件{protocol}。现在可以启动游戏。")
            self.detect_path(refresh=True)
            self.window.refresh_recents()

        self._request("install", body, installed, write=True)

    def _launch(self) -> None:
        if not self.window.has_model(self.feedback):
            return
        executable = Path(self.game["executable"])

        def launch() -> None:
            os.startfile(str(executable), cwd=str(executable.parent))

        self.window.run_job(
            "game", launch, lambda _: self.feedback.setText("已启动游戏，请保持翻译服务运行。"),
            self._failed, write=True,
        )

    def _rollback(self, *, force: bool = False) -> None:
        self.feedback.setText("正在还原游戏文件…")

        def restored(summary: dict) -> None:
            self.feedback.setText(f"还原完成。恢复 {summary['restored']} 个文件，移除 {summary['removed']} 个文件。")
            self.detect_path(refresh=True)

        def failed(error: Exception) -> None:
            if isinstance(error, ApiError) and error.status == 409 and isinstance(error.detail, dict):
                files = error.detail.get("files")
                if files:
                    dialog = QMessageBox(QMessageBox.Icon.Warning, "还原冲突",
                                        "部分文件在安装后被修改。是否强制还原并覆盖这些改动？",
                                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
                    dialog.setTextFormat(Qt.TextFormat.PlainText)
                    dialog.setDetailedText("\n".join(files))
                    dialog.setDefaultButton(QMessageBox.StandardButton.No)
                    if dialog.exec() == QMessageBox.StandardButton.Yes:
                        self._rollback(force=True)
                    else:
                        self.feedback.setText("已取消还原。")
                    return
            self._failed(error)

        self._request("rollback", {"path": self.path.text(), "force": force}, restored, failed, write=True)

    def _set_batch_label(self, language: str) -> None:
        self.batch.setText(f"离线批翻 game/tl/{language.strip() or '…'}")
        self.update_controls()

    def _batch(self) -> None:
        if not self.window.has_model(self.feedback):
            return
        body = self._game_languages()
        body["tl_lang"] = self.tl_lang.text().strip()
        self.feedback.setText("正在批翻 Ren'Py 离线文本，可在「实时日志」查看进度…")

        def finished(summary: dict) -> None:
            text = (f"离线批翻完成。更新 {summary['files_modified']} 个文件，"
                    f"翻译 {summary['translated']} 条，跳过 {summary['skipped']} 条，失败 {summary['failed']} 条。")
            if summary["errors"]:
                text += f"\n{summary['errors'][0]}"
            self.feedback.setText(text)
            self.detect_path(refresh=True)

        self._request("renpy-batch", body, finished, write=True)

    def _request(
        self, route: str, body: dict, success: Callable, failure: Callable | None = None, *, write: bool = False,
    ) -> None:
        api = self.window.api
        self.window.run_job(
            "game", lambda: api.request("POST", f"/admin/games/{route}", body=body, read_timeout=None),
            success, failure or self._failed, write=write,
        )

    def _failed(self, error: Exception) -> None:
        self.feedback.setText(f"操作失败。{_error_text(error)}")


class _ProviderPage(QWidget):
    def __init__(self, window: MainWindow) -> None:
        super().__init__()
        self.window = window
        self._drafts: dict[str, dict] = {}
        self._selected: str | None = None
        shell, layout = _scrolling_layout(self)
        self.provider = _combo({})
        self.provider.currentIndexChanged.connect(self._switch)
        layout.addLayout(_row(_label("当前启用的翻译后端"), self.provider))

        presets = (
            ("Ollama 原生 (127.0.0.1:11434)", "ollama", "http://127.0.0.1:11434"),
            ("LM Studio (127.0.0.1:1234/v1)", "openai_local", "http://127.0.0.1:1234/v1"),
            ("llama.cpp (127.0.0.1:8080/v1)", "openai_local", "http://127.0.0.1:8080/v1"),
            ("DeepSeek 云端 (api.deepseek.com/v1)", "openai_cloud", "https://api.deepseek.com/v1"),
        )
        self.presets = QGroupBox("快捷预设")
        preset_layout = QVBoxLayout(self.presets)
        for group in (presets[:2], presets[2:]):
            buttons = [
                _button(label, lambda checked=False, key=key, url=url: self._preset(key, url))
                for label, key, url in group
            ]
            preset_layout.addLayout(_row(*buttons))
        layout.addWidget(self.presets)

        self.form_box = QGroupBox("模型连接")
        form = QFormLayout(self.form_box)
        self.url = QLineEdit(placeholderText="http://127.0.0.1:11434")
        form.addRow("Base URL", self.url)
        self.model = QComboBox()
        self.model.setEditable(True)
        self.model.setMinimumContentsLength(14)
        self.model.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.model.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.model.lineEdit().setPlaceholderText("选择或输入模型名称")
        self.refresh = _button("刷新模型列表", lambda: self._discover(test=False))
        model_row = _row(stretch=False)
        model_row.addWidget(self.model, 1)
        model_row.addWidget(self.refresh)
        form.addRow("模型名称", model_row)
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.show_key = QCheckBox("显示")
        self.show_key.toggled.connect(self._toggle_key)
        form.addRow("API Key", _row(self.key, self.show_key, stretch=False))
        self.temperature = QLineEdit()
        self.timeout = QLineEdit()
        self.concurrency = QLineEdit()
        for field in (self.temperature, self.timeout, self.concurrency):
            field.setMaximumWidth(85)
        form.addRow("温度 (Temperature)", _row(
            self.temperature, _label("超时秒数"), self.timeout, _label("并发数"), self.concurrency,
        ))
        self.schema = QCheckBox("启用 JSON Schema 约束")
        self.prompt_mode = _combo({
            "auto": "自动适配 (推荐)", "json_batch": "通用大模型 (JSON 批量)",
            "plain_text": "专用翻译模型 (纯文本直译)",
        })
        form.addRow("翻译模式", self.prompt_mode)
        form.addRow(self.schema)
        layout.addWidget(self.form_box)

        self.ollama_box = QGroupBox("Ollama 选项")
        form = QFormLayout(self.ollama_box)
        self.keep_alive = QLineEdit(placeholderText="15m")
        self.num_gpu = QLineEdit(placeholderText="留空自动")
        for field in (self.keep_alive, self.num_gpu):
            field.setMaximumWidth(100)
        form.addRow("保活时间 (keep_alive)", _row(self.keep_alive))
        form.addRow("GPU 卸载层数 (num_gpu)", _row(
            self.num_gpu, _label("显存紧张时可调小或填 0（纯 CPU）。", role="muted", wrap=True),
        ))
        layout.addWidget(self.ollama_box)

        gateway = QGroupBox("内嵌翻译服务")
        form = QFormLayout(gateway)
        self.port = QSpinBox(minimum=1, maximum=65535, value=8765)
        form.addRow("监听端口", _row(self.port, _label("更改端口后需重新打开工具。", role="muted")))
        layout.addWidget(gateway)
        self.test = _button("测试连接", lambda: self._discover(test=True))
        self.warmup = _button("预热模型", self._warmup)
        self.start_local = _button("启动本地 Ollama", self._start_ollama)
        self.start_local.hide()
        self.url.textChanged.connect(self.start_local.hide)
        self.save = _button("保存并生效", self._save, role="primary")
        shell.addLayout(_row(self.test, self.warmup, self.start_local, self.save))
        self.feedback = _label(role="notice", wrap=True)
        shell.addWidget(self.feedback)
        layout.addStretch()

    def init_config(self, config: dict) -> None:
        with QSignalBlocker(self.provider):
            for key, provider in config["providers"].items():
                label = _PROVIDERS[provider["kind"]]
                self.provider.addItem(label if key == provider["kind"] else f"{label} ({key})", key)
            _choose(self.provider, config["active_provider"])
        self.port.setValue(config["server"]["port"])
        self._switch()

    def update_controls(self) -> None:
        jobs = self.window.jobs
        idle = self.window.ready and not (jobs.busy("provider") or jobs.busy("config"))
        for widget in (self.provider, self.presets, self.form_box, self.ollama_box,
                       self.test, self.warmup, self.start_local, self.port):
            widget.setEnabled(idle)
        self.save.setEnabled(idle and not jobs.busy("game"))

    def _form(self) -> dict:
        return {
            **self.window.config["providers"][self._selected],
            "base_url": self.url.text().strip(),
            "model": self.model.currentText().strip(),
            "api_key": self.key.text().strip(),
            "temperature": self.temperature.text().strip(),
            "timeout_sec": self.timeout.text().strip(),
            "max_concurrency": self.concurrency.text().strip(),
            "use_json_schema": self.schema.isChecked(),
            "prompt_mode": self.prompt_mode.currentData(),
            "keep_alive": self.keep_alive.text().strip(),
            "num_gpu": self.num_gpu.text().strip() or None,
        }

    def _switch(self) -> None:
        if self._selected is not None:
            self._drafts[self._selected] = self._form()
        self._selected = self.provider.currentData()
        config = self._drafts.get(self._selected, self.window.config["providers"][self._selected])
        self.url.setText(config["base_url"])
        self.model.clear()
        self.model.setEditText(config["model"])
        self.show_key.setChecked(False)
        self.key.setText(config["api_key"])
        self.temperature.setText(str(config["temperature"]))
        self.timeout.setText(str(config["timeout_sec"]))
        self.concurrency.setText(str(config["max_concurrency"]))
        self.schema.setChecked(config["use_json_schema"])
        _choose(self.prompt_mode, config.get("prompt_mode", "auto"))
        self.keep_alive.setText(config.get("keep_alive", "15m"))
        num_gpu = config.get("num_gpu")
        self.num_gpu.setText("" if num_gpu is None else str(num_gpu))
        self.ollama_box.setVisible(config["kind"] == "ollama")
        self.start_local.hide()
        self.feedback.clear()

    def _toggle_key(self, visible: bool) -> None:
        self.key.setEchoMode(QLineEdit.EchoMode.Normal if visible else QLineEdit.EchoMode.Password)

    def _preset(self, provider: str, url: str) -> None:
        index = self.provider.findData(provider)
        if index < 0:
            self.feedback.setText("配置中没有这个后端。")
            return
        self.provider.setCurrentIndex(index)
        self.url.setText(url)
        self.feedback.setText("已填入预设地址。可以先测试连接，再保存。")

    def _validated_form(self) -> dict | None:
        try:
            return ProviderConfig.model_validate(self._form()).model_dump(mode="json")
        except ValidationError as exc:
            names = {
                "base_url": "Base URL", "api_key": "API Key", "temperature": "温度（0–2）",
                "timeout_sec": "超时秒数（大于 0）", "max_concurrency": "并发数（至少为 1）",
                "num_gpu": "GPU 卸载层数（留空或填非负整数）",
            }
            fields = [names.get(error["loc"][0], str(error["loc"][0])) for error in exc.errors(include_input=False)]
            self.feedback.setText("请检查输入：" + "、".join(fields))
            return None

    def _discover(self, *, test: bool) -> None:
        draft = self._validated_form()
        if draft is None:
            return
        provider = self._selected
        changed = draft != self.window.config["providers"][provider]
        api = self.window.api
        route = "test" if test else "models"
        method = "POST" if test or changed else "GET"
        body = draft if changed else None
        self.feedback.setText("正在测试连接…" if test else "正在获取模型列表…")
        self.start_local.hide()

        def received(result: dict) -> None:
            if test and not result["ok"]:
                self.feedback.setText(f"连接失败。{_message(result['error'] or '请核对模型服务配置。')}")
                self.start_local.setVisible(self._can_start_local_ollama(draft["kind"], draft["base_url"]))
                return
            models = [item["id"] for item in result["models"]]
            current = self.model.currentText()
            self.model.clear()
            self.model.addItems(models)
            if current:
                self.model.setEditText(current)
            if test:
                self.feedback.setText(f"连接成功 · {result['latency_ms']:.0f} ms · 找到 {len(models)} 个模型。")
            else:
                self.feedback.setText(f"找到 {len(models)} 个模型。" if models else "服务未返回模型，可手动输入模型名称。")

        self.window.run_job(
            "provider",
            lambda: api.request(method, f"/admin/providers/{quote(provider, safe='')}/{route}", body=body,
                                read_timeout=max(10, draft["timeout_sec"] + 5)),
            received, self._failed,
        )

    def _warmup(self) -> None:
        draft = self._validated_form()
        if draft is None:
            return
        api = self.window.api
        provider = self._selected
        self.feedback.setText("正在预热模型…")

        def finished(result: dict) -> None:
            status = "预热成功" if result["ok"] else "预热失败"
            error = f" {_message(result['error'])}" if result["error"] else ""
            self.feedback.setText(f"{status} · {result['model']} · {result['latency_ms']:.0f} ms。{result['detail']}{error}")
            if not result["ok"]:
                self.start_local.setVisible(self._can_start_local_ollama(draft["kind"], draft["base_url"]))
            else:
                self.start_local.hide()

        self.window.run_job("provider", lambda: api.warmup_provider(provider, draft), finished, self._failed)

    def _can_start_local_ollama(self, kind: str | None = None, base_url: str | None = None) -> bool:
        if kind is None and self.window.config is not None and self._selected in self.window.config["providers"]:
            kind = self.window.config["providers"][self._selected]["kind"]
        url = self.url.text().strip() if base_url is None else base_url
        return bool(kind == "ollama" and local_ollama_address(url) and find_ollama())

    def _start_ollama(self) -> None:
        api = self.window.api
        url = self.url.text().strip()
        self.feedback.setText("正在启动本地 Ollama…")

        def finished(result: dict) -> None:
            self.feedback.setText(result["detail"])
            self.start_local.setVisible(not result["ok"])

        self.window.run_job("provider", lambda: api.start_ollama(url), finished, self._failed, write=True)

    def _save(self) -> None:
        draft = self._validated_form()
        if draft is None:
            return
        provider = self._selected
        port = self.port.value()
        port_changed = port != self.window.config["server"]["port"]
        api = self.window.api
        self.feedback.setText("正在保存设置…")

        def update(config: dict) -> None:
            config["active_provider"] = provider
            config["providers"][provider] = draft
            config["server"]["port"] = port

        def saved(config: dict) -> None:
            self.window.apply_config(config)
            self.url.setText(draft["base_url"])
            text = "模型设置已保存并生效。"
            if port_changed or self.window.pending_port is not None:
                self.window.pending_port = port if port != urlsplit(api.url).port else None
                self.window.show_running()
                if self.window.pending_port is not None:
                    text += f"已保存监听端口 {port}，请重新打开工具后再使用新端口。"
            self.feedback.setText(text)

        self.window.run_job("config", lambda: api.update_config(update), saved, self._failed, write=True)

    def _failed(self, error: Exception) -> None:
        self.feedback.setText(f"操作失败。{_error_text(error)}")
        if self._can_start_local_ollama():
            self.start_local.setVisible(True)


class _GlossaryPage(QWidget):
    def __init__(self, window: MainWindow) -> None:
        super().__init__()
        self.window = window
        self._profile: str | None = None
        self._scope: str | None = None
        self._drafts: dict[str | None, list[dict]] = {}
        self._glossary: dict | None = None
        self._rendered = False
        layout = QVBoxLayout(self)
        self.scope = _combo({"global": "全局词库", "game": "当前游戏专属词库"})
        self.scope.currentIndexChanged.connect(self._switch_scope)
        self.profile = _label("请先在「一键汉化」中识别游戏。", role="muted", wrap=True)
        layout.addLayout(_row(self.scope, self.profile))
        self.table = _table(["原文", "译文", "备注", "锁定"], (0, 1, 2), editable=True)
        self.table.itemSelectionChanged.connect(self.update_controls)
        layout.addWidget(self.table, 1)
        self.add = _button("新增一行", self._add)
        self.remove = _button("删除选中", self._remove)
        self.save = _button("保存词库", self._save, role="primary")
        layout.addLayout(_row(self.add, self.remove, self.save))
        self.feedback = _label(role="notice", wrap=True)
        layout.addWidget(self.feedback)

    def load(self) -> None:
        api = self.window.api

        def loaded(glossary: dict) -> None:
            self._glossary = glossary
            self._render()

        self.window.run_job("glossary", lambda: api.request("GET", "/admin/glossary"), loaded, self._failed)

    def set_profile(self, profile: str | None) -> None:
        if self._profile == profile:
            return
        self._profile = profile
        self._show_profile()
        if self.scope.currentData() == "game":
            self._switch_scope()

    def _show_profile(self) -> None:
        self.profile.setText(f"当前游戏配置 ID：{self._profile}" if self._profile else "请先在「一键汉化」中识别游戏。")

    def update_controls(self) -> None:
        idle = self.window.ready and not self.window.jobs.busy("glossary")
        enabled = idle and self._glossary is not None and self._available()
        self.scope.setEnabled(idle)
        self.table.setEnabled(enabled)
        self.add.setEnabled(enabled)
        self.remove.setEnabled(enabled and self.table.currentRow() >= 0)
        self.save.setEnabled(enabled)

    def _available(self) -> bool:
        return self.scope.currentData() == "global" or self._profile is not None

    def _switch_scope(self) -> None:
        if self._rendered:
            self._drafts[self._scope] = self._entries()
        self._scope = self._profile if self.scope.currentData() == "game" else None
        self.feedback.clear()
        self._render()

    def _render(self) -> None:
        self.table.setRowCount(0)
        self._rendered = self._glossary is not None and self._available()
        if self._rendered:
            saved = self._glossary["global"] if self._scope is None else self._glossary["profiles"].get(self._scope, [])
            for entry in self._drafts.get(self._scope, saved):
                self._append(entry)
        self.update_controls()

    def _append(self, entry: dict) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        for column, name in enumerate(("source", "target", "note")):
            self.table.setItem(row, column, _cell(entry.get(name, ""), editable=True))
        locked = _cell("")
        locked.setFlags(locked.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        locked.setCheckState(Qt.CheckState.Checked if entry.get("locked") else Qt.CheckState.Unchecked)
        self.table.setItem(row, 3, locked)

    def _entries(self) -> list[dict]:
        return [
            {
                "source": self.table.item(row, 0).text().strip(),
                "target": self.table.item(row, 1).text().strip(),
                "note": self.table.item(row, 2).text(),
                "locked": self.table.item(row, 3).checkState() == Qt.CheckState.Checked,
            }
            for row in range(self.table.rowCount())
        ]

    def _add(self) -> None:
        row = self.table.rowCount()
        self._append({})
        self.table.setCurrentCell(row, 0)
        self.table.editItem(self.table.item(row, 0))

    def _remove(self) -> None:
        if self.table.currentRow() >= 0:
            self.table.removeRow(self.table.currentRow())
            self.update_controls()

    def _save(self) -> None:
        entries = self._entries()
        if any(not entry["source"] or not entry["target"] for entry in entries):
            self.feedback.setText("请填写每行的原文和译文，或删除空白行。")
            return
        if len({entry["source"] for entry in entries}) != len(entries):
            self.feedback.setText("同一词库内的原文不能重复。")
            return
        profile = self._scope
        api = self.window.api
        self.feedback.setText("正在保存词库…")

        def save() -> dict:
            glossary = api.request("GET", "/admin/glossary")
            if profile is None:
                glossary["global"] = entries
            else:
                glossary["profiles"][profile] = entries
            return api.request("PUT", "/admin/glossary", body=glossary)

        def saved(glossary: dict) -> None:
            self._glossary = glossary
            self._drafts.pop(profile, None)
            self.feedback.setText(f"已保存 {len(entries)} 条词条。")
            self._render()

        self.window.run_job("glossary", save, saved, self._failed, write=True)

    def _failed(self, error: Exception) -> None:
        self.feedback.setText(f"词库操作失败。{_error_text(error)}")


class _CachePage(QWidget):
    _PAGE_SIZE = 50

    def __init__(self, window: MainWindow) -> None:
        super().__init__()
        self.window = window
        self._query = ""
        self._offset = 0
        self._total = 0
        layout = QVBoxLayout(self)
        self.keyword = QLineEdit(placeholderText="按原文或译文搜索")
        self.keyword.returnPressed.connect(self.search)
        self.search_button = _button("搜索", self.search, role="primary")
        layout.addLayout(_row(self.keyword, self.search_button, stretch=False))
        self.table = _table(["原文", "译文（双击编辑）", "引擎", "命中次数"], (0, 1), editable=True)
        self.table.itemSelectionChanged.connect(self.update_controls)
        layout.addWidget(self.table, 1)
        self.save = _button("保存修改", self._save)
        self.remove = _button("删除条目", self._remove)
        self.export = _button("导出 JSONL", self._export)
        self.previous = _button("上一页", lambda: self._search(self._query, self._offset - self._PAGE_SIZE))
        self.next = _button("下一页", lambda: self._search(self._query, self._offset + self._PAGE_SIZE))
        self.count = _label("共 0 条", role="muted")
        actions = _row(self.save, self.remove, self.export)
        for widget in (self.count, self.previous, self.next):
            actions.addWidget(widget)
        layout.addLayout(actions)
        self.feedback = _label(role="notice", wrap=True)
        layout.addWidget(self.feedback)

    def update_controls(self) -> None:
        ready = self.window.ready
        idle = ready and not self.window.jobs.busy("cache")
        for widget in (self.table, self.search_button, self.keyword):
            widget.setEnabled(idle)
        selected = idle and self.table.currentRow() >= 0
        self.save.setEnabled(selected)
        self.remove.setEnabled(selected)
        self.export.setEnabled(ready and not self.window.jobs.busy("cache-export"))
        self.previous.setEnabled(idle and self._offset > 0)
        self.next.setEnabled(idle and self._offset + self._PAGE_SIZE < self._total)

    def search(self) -> None:
        self._search(self.keyword.text().strip(), 0)

    def _search(self, keyword: str, offset: int, *, clear_feedback: bool = True) -> None:
        if not self.window.ready or self.window.jobs.busy("cache"):
            return
        api = self.window.api
        if clear_feedback:
            self.feedback.clear()

        def query() -> dict:
            params = {"keyword": keyword, "limit": self._PAGE_SIZE, "offset": offset}
            page = api.request("GET", "/admin/cache", params=params)
            if offset and offset >= page["total"]:
                params["offset"] = max(0, (page["total"] - 1) // self._PAGE_SIZE * self._PAGE_SIZE)
                page = api.request("GET", "/admin/cache", params=params)
            return page

        def received(page: dict) -> None:
            self._query = keyword
            self._offset, self._total = page["offset"], page["total"]
            items = page["items"]
            self.table.clearContents()
            self.table.setRowCount(len(items))
            for row, entry in enumerate(items):
                source = _cell(entry["source_text"])
                source.setData(Qt.ItemDataRole.UserRole, entry["id"])
                self.table.setItem(row, 0, source)
                self.table.setItem(row, 1, _cell(entry["translated_text"], editable=True))
                self.table.setItem(row, 2, _cell(_engine_name(entry["engine"])))
                self.table.setItem(row, 3, _cell(entry["hit_count"]))
            self.count.setText(f"{self._offset + 1}–{self._offset + len(items)} / {self._total} 条" if items else "共 0 条")

        self.window.run_job("cache", query, received, self._failed)

    def _save(self) -> None:
        row = self.table.currentRow()
        entry = self.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        translated = self.table.item(row, 1).text()
        api = self.window.api

        def saved(result: dict) -> None:
            self.table.setItem(row, 1, _cell(result["translated_text"], editable=True))
            self.feedback.setText("已保存译文。")

        self.window.run_job(
            "cache", lambda: api.request("PUT", f"/admin/cache/{entry}", body={"translated_text": translated}),
            saved, self._failed, write=True,
        )

    def _remove(self) -> None:
        entry = self.table.item(self.table.currentRow(), 0).data(Qt.ItemDataRole.UserRole)
        api = self.window.api

        def removed(_: None) -> None:
            self.feedback.setText("已删除缓存条目。")
            self._search(self._query, self._offset, clear_feedback=False)

        self.window.run_job("cache", lambda: api.request("DELETE", f"/admin/cache/{entry}"),
                            removed, self._failed, write=True)

    def _export(self) -> None:
        filename, _ = QFileDialog.getSaveFileName(self, "导出译文缓存", "translations.jsonl", "JSONL (*.jsonl)")
        if not filename:
            return
        path = Path(filename)
        if not path.suffix:
            path = path.with_suffix(".jsonl")
        api = self.window.api

        def export() -> None:
            content = api.request("POST", "/admin/cache/export", raw=True, read_timeout=None)
            temporary = None
            try:
                with NamedTemporaryFile(dir=path.parent, delete=False) as output:
                    temporary = Path(output.name)
                    output.write(content)
                temporary.replace(path)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)

        self.window.run_job("cache-export", export, lambda _: self.feedback.setText(f"已导出至 {path}。"),
                            self._failed, write=True)

    def _failed(self, error: Exception) -> None:
        self.feedback.setText(f"缓存操作失败。{_error_text(error)}")


class _LibraryPage(QTabWidget):
    def __init__(self, window: MainWindow) -> None:
        super().__init__()
        self.glossary = _GlossaryPage(window)
        self.cache = _CachePage(window)
        self.addTab(self.glossary, "术语 / 人名词库")
        self.addTab(self.cache, "译文缓存精修")
        self.currentChanged.connect(self._open_tab)

    def _open_tab(self, index: int) -> None:
        if self.widget(index) is self.cache:
            self.cache.search()


class _LogsPage(QWidget):
    _STATUSES = {
        "translated": ("已翻译", "#103a35", "#8af0d1"),
        "cached": ("命中缓存", "#203354", "#b5d1ff"),
        "fallback": ("回退原文", "#492d32", "#ffbaba"),
    }

    def __init__(self, window: MainWindow) -> None:
        super().__init__()
        self.window = window
        self._entries: list[dict] = []
        layout = QVBoxLayout(self)
        self.pause = QCheckBox("暂停刷新")
        self.refresh = _button("手动刷新", self.load)
        self.pause.toggled.connect(self._pause_changed)
        self.feedback = _label("每 2 秒刷新", role="muted", wrap=True)
        layout.addLayout(_row(self.pause, self.refresh, self.feedback))
        self.table = _table(["时间", "状态", "耗时 (ms)", "引擎", "原文", "译文", "错误信息"], (4, 5, 6))
        layout.addWidget(self.table, 1)

    def update_controls(self) -> None:
        self.pause.setEnabled(self.window.ready)
        self.refresh.setEnabled(self.window.ready and not self.window.jobs.busy("logs"))

    def _pause_changed(self, paused: bool) -> None:
        self.feedback.setText("已暂停自动刷新" if paused else "每 2 秒刷新")
        if not paused:
            self.load()

    def load(self, *, automatic: bool = False) -> None:
        if (automatic and self.pause.isChecked()) or not self.window.ready:
            return
        api = self.window.api

        def received(data: dict) -> None:
            if automatic and self.pause.isChecked():
                return
            self.feedback.setText("已暂停自动刷新" if self.pause.isChecked() else "每 2 秒刷新")
            if data["logs"] != self._entries:
                self._entries = data["logs"]
                self._render()

        self.window.run_job(
            "logs", lambda: api.request("GET", "/admin/logs", params={"limit": 200}), received,
            lambda error: self.feedback.setText(f"日志刷新失败。{_error_text(error)}"),
        )

    def _render(self) -> None:
        self.table.clearContents()
        self.table.setRowCount(len(self._entries))
        for row, log in enumerate(self._entries):
            timestamp = datetime.fromisoformat(log["timestamp"]).astimezone().strftime("%H:%M:%S")
            status, background, foreground = self._STATUSES[log["status"]]
            cells = (
                timestamp, status, f"{log['latency_ms']:.0f}", _engine_name(log["engine"]),
                log["source_text"], log["translated_text"], _message(log["error"] or log["error_code"] or ""),
            )
            for column, value in enumerate(cells):
                item = _cell(value)
                if column == 1:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    item.setBackground(QColor(background))
                    item.setForeground(QColor(foreground))
                self.table.setItem(row, column, item)


class MainWindow(QMainWindow):
    def __init__(self, runner: ServerRunner | None = None) -> None:
        super().__init__()
        self.runner = runner if runner is not None else ServerRunner()
        self.api: ApiClient | None = None
        self.config: dict = {}
        self.pending_port: int | None = None
        self.jobs = JobQueue(self)
        self._closing = False
        self._shutdown_started = False
        self._stopped = False

        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(load_app_icon())
        self.setAcceptDrops(True)
        self.setMinimumSize(780, 560)
        self.resize(1020, 760)
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(24, 18, 24, 18)
        layout.setSpacing(14)
        layout.addWidget(_label(APP_NAME, role="title"))
        self.service_status = _label("● 正在启动翻译服务…", role="service", wrap=True)
        self.service_status.setObjectName("serviceStatus")
        layout.addWidget(self.service_status)
        self.tabs = QTabWidget()
        self.game = _GamePage(self)
        self.providers = _ProviderPage(self)
        self.library = _LibraryPage(self)
        self.logs = _LogsPage(self)
        for title, page in (
            ("一键汉化", self.game), ("大模型设置", self.providers),
            ("词库与缓存", self.library), ("实时日志", self.logs),
        ):
            self.tabs.addTab(page, title)
        layout.addWidget(self.tabs, 1)
        self.timer = QTimer(self, interval=2000)
        self.timer.timeout.connect(self._tick)
        self.jobs.changed.connect(self._update_controls)
        self._update_controls()
        self.runner.start()
        self.jobs.submit("startup", self._connect, self._connected, self._startup_failed)

    @property
    def ready(self) -> bool:
        return self.api is not None and not self._closing and self.runner.is_alive

    def _connect(self) -> tuple[ApiClient, dict, Path | None]:
        try:
            api = ApiClient(self.runner.wait_ready())
            config = api.request("GET", "/admin/config")
        except Exception:
            self.runner.stop()
            raise
        try:
            recommended = next((path for path in asset_candidates(resolve_data_dir(self.runner.data_dir))
                                if path.is_dir()), None)
        except (OSError, ValueError):
            recommended = None
        return api, config, recommended

    def _connected(self, result: tuple[ApiClient, dict, Path | None]) -> None:
        if self._closing:
            return
        self.api, self.config, recommended = result
        self.game.init_config(self.config, recommended)
        self.providers.init_config(self.config)
        self.show_running()
        self.library.glossary.load()
        self.logs.load()
        self.timer.start()

    def _startup_failed(self, error: Exception) -> None:
        if not self._closing:
            self.service_status.setText(f"● 翻译服务启动失败。{_error_text(error)}")

    def _tick(self) -> None:
        if not self.runner.is_alive:
            self.timer.stop()
            self.service_status.setText("● 翻译服务已停止，请重新打开工具。")
            self._update_controls()
            return
        self.logs.load(automatic=True)

    def show_running(self) -> None:
        if not self.ready:
            return
        provider = self.config["active_provider"]
        model = self.config["providers"][provider]["model"].strip() or "未选择模型"
        text = f"● 翻译服务运行中 ({self.api.url}) · 当前后端: {provider} / {model}"
        if self.pending_port is not None:
            text += f" · 端口 {self.pending_port} 将在重启后生效"
        self.service_status.setText(text)

    def apply_config(self, config: dict) -> None:
        self.config = config
        self.game.set_recents(config["install_defaults"]["recent_games"])
        self.show_running()

    def refresh_recents(self) -> None:
        api = self.api
        self.run_job(
            "recents", lambda: api.request("GET", "/admin/config")["install_defaults"]["recent_games"],
            self.game.set_recents, lambda _: None,
        )

    def has_model(self, feedback: QLabel) -> bool:
        model = self.config["providers"][self.config["active_provider"]]["model"].strip()
        if not model:
            feedback.setText("请先到「大模型设置」选择模型，然后点击「保存并生效」。")
        return bool(model)

    def run_job(
        self, key: str, operation: Callable, success: Callable, failure: Callable, *, write: bool = False,
    ) -> None:
        if not self.ready:
            return

        def deliver(callback: Callable) -> Callable:
            def receive(value: object) -> None:
                if not self._closing:
                    callback(value)
            return receive

        self.jobs.submit(key, operation, deliver(success), deliver(failure), write=write)

    def _update_controls(self) -> None:
        self.tabs.setEnabled(self.ready)
        self.game.update_controls()
        self.providers.update_controls()
        self.library.glossary.update_controls()
        self.library.cache.update_controls()
        self.logs.update_controls()
        if self._closing:
            self._advance_close()

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self.game.path.isEnabled() and any(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        if self.game.path.isEnabled():
            for url in event.mimeData().urls():
                if url.isLocalFile():
                    self.tabs.setCurrentIndex(0)
                    self.game.detect_path(url.toLocalFile())
                    event.acceptProposedAction()
                    return

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._stopped and not self.jobs.active:
            event.accept()
            return
        event.ignore()
        if not self._closing:
            self._closing = True
            self.timer.stop()
            self._update_controls()

    def _advance_close(self) -> None:
        if self._stopped:
            if not self.jobs.active:
                QTimer.singleShot(0, self.close)
        elif self.jobs.has_writes:
            self.service_status.setText("● 正在等待当前写入操作完成…")
        elif not self._shutdown_started:
            self._shutdown_started = True
            self.service_status.setText("● 正在关闭翻译服务…")
            self.jobs.submit("shutdown", self.runner.stop, self._shutdown_done, self._startup_failed)

    def _shutdown_done(self, _: None) -> None:
        self._stopped = True
