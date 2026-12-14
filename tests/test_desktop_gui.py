from __future__ import annotations

import json
import os
import socket
from collections.abc import Callable, Iterator
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from urllib.parse import urlsplit

import httpx
import pytest
from PySide6.QtCore import QMimeData, QPointF, Qt, QTimer, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import QApplication, QFileDialog, QLineEdit, QMessageBox

from local_llm_translator import cli
from local_llm_translator.api import app as gateway
from local_llm_translator.config import ConfigStore
from local_llm_translator.desktop import app as desktop_app
from local_llm_translator.desktop import main_window
from local_llm_translator.desktop.main_window import MainWindow
from local_llm_translator.desktop.server_runner import ServerRunner
from local_llm_translator.providers import local_runtime

from test_unity_installer import INI, make_game, make_pack, put


@pytest.fixture(scope="module")
def qt_app() -> Iterator[QApplication]:
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("QT_QPA_PLATFORM", "offscreen")
        app = desktop_app.create_application()
        yield app


def wait_for(check: Callable[[], bool], *, timeout: float = 8) -> None:
    deadline = monotonic() + timeout
    while not check():
        QApplication.processEvents()
        if monotonic() >= deadline:
            assert check(), "Qt 界面未在预期时间内更新"
        sleep(0.01)


@pytest.fixture
def fake_model() -> tuple[httpx.MockTransport, list[httpx.Request]]:
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        path = request.url.path
        if path == "/api/tags":
            return httpx.Response(200, json={"models": [{"model": "test-ollama"}]})
        if path == "/api/show":
            return httpx.Response(200, json={"template": "{{ .Messages }}"})
        if path == "/v1/models":
            if request.headers.get("Authorization") == "Bearer invalid":
                return httpx.Response(401)
            return httpx.Response(200, json={"data": [{"id": "test-compatible"}, {"id": "another-model"}]})
        assert path in {"/api/chat", "/v1/chat/completions"}
        body = json.loads(request.content)
        if path == "/api/chat" and not body["messages"]:
            return httpx.Response(200, json={"done": True, "done_reason": "load"})
        items = json.loads(body["messages"][-1]["content"])["items"]
        if any(item["text"] == "Force fallback" for item in items):
            return httpx.Response(403)
        result = {"items": [{"id": item["id"], "text": f"译文 {item['text']}"} for item in items]}
        message = {"content": json.dumps(result)}
        response = {"message": message} if path == "/api/chat" else {"choices": [{"message": message}]}
        return httpx.Response(200, json=response)

    return httpx.MockTransport(handle), requests


@pytest.fixture
def console(
    qt_app: QApplication, data_dir: Path, fake_model: tuple[httpx.MockTransport, list[httpx.Request]],
) -> Iterator[MainWindow]:
    runner = ServerRunner(data_dir / "hub", port=0, transport=fake_model[0])
    window = MainWindow(runner)
    window.show()
    try:
        wait_for(lambda: not window.jobs.busy("startup"))
        assert window.ready, window.service_status.text()
        wait_for(lambda: not window.jobs.active)
        yield window
    finally:
        window.close()
        wait_for(lambda: not window.isVisible())
        window.jobs.wait()
        assert not runner.is_alive


def configure_ollama(window: MainWindow) -> None:
    window.tabs.setCurrentIndex(1)
    window.providers.model.setEditText("test-ollama")
    window.providers.save.click()
    wait_for(lambda: not window.jobs.busy("config"))
    assert "ollama / test-ollama" in window.service_status.text()
    window.tabs.setCurrentIndex(0)


def drop_game(window: MainWindow, path: Path) -> None:
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(path))])
    buttons = Qt.MouseButton.LeftButton
    modifiers = Qt.KeyboardModifier.NoModifier
    enter = QDragEnterEvent(QPointF(30, 30), Qt.DropAction.CopyAction, mime, buttons, modifiers)
    QApplication.sendEvent(window, enter)
    assert enter.isAccepted()
    drop = QDropEvent(QPointF(30, 30), Qt.DropAction.CopyAction, mime, buttons, modifiers)
    QApplication.sendEvent(window, drop)
    assert drop.isAccepted()
    wait_for(lambda: not window.jobs.busy("game"))


def test_desktop_gateway_starts_and_closes_without_leaking_port(console: MainWindow, data_dir: Path) -> None:
    assert [console.tabs.tabText(index) for index in range(console.tabs.count())] == [
        "一键汉化", "大模型设置", "词库与缓存", "实时日志",
    ]
    assert console.acceptDrops() and console.timer.interval() == 2000
    assert "翻译服务运行中" in console.service_status.text()
    assert console.api.url in console.service_status.text()
    assert "ollama / 未选择模型" in console.service_status.text()
    address = urlsplit(console.api.url)
    with httpx.Client(trust_env=False) as client:
        assert client.get(console.api.url + "/healthz").json()["status"] == "ok"

    console.close()
    wait_for(lambda: not console.isVisible())
    assert not console.runner.is_alive
    with socket.socket() as listener:
        listener.bind((address.hostname, address.port))
    database = data_dir / "hub/cache.db"
    database.rename(database.with_suffix(".closed"))


def test_desktop_gateway_reports_occupied_port(qt_app: QApplication, data_dir: Path) -> None:
    with socket.socket() as collision:
        collision.bind(("127.0.0.1", 0))
        collision.listen()
        runner = ServerRunner(data_dir / "hub", port=collision.getsockname()[1])
        window = MainWindow(runner)
        window.show()
        try:
            wait_for(lambda: not window.jobs.active)
            assert "端口" in window.service_status.text() and "已被占用" in window.service_status.text()
            assert not window.tabs.isEnabled()
        finally:
            window.close()
            wait_for(lambda: not window.isVisible())
            assert not runner.is_alive


def test_desktop_cli_passes_gateway_options(monkeypatch: pytest.MonkeyPatch, data_dir: Path) -> None:
    supplied = {}

    def run(**kwargs: object) -> int:
        supplied.update(kwargs)
        return 0

    monkeypatch.setattr(desktop_app, "run", run)
    assert cli.main(["gui", "--data-dir", str(data_dir), "--host", "127.0.0.1", "--port", "0"]) == 0
    assert supplied == {"data_dir": data_dir, "host": "127.0.0.1", "port": 0}


def test_desktop_discovers_and_tests_unsaved_provider_then_saves(
    console: MainWindow, fake_model: tuple[httpx.MockTransport, list[httpx.Request]], data_dir: Path,
) -> None:
    console.tabs.setCurrentIndex(1)
    page = console.providers
    page.refresh.click()
    wait_for(lambda: not console.jobs.busy("provider"))
    assert page.model.currentText() == "test-ollama"
    assert fake_model[1][-1].url.path == "/api/tags"

    page.provider.setCurrentIndex(page.provider.findData("openai_local"))
    page.url.setText("http://127.0.0.1:8080/v1")
    page.key.setText("invalid")
    assert page.key.echoMode() == QLineEdit.EchoMode.Password
    page.show_key.click()
    assert page.key.echoMode() == QLineEdit.EchoMode.Normal
    page.show_key.click()
    page.test.click()
    wait_for(lambda: not console.jobs.busy("provider"))
    assert "连接失败" in page.feedback.text() and "请核对 API Key" in page.feedback.text()
    page.key.setText("local-key")
    page.test.click()
    wait_for(lambda: not console.jobs.busy("provider"))
    assert all(text in page.feedback.text() for text in ("连接成功", "ms", "2 个模型"))
    assert fake_model[1][-1].url.port == 8080
    assert fake_model[1][-1].headers["Authorization"] == "Bearer local-key"
    assert [page.model.itemText(index) for index in range(page.model.count())] == ["test-compatible", "another-model"]
    assert ConfigStore(data_dir / "hub").get().providers["openai_local"].base_url.endswith(":1234/v1")
    page.refresh.click()
    wait_for(lambda: not console.jobs.busy("provider"))
    assert "找到 2 个模型" in page.feedback.text()

    original_url = console.api.url
    page.model.setCurrentIndex(1)
    page.port.setValue(18765)
    page.save.click()
    wait_for(lambda: not console.jobs.busy("config"))
    assert "重新打开工具" in page.feedback.text()
    assert "openai_local / another-model" in console.service_status.text()
    assert original_url in console.service_status.text()
    assert console.api.request("GET", "/healthz")["active_provider"] == "openai_local"
    saved = ConfigStore(data_dir / "hub").get()
    assert saved.server.port == 18765
    assert saved.providers["openai_local"].model == "another-model"


@pytest.mark.parametrize(("runtime", "expected"), [("mono", "Mono"), ("il2cpp", "IL2CPP")])
def test_desktop_detects_installs_and_restores_unity(
    console: MainWindow, data_dir: Path, monkeypatch: pytest.MonkeyPatch, runtime: str, expected: str,
) -> None:
    game = make_game(data_dir / "Unity Game", runtime=runtime)
    pack = make_pack(data_dir / "Unity Assets", runtime=runtime, marker=b"CustomTranslateV2")
    drop_game(console, game / "Title.exe")
    page = console.game
    detail = " · 需部署 BepInEx" if runtime == "mono" else ""
    assert page.engine.text() == f"Unity {expected} (64位){detail}"
    assert page.unity_box.isVisible() and not page.renpy_box.isVisible()
    assert page.install_status.text() == "未安装"
    page.assets.setText(str(pack))
    page.assets.returnPressed.emit()
    wait_for(lambda: not console.jobs.busy("config"))
    assert ConfigStore(data_dir / "hub").get().unity_assets.unity_asset_source_dir == pack
    page.font_override.setChecked(runtime == "mono")

    launched = []
    monkeypatch.setattr(os, "startfile", lambda path, *, cwd: launched.append((Path(path), Path(cwd))))
    page.launch.click()
    assert "大模型设置" in page.feedback.text() and not launched
    configure_ollama(console)
    page.install.click()
    wait_for(lambda: not console.jobs.active)
    assert "已安装，共" in page.install_status.text()
    assert "安装成功" in page.feedback.text()
    ini = (game / INI).read_text(encoding="utf-8")
    assert f"{console.api.url}/xunity/{page.profile.text()}/v2" in ini
    if runtime == "il2cpp":
        assert "OverrideFont=\n" in ini and not (game / "NotoSansSC-UI.ttf").exists()
    assert page.recent.findData(str(game)) >= 0
    page.launch.click()
    wait_for(lambda: not console.jobs.busy("game"))
    assert launched == [(game / "Title.exe", game)]

    conflicts = []
    if runtime == "mono":
        (game / INI).write_text("modified after install")
        page.rollback.click()

        def accept_conflict() -> None:
            dialog = QApplication.activeModalWidget()
            if isinstance(dialog, QMessageBox):
                conflicts.append(dialog.detailedText())
                dialog.button(QMessageBox.StandardButton.Yes).click()
                timer.stop()

        # The dialog has its own nested event loop.
        timer = QTimer(interval=20)
        timer.timeout.connect(accept_conflict)
        timer.start()
    else:
        page.rollback.click()
    wait_for(lambda: not console.jobs.busy("game"))
    if runtime == "mono":
        assert conflicts and INI in conflicts[0]
    assert "还原完成" in page.feedback.text()
    assert page.install_status.text() == "未安装" and not (game / INI).exists()


def test_desktop_reipatcher_installs_and_restores_without_resources(console, data_dir) -> None:
    game = make_game(data_dir / "Unity Game")
    original = b"[Behaviour]\nOverrideFontTextMeshPro=GameFont\n[Service]\nEndpoint=Previous\n"
    ini = put(game, "AutoTranslator/Config.ini", original)
    put(game, "Title_Data/Managed/XUnity.AutoTranslator.Plugin.Core.dll", b"core")
    put(game, "Title_Data/Managed/Translators/CustomTranslate.dll", b"CustomTranslateV2")
    drop_game(console, game)
    page = console.game
    assert "ReiPatcher/XUnity（直连配置）" in page.engine.text()
    assert "保留原有字体" in page.asset_note.text() and not page.assets.text()
    assert page.install.isEnabled()
    page.install.click()
    wait_for(lambda: not console.jobs.active)
    assert "安装成功" in page.feedback.text()
    installed = ini.read_text(encoding="utf-8")
    assert "OverrideFontTextMeshPro=GameFont" in installed
    assert f"{console.api.url}/xunity/{page.profile.text()}/v2" in installed
    assert not (game / "BepInEx").exists() and not (game / "winhttp.dll").exists()
    page.rollback.click()
    wait_for(lambda: not console.jobs.active)
    assert "还原完成" in page.feedback.text() and ini.read_bytes() == original
    assert not (game / ".llgt_manifest.json").exists()


def test_desktop_prefills_compatible_recommended_assets(console, data_dir, monkeypatch) -> None:
    monkeypatch.delenv("LLGT_UNITY_ASSET_DIR", raising=False)
    game = make_game(data_dir / "Unity Game")
    make_pack(data_dir / "hub/assets", architecture="x86")
    recommended = make_pack(data_dir / "hub/trans", marker=b"CustomTranslateV2")
    drop_game(console, game)
    page = console.game
    assert page.assets.text() == str(recommended)
    page.install.click()
    wait_for(lambda: not console.jobs.active)
    assert "安装成功" in page.feedback.text() and (game / INI).is_file()


def test_desktop_saves_prompt_mode_and_warms_up_current_draft(console, fake_model, data_dir) -> None:
    console.tabs.setCurrentIndex(1)
    page = console.providers
    assert page.prompt_mode.currentData() == "auto"
    assert page.keep_alive.text() == "15m" and not page.num_gpu.text()
    page.model.setEditText("draft-local-model")
    page.prompt_mode.setCurrentIndex(page.prompt_mode.findData("plain_text"))
    page.keep_alive.setText("45m")
    page.num_gpu.setText("0")
    page.timeout.setText("300")
    page.warmup.click()
    wait_for(lambda: not console.jobs.busy("provider"))
    assert "预热成功" in page.feedback.text() and "ms" in page.feedback.text()
    warmup = json.loads(fake_model[1][-1].content)
    assert warmup["messages"] == [] and warmup["model"] == "draft-local-model"
    assert warmup["keep_alive"] == "45m" and warmup["options"] == {"num_gpu": 0}
    assert not ConfigStore(data_dir / "hub").get().providers["ollama"].model
    page.save.click()
    wait_for(lambda: not console.jobs.busy("config"))
    saved = ConfigStore(data_dir / "hub").get().providers["ollama"]
    assert (saved.prompt_mode, saved.keep_alive, saved.num_gpu, saved.timeout_sec) == ("plain_text", "45m", 0, 300)


def test_desktop_offers_to_start_local_ollama_after_connection_failure(console, fake_model, data_dir, monkeypatch):
    console.tabs.setCurrentIndex(1)
    executable = data_dir / "ollama.exe"
    started = []
    original_handler = fake_model[0].handler

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.port == 11435 and not started:
            raise httpx.ConnectError("unavailable", request=request)
        return original_handler(request)

    def launch(path: Path, address: str):
        started.append((path, address))
        return SimpleNamespace(poll=lambda: None)

    monkeypatch.setattr(fake_model[0], "handler", handler)
    monkeypatch.setattr(main_window, "find_ollama", lambda: executable)
    monkeypatch.setattr(local_runtime, "find_ollama", lambda: executable)
    monkeypatch.setattr(local_runtime, "_launch", launch)
    page = console.providers
    page.url.setText("http://127.0.0.1:11435")
    page.test.click()
    wait_for(lambda: not console.jobs.busy("provider"))
    assert page.start_local.isVisible() and "连接失败" in page.feedback.text()
    page.start_local.click()
    wait_for(lambda: not console.jobs.busy("provider"))
    assert started == [(executable, "127.0.0.1:11435")]
    assert "已启动并就绪" in page.feedback.text() and not page.start_local.isVisible()


def test_desktop_detects_installs_batches_and_restores_renpy(
    console: MainWindow, renpy_game: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = console.game
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(renpy_game))
    page.folder.click()
    wait_for(lambda: not console.jobs.busy("game"))
    assert page.engine.text() == "Ren'Py 8 (Python 3)"
    assert page.renpy_box.isVisible() and not page.unity_box.isVisible()
    assert page.wait_ms.value() == 800
    page.wait_ms.setValue(1200)
    configure_ollama(console)
    page.install.click()
    wait_for(lambda: not console.jobs.active)
    hook = renpy_game / "game/zzz_llgt_local_translator.rpy"
    assert hook.is_file() and "已安装" in page.install_status.text()
    assert console.api.url in hook.read_text(encoding="utf-8")

    script = renpy_game / "game/tl/chinese/strings.rpy"
    script.parent.mkdir(parents=True)
    original = 'translate chinese strings:\n\n    old "Offline text"\n    new ""\n'
    script.write_text(original, encoding="utf-8")
    page.batch.click()
    wait_for(lambda: not console.jobs.busy("game"))
    assert "翻译 1 条" in page.feedback.text()
    assert 'new "译文 Offline text"' in script.read_text(encoding="utf-8")
    page.rollback.click()
    wait_for(lambda: not console.jobs.busy("game"))
    assert not hook.exists() and script.read_text(encoding="utf-8") == original
    assert page.install_status.text() == "未安装"


def test_desktop_glossary_edits_global_and_game_scopes(console: MainWindow, renpy_game: Path) -> None:
    drop_game(console, renpy_game)
    console.tabs.setCurrentIndex(2)
    page = console.library.glossary
    page.add.click()
    page.table.item(0, 0).setText("Hero")
    page.table.item(0, 1).setText("英雄")
    page.table.item(0, 2).setText("称号")
    page.table.item(0, 3).setCheckState(Qt.CheckState.Checked)
    page.save.click()
    wait_for(lambda: not console.jobs.busy("glossary"))
    assert "已保存 1 条" in page.feedback.text()
    page.table.item(0, 1).setText("勇者")
    page.scope.setCurrentIndex(1)
    page.add.click()
    page.table.item(0, 0).setText("Hero")
    page.table.item(0, 1).setText("主人公")
    page.save.click()
    wait_for(lambda: not console.jobs.busy("glossary"))
    page.scope.setCurrentIndex(0)
    assert page.table.item(0, 1).text() == "勇者"
    page.save.click()
    wait_for(lambda: not console.jobs.busy("glossary"))
    saved = console.api.request("GET", "/admin/glossary")
    assert saved["global"] == [{"source": "Hero", "target": "勇者", "note": "称号", "locked": True}]
    assert saved["profiles"][console.game.profile.text()][0]["target"] == "主人公"
    page.table.selectRow(0)
    page.remove.click()
    page.save.click()
    wait_for(lambda: not console.jobs.busy("glossary"))
    assert console.api.request("GET", "/admin/glossary")["global"] == []


def test_desktop_edits_exports_and_deletes_cache_and_renders_live_logs(
    console: MainWindow, data_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure_ollama(console)

    def translate(text: str) -> str:
        result = console.api.request("POST", "/v1/translate", body={
            "profile": "logs-test", "from": "en", "to": "zh-CN", "items": [{"id": "message", "text": text}],
        })
        return result["items"][0]["status"]

    console.tabs.setCurrentIndex(3)
    assert translate("Original text") == "translated"
    wait_for(lambda: console.logs.table.rowCount() == 1)
    console.logs.pause.click()
    assert translate("Original text") == "cached"
    assert translate("Force fallback") == "fallback"
    assert console.logs.table.rowCount() == 1
    console.logs.refresh.click()
    wait_for(lambda: not console.jobs.busy("logs"))
    table = console.logs.table
    assert table.rowCount() == 3
    assert [table.item(index, 1).text() for index in range(3)] == ["回退原文", "命中缓存", "已翻译"]
    assert table.item(0, 1).background().color() != table.item(2, 1).background().color()
    assert table.item(0, 6).text()

    console.tabs.setCurrentIndex(2)
    console.library.setCurrentIndex(1)
    wait_for(lambda: not console.jobs.busy("cache"))
    page = console.library.cache
    page.keyword.setText("Original")
    page.search_button.click()
    wait_for(lambda: not console.jobs.busy("cache"))
    assert page.table.rowCount() == 1 and page.table.item(0, 3).text() == "1"
    page.table.selectRow(0)
    page.table.item(0, 1).setText("人工校订")
    page.save.click()
    wait_for(lambda: not console.jobs.busy("cache"))
    assert console.api.request("GET", "/admin/cache", params={"keyword": "人工校订"})["total"] == 1

    output = data_dir / "export.jsonl"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(output), "JSONL"))
    page.export.click()
    wait_for(lambda: not console.jobs.busy("cache-export"))
    assert json.loads(output.read_bytes())["translated_text"] == "人工校订"
    page.remove.click()
    wait_for(lambda: not console.jobs.busy("cache"))
    assert page.table.rowCount() == 0


def test_desktop_close_waits_for_install_to_finish(
    console: MainWindow, renpy_game: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered = Event()
    release = Event()
    original = gateway.install_game

    def blocking_install(*args: object, **kwargs: object) -> object:
        entered.set()
        assert release.wait(8)
        return original(*args, **kwargs)

    monkeypatch.setattr(gateway, "install_game", blocking_install)
    drop_game(console, renpy_game)
    console.game.install.click()
    try:
        wait_for(entered.is_set)
        console.close()
        assert console.isVisible() and console.runner.is_alive
        assert "等待当前写入操作完成" in console.service_status.text()
    finally:
        release.set()
    wait_for(lambda: not console.isVisible())
    assert (renpy_game / "game/zzz_llgt_local_translator.rpy").exists()
    assert not console.runner.is_alive
