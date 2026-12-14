import asyncio
import atexit
import json
import socket
import sys
import threading
import time
from contextlib import contextmanager
from copy import copy
from pathlib import Path
from queue import Empty, Queue
from textwrap import dedent
from types import ModuleType, SimpleNamespace

import httpx
import pytest
import uvicorn

from local_llm_translator.api.app import create_app
from local_llm_translator.cli import main
from local_llm_translator.config import AppConfig, ConfigStore
from local_llm_translator.installer import install_game
from local_llm_translator.installer.manifest import rollback
from local_llm_translator.installer.renpy import SCRIPT_NAME

from test_api import answer, api_client, prompt


def until(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("Timed out waiting for test event")
        time.sleep(0.01)


@pytest.fixture
def renpy_store_collections():
    # The .rpy interpreter shadows these names in the store, while engine
    # callbacks and scene data can be native lists and dicts.
    return {
        "list": type("RevertableList", (list,), {}),
        "dict": type("RevertableDict", (dict,), {}),
    }


@contextmanager
def running_gateway(data_dir, handler):
    store = ConfigStore(data_dir)
    config = store.get()
    config.providers["ollama"].model = "test-gateway"
    config.providers["ollama"].timeout_sec = 5
    config.providers["ollama"].prompt_mode = "json_batch"
    store.save(config)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        app = create_app(config_store=store, transport=httpx.MockTransport(handler), gateway_port=port)
        received = []

        @app.middleware("http")
        async def record_http(request, call_next):
            if request.url.path == "/v1/translate":
                received.append(await request.json())
            return await call_next(request)

        server = uvicorn.Server(uvicorn.Config(app, ws="none", log_config=None, access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            until(lambda: server.started)
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
                yield client, received
        finally:
            server.should_exit = True
            thread.join(8)
            assert not thread.is_alive()


@contextmanager
def embedded_game(monkeypatch, script: Path, *, legacy=False, recursive_previous=False):
    with monkeypatch.context() as patch:
        config = SimpleNamespace(
            gamedir=str(script.parent), start_interact_callbacks=[], interact_callbacks=[],
            periodic_callbacks=[], skipping=None, allow_skipping=True,
            say_menu_text_filter=lambda text: text.removeprefix("say:"),
        )
        if not legacy:
            config.say_menu_text_filters = [lambda text: text.removeprefix("say:")]
        config.replace_text = (
            (lambda text: config.replace_text(text.removeprefix("ui:"))) if recursive_previous
            else (lambda text: text.removeprefix("ui:"))
        )
        callbacks = Queue()
        redraws = []
        restarts = []

        class Text:
            def __init__(self, source):
                self.source = source
                self.dirty = True
                self.value = None

            def update(self):
                self.value = config.replace_text(self.source)
                self.dirty = False

            def render(self):
                if self.dirty:
                    self.update()
                return self.value

        class FontGroup:
            def __init__(self):
                self.ranges = []

            def add(self, *entry):
                self.ranges.append(entry)
                return self

        class SayBehavior:
            def event(self, ev):
                if ev.type == "timeout" and ev.due and not ev.modal and config.skipping and store._skipping:
                    return True

        class MultiBox:
            def __init__(self, texts, events=()):
                self.texts = texts
                self.events = events
                self.cached = {}

            def event(self, ev):
                for callback in self.events:
                    result = callback(ev)
                    if result is not None:
                        return result

            def draw(self):
                for text in self.texts:
                    if text not in self.cached or text in redraws:
                        self.cached[text] = text.render()
                redraws.clear()
                return [self.cached[text] for text in self.texts]

        class Interface:
            def draw_screen(self, root_widget):
                return root_widget.draw()

            def interact_core(self, root, events):
                for callback in config.interact_callbacks:
                    callback()
                return events(root)

        engine = ModuleType("renpy")
        engine.text = SimpleNamespace(text=SimpleNamespace(Text=Text))
        engine.config = config
        engine.display = SimpleNamespace(
            core=SimpleNamespace(Interface=Interface, TIMEEVENT="timeout"),
            layout=SimpleNamespace(MultiBox=MultiBox),
            behavior=SimpleNamespace(SayBehavior=SayBehavior),
            predict=SimpleNamespace(predicting=False),
        )
        context = SimpleNamespace(info=SimpleNamespace(_current_interact_type="say"))
        engine.game = SimpleNamespace(context=lambda: context, interface=Interface())
        engine.get_translation_identifier = lambda: "story_scene_1"
        engine.restart_interaction = lambda: restarts.append(threading.current_thread())
        engine.redraw = lambda displayable, delay: redraws.append(displayable)
        if not legacy:
            engine.invoke_in_main_thread = callbacks.put
        store = ModuleType("store")
        store.config = config
        store._skipping = True
        engine.store = store
        store.style = SimpleNamespace(default=SimpleNamespace(font="original.ttf"))
        store.gui = SimpleNamespace(text_font="gui.ttf", name_text_font="name.ttf")
        font_module = ModuleType("renpy.text.font")
        font_module.FontGroup = FontGroup
        patch.setitem(sys.modules, "renpy", engine)
        patch.setitem(sys.modules, "store", store)
        patch.setitem(sys.modules, "renpy.text.font", font_module)
        raw = script.read_text(encoding="utf-8")
        declaration = "init 999 python in llgt_local_translator:\n"
        assert declaration in raw
        scope = {}
        exec(compile(dedent(raw.split(declaration, 1)[1]), script.name, "exec"), scope)
        translator = scope["translator"]
        try:
            yield SimpleNamespace(
                translator=translator, config=config, callbacks=callbacks, redraws=redraws, restarts=restarts,
                Text=Text, style=store.style, gui=store.gui, settings=scope["settings"],
                interface=engine.game.interface, MultiBox=MultiBox, SayBehavior=SayBehavior, store=store,
                context=context, predict=engine.display.predict,
            )
        finally:
            atexit.unregister(translator.close)
            translator.close()
            if translator.worker is not None:
                translator.worker.join(5)
                assert not translator.worker.is_alive()


def test_installed_rpy_hybrid_and_async_against_real_http_gateway(data_dir, renpy_game, monkeypatch) -> None:
    arrived = threading.Event()
    release = threading.Event()

    async def handler(request):
        items = prompt(request)["items"]
        if items[0]["text"] == "Slow UI":
            arrived.set()
            assert await asyncio.to_thread(release.wait, 5)
        return answer([{"id": item["id"], "text": "\u4e2d\u6587 " + item["text"]} for item in items])

    with running_gateway(data_dir, handler) as (gateway, received):
        reply = gateway.post("/admin/games/install", json={
            "path": str(renpy_game / "Story.exe"), "source_lang": "en", "profile": "story",
            "renpy_hybrid_wait_ms": 800,
        })
        assert reply.status_code == 200, reply.text
        assert reply.json()["profile_id"] == "story"
        script = renpy_game / "game" / SCRIPT_NAME
        try:
            with embedded_game(monkeypatch, script, recursive_previous=True) as runtime:
                filters = runtime.config.say_menu_text_filters
                filtered = filters[1](filters[0]("say:Quick dialogue"))
                assert filtered == "\u4e2d\u6587 Quick dialogue"
                assert runtime.config.replace_text(filtered) == filtered
                assert received[0]["profile"] == "story"
                assert received[0]["from"] == "en" and received[0]["to"] == "zh-CN"
                assert received[0]["engine"] == "renpy" and received[0]["session_id"]
                assert received[0]["scene"] == "story_scene_1"
                assert received[0]["items"] == [{"id": "0", "text": "Quick dialogue"}]

                # A reused Text object needs invalidation as well as an interaction restart.
                runtime.translator.wait_left = 0.05
                visible = runtime.Text("ui:Slow UI")
                start = time.monotonic()
                assert visible.render() == "Slow UI"
                assert time.monotonic() - start < 1
                assert arrived.wait(5)
                assert runtime.Text("ui:Slow UI").render() == "Slow UI"
                release.set()
                runtime.callbacks.get(timeout=5)()
                assert runtime.restarts == [threading.current_thread()]
                assert visible in runtime.redraws
                assert visible.render() == "\u4e2d\u6587 Slow UI"
                assert [body["items"][0]["text"] for body in received] == ["Quick dialogue", "Slow UI"]
        finally:
            release.set()
    cache = renpy_game / "game/llgt_cache_story.json"
    assert json.loads(cache.read_bytes())["translations"]["Slow UI"] == "\u4e2d\u6587 Slow UI"
    assert not cache.with_suffix(".json.tmp").exists()
    with embedded_game(monkeypatch, script) as restarted:
        assert restarted.config.replace_text("ui:Slow UI") == "\u4e2d\u6587 Slow UI"
        assert restarted.translator.worker is None
    compiled = script.with_suffix(".rpyc")
    compiled.write_bytes(b"simulated Ren'Py bytecode")
    assert rollback(renpy_game).removed == 3
    assert not script.exists() and not cache.exists() and not compiled.exists()


def test_legacy_callbacks_cooldown_and_font_fallback(data_dir, renpy_game, monkeypatch) -> None:
    assets = data_dir / "fonts"
    assets.mkdir()
    (assets / "NotoSansSC-UI.ttf").write_bytes(b"\0\1\0\0test font")
    (assets / "NotoSansSC-OFL.txt").write_bytes(b"SIL Open Font License")
    # Bind a socket without listening so the connection fails without contacting any other server.
    with socket.socket() as unavailable:
        unavailable.bind(("127.0.0.1", 0))
        summary = install_game(
            renpy_game, AppConfig(), asset_source_dir=assets, gateway_port=unavailable.getsockname()[1],
            renpy_hybrid_wait_ms=20,
        )
        script = renpy_game / "game" / SCRIPT_NAME
        with embedded_game(monkeypatch, script, legacy=True) as runtime:
            assert runtime.settings["override_font"] is True
            assert runtime.style.default.font.ranges[0][0] == "fonts/llgt_NotoSansSC.ttf"
            assert runtime.style.default.font.ranges[-1][0] == "original.ttf"
            assert runtime.gui.text_font.ranges[-1][0] == "gui.ttf"
            assert runtime.config.say_menu_text_filter("say:Offline") == "Offline"
            until(lambda: runtime.translator.cooldown_until > 0)
            assert runtime.config.replace_text("ui:Short-circuited") == "Short-circuited"
            assert "Short-circuited" not in runtime.translator.pending
            assert not runtime.restarts
            with pytest.raises(Empty):
                runtime.callbacks.get_nowait()
        assert summary.files == 6
    rollback(renpy_game)
    assert not (renpy_game / "game/fonts").exists()


@pytest.mark.asyncio
async def test_game_admin_routes_status_and_safe_rollback(data_dir, renpy_game) -> None:
    async with api_client(data_dir, lambda _: pytest.fail("No inference expected")) as client:
        path = {"path": str(renpy_game)}
        status = await client.post("/admin/games/detect", json=path)
        assert status.json()["installation_status"] == "not_installed"
        assert (await client.post("/admin/games/install", json={**path, "profile": "path/escape"})).status_code == 422
        assert (await client.post("/admin/games/install", json={**path, "profile": "title"})).status_code == 200
        assert (await client.get("/admin/config")).json()["install_defaults"]["recent_games"] == [str(renpy_game)]
        status = (await client.post("/admin/games/detect", json=path)).json()
        assert status["installation_status"] == "installed" and status["profile_id"] == "title"
        (renpy_game / "game" / SCRIPT_NAME).write_text("edited", encoding="utf-8")
        response = await client.post("/admin/games/rollback", json=path)
        assert response.status_code == 409
        assert response.json()["detail"]["files"] == [f"game/{SCRIPT_NAME}"]
        response = await client.post("/admin/games/rollback", json={**path, "force": True})
        assert response.json()["removed"] == 1


def test_cli_install_rollback_honors_configuration(data_dir, renpy_game, capsys) -> None:
    options = ["--data-dir", str(data_dir)]
    assert main([
        "install", str(renpy_game), *options, "--profile", "cli", "--port", "9001",
        "--renpy-hybrid-wait-ms", "0", "--no-override-font",
    ]) == 0
    assert json.loads(capsys.readouterr().out)["profile_id"] == "cli"
    raw = (renpy_game / "game" / SCRIPT_NAME).read_text(encoding="utf-8")
    assert "http://127.0.0.1:9001/v1/translate" in raw
    assert '"hybrid_wait_ms":0' in raw and '"override_font":false' in raw
    assert main(["rollback", str(renpy_game), *options]) == 0
    assert json.loads(capsys.readouterr().out)["removed"] == 1


def test_strict_renpy_defaultstore_config_and_immutable_text(monkeypatch, renpy_game) -> None:
    """Reproduces Ren'Py defaultstore.py raising plain Exception (not AttributeError) for unknown config keys."""

    class StrictConfig:
        def __init__(self, gamedir: str) -> None:
            object.__setattr__(self, "_data", {
                "gamedir": gamedir,
                "say_menu_text_filter": None,
                "replace_text": None,
                "interact_callbacks": [],
            })

        def __getattr__(self, name: str):
            data = object.__getattribute__(self, "_data")
            if name in data:
                return data[name]
            raise Exception(f"config.{name} is not a known configuration variable.")

        def __setattr__(self, name: str, value) -> None:
            data = object.__getattribute__(self, "_data")
            if name not in data:
                raise Exception(f"config.{name} is not a known configuration variable.")
            data[name] = value

    install_game(renpy_game, AppConfig(), profile="strict_rp", override_font=False)
    script = renpy_game / "game" / SCRIPT_NAME
    lines = script.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("init 999 python"))
    body = dedent("\n".join(lines[start + 1:]))

    strict_cfg = StrictConfig(str(script.parent))
    engine = ModuleType("renpy")
    # Simulate an immutable built-in/Cython Text type that rejects setattr(cls, "update", ...)
    engine.text = SimpleNamespace(text=SimpleNamespace(Text=int))
    engine.get_filename_line = lambda: ("script.rpy", 1)
    engine.predicting = lambda: False
    engine.invoke_in_main_thread = lambda fn: fn()
    engine.restart_interaction = lambda: None
    store = ModuleType("store")
    store.config = strict_cfg

    with monkeypatch.context() as patch:
        patch.setitem(sys.modules, "renpy", engine)
        patch.setitem(sys.modules, "store", store)
        patch.setattr(atexit, "register", lambda fn: fn)
        namespace: dict = {}
        exec(compile(body, str(script), "exec"), namespace)
        try:
            assert callable(strict_cfg.say_menu_text_filter)
            assert callable(strict_cfg.replace_text)
            assert len(strict_cfg.interact_callbacks) == 1
        finally:
            namespace["translator"].close()


def test_universal_textsegment_cjk_fallback_handles_custom_fonts_aliases_and_strict_fontgroups(
    data_dir, renpy_game, monkeypatch
) -> None:
    assets = data_dir / "fonts"
    assets.mkdir()
    (assets / "NotoSansSC-UI.ttf").write_bytes(b"\0\1\0\0test font")
    (assets / "NotoSansSC-OFL.txt").write_bytes(b"SIL Open Font License")
    install_game(renpy_game, AppConfig(), asset_source_dir=assets, profile="font_test")
    script = renpy_game / "game" / SCRIPT_NAME
    raw = script.read_text(encoding="utf-8")
    body = dedent(raw.split("init 999 python in llgt_local_translator:\n", 1)[1])

    class StrictFontGroup:
        """Simulates a game FontGroup mapping only ASCII without a default fallback."""

        def __init__(self, latin_font: str) -> None:
            self.latin_font = latin_font

        def segment(self, text: str):
            for ch in text:
                if ord(ch) >= 0x2e80:
                    raise Exception(f"Character U+{ord(ch):04x} not found in FontGroup")
            yield (self.latin_font, text)

    class TextSegment:
        def __init__(self, source=None, *, font="custom_choice_hover.ttf", color="#ffffff", size=28):
            if source is not None:
                self.font = source.font
                self.color = source.color
                self.size = source.size
            else:
                self.font = font
                self.color = color
                self.size = size

        def subsegment(self, s):
            if isinstance(self.font, StrictFontGroup):
                for mapped, chunk in self.font.segment(s):
                    seg = TextSegment(self)
                    seg.font = mapped
                    yield (seg, chunk)
                return
            yield (self, s)

    config = SimpleNamespace(
        gamedir=str(script.parent),
        say_menu_text_filter=None,
        replace_text=None,
        start_interact_callbacks=[],
        interact_callbacks=[],
        font_name_map={"fancy_alias": "fonts/custom_alias.ttf"},
    )
    engine = ModuleType("renpy")
    engine.text = SimpleNamespace(text=SimpleNamespace(Text=int, TextSegment=TextSegment))
    engine.get_filename_line = lambda: ("script.rpy", 1)
    engine.predicting = lambda: False
    engine.invoke_in_main_thread = lambda fn: fn()
    engine.restart_interaction = lambda: None
    engine.redraw = lambda d, delay: None
    store = ModuleType("store")
    store.config = config
    store.style = SimpleNamespace(default=SimpleNamespace(font="fancy_alias"))
    store.gui = SimpleNamespace(text_font="fancy_alias")

    with monkeypatch.context() as patch:
        patch.setitem(sys.modules, "renpy", engine)
        patch.setitem(sys.modules, "store", store)
        patch.setattr(atexit, "register", lambda fn: fn)
        scope: dict = {}
        exec(compile(body, str(script), "exec"), scope)
        try:
            # Style/gui strings are left intact when TextSegment.subsegment is hooked.
            assert store.style.default.font == "fancy_alias"
            assert store.gui.text_font == "fancy_alias"

            # Pure English (including smart quotes/ellipsis) preserves original font untouched.
            en_seg = TextSegment(font="fonts/custom_choice_hover.ttf", color="#ffeeaa", size=34)
            en_out = list(en_seg.subsegment("Aki\u2019s bag\u2026"))
            assert len(en_out) == 1
            assert en_out[0][0].font == "fonts/custom_choice_hover.ttf"
            assert en_out[0][1] == "Aki\u2019s bag\u2026"

            # Pure Chinese on a custom hover font routes entirely to NotoSansSC while preserving style attrs.
            zh_out = list(en_seg.subsegment("\u4f60\u770b\u8d77\u6765\u7626\u4e86\u3002"))
            assert len(zh_out) == 1
            assert zh_out[0][0].font == "fonts/llgt_NotoSansSC.ttf"
            assert zh_out[0][0].color == "#ffeeaa" and zh_out[0][0].size == 34
            assert zh_out[0][1] == "\u4f60\u770b\u8d77\u6765\u7626\u4e86\u3002"

            # Mixed Chinese + Latin with a strict FontGroup never crashes and routes each run properly.
            strict_seg = TextSegment(font=StrictFontGroup("fonts/latin_only.ttf"), color="#aabbcc", size=30)
            mixed = [(seg.font, chunk) for seg, chunk in strict_seg.subsegment("\u4f7f\u7528 Ren'Py \u5f15\u64ce")]
            assert mixed == [
                ("fonts/llgt_NotoSansSC.ttf", "\u4f7f\u7528 "),
                ("fonts/latin_only.ttf", "Ren'Py "),
                ("fonts/llgt_NotoSansSC.ttf", "\u5f15\u64ce"),
            ]
        finally:
            scope["translator"].close()


def test_live_scene_invalidation_refreshes_unhovered_and_duplicated_texts(
    data_dir, renpy_game, monkeypatch, renpy_store_collections
) -> None:
    release = threading.Event()

    async def handler(request):
        items = prompt(request)["items"]
        assert await asyncio.to_thread(release.wait, 5)
        return answer([{"id": item["id"], "text": "\u8bd1:" + item["text"]} for item in items])

    with running_gateway(data_dir, handler) as (gateway, _received):
        reply = gateway.post("/admin/games/install", json={
            "path": str(renpy_game / "Story.exe"), "source_lang": "auto", "profile": "scene_test",
            "renpy_hybrid_wait_ms": 0, "override_font": False,
        })
        assert reply.status_code == 200, reply.text
        script = renpy_game / "game" / SCRIPT_NAME
        raw = script.read_text(encoding="utf-8")
        body = dedent(raw.split("init 999 python in llgt_local_translator:\n", 1)[1])

        callbacks = Queue()
        invalidated_renders = []
        redraws = []
        layout_clears = []
        restarts = []

        TEXT_KIND = 1

        class Text:
            def __init__(self, source):
                self.text = [source]
                self.dirty = True
                self.tokens = []
                self.killed = 0

            def kill_layout(self):
                self.killed += 1

            def update(self):
                self.dirty = False
                self.kill_layout()
                self.tokens = [(TEXT_KIND, config.replace_text(self.text[0]))]

            def render(self):
                if self.dirty:
                    self.update()
                return self.tokens[0][1]

        class Button:
            def __init__(self, child):
                self.child = child

        class ScreenDisplayable:
            def __init__(self, children):
                self.children = children

        choice_text = Text("You've lost weight.")
        # Simulate a slow-text dialogue Text duplicated via _copy() after initial tokenization
        # so it is NOT registered in translator.tracked/job[2], only present in the live scene tree.
        duplicated_say_text = Text("Huh? How so?")
        duplicated_say_text.dirty = False
        duplicated_say_text.tokens = [(TEXT_KIND, "Huh? How so?")]

        choice_screen = ScreenDisplayable([Button(choice_text)])
        say_screen = ScreenDisplayable([duplicated_say_text])
        scene_lists = SimpleNamespace(layers={
            "screens": [
                SimpleNamespace(displayable=choice_screen),
                SimpleNamespace(displayable=say_screen),
            ],
        })
        interface = SimpleNamespace(old_scene={}, force_redraw=False, interaction_counter=0)
        config = SimpleNamespace(
            gamedir=str(script.parent),
            say_menu_text_filter=None,
            replace_text=None,
            start_interact_callbacks=[],
            interact_callbacks=[],
        )
        engine = ModuleType("renpy")
        engine.text = SimpleNamespace(
            text=SimpleNamespace(
                Text=Text,
                TEXT=TEXT_KIND,
                layout_cache_clear=lambda: layout_clears.append(True),
            )
        )
        engine.display = SimpleNamespace(
            render=SimpleNamespace(invalidate=lambda d: invalidated_renders.append(d)),
            screen=SimpleNamespace(ScreenDisplayable=ScreenDisplayable),
            interface=interface,
        )
        engine.game = SimpleNamespace(
            context=lambda: SimpleNamespace(scene_lists=scene_lists),
            interface=interface,
        )
        engine.get_translation_identifier = lambda: "menu_scene"
        engine.predicting = lambda: False
        engine.invoke_in_main_thread = callbacks.put
        engine.restart_interaction = lambda: restarts.append(True)
        engine.redraw = lambda d, delay: redraws.append(d)
        store = ModuleType("store")
        store.config = config

        with monkeypatch.context() as patch:
            patch.setitem(sys.modules, "renpy", engine)
            patch.setitem(sys.modules, "store", store)
            patch.setattr(atexit, "register", lambda fn: fn)
            scope = renpy_store_collections
            exec(compile(body, str(script), "exec"), scope)
            translator = scope["translator"]
            try:
                assert config.say_menu_text_filter("Huh? How so?") == "Huh? How so?"
                assert choice_text.render() == "You've lost weight."
                release.set()
                # Wait for both background jobs to populate cache and queue refresh.
                until(lambda: "Huh? How so?" in translator.cache and "You've lost weight." in translator.cache)
                while not callbacks.empty():
                    callbacks.get_nowait()()
                # Both the tracked choice Text AND the untracked duplicated say Text are invalidated!
                assert choice_text.dirty is True and choice_text.killed >= 2
                assert duplicated_say_text.dirty is True and duplicated_say_text.killed >= 1
                assert choice_text in invalidated_renders and duplicated_say_text in invalidated_renders
                assert choice_screen in invalidated_renders and say_screen in invalidated_renders
                assert choice_text in redraws and duplicated_say_text in redraws
                assert layout_clears
                assert interface.force_redraw is True
                assert restarts
                assert choice_text.render() == "\u8bd1:You've lost weight."
                assert duplicated_say_text.render() == "\u8bd1:Huh? How so?"

                # Developer-mode 100-restart guard: high interaction_counter skips restart_interaction
                # while still invalidating & setting force_redraw.
                restarts.clear()
                interface.force_redraw = False
                interface.interaction_counter = 50
                translator.refresh()
                assert interface.force_redraw is True
                assert not restarts
            finally:
                release.set()
                translator.close()
                if translator.worker is not None:
                    translator.worker.join(5)


@pytest.mark.parametrize(
    ("interaction", "mode", "keep_skip"),
    [
        ("menu", "slow", True),
        ("menu", "fast", True),
        ("menu", "slow", False),
        ("menu", "fast", False),
        ("screen", "slow", True),
        ("input", "fast", True),
        ("modal", "slow", True),
        ("disabled", "slow", True),
    ],
)
def test_translation_during_interactions_that_block_armed_skip(
    data_dir, renpy_game, monkeypatch, interaction, mode, keep_skip
) -> None:
    choices = ("Keep exploring.", "Leave the room.") if interaction == "menu" else ("Waiting for input.",)
    translated = ["\u8bd1:" + text for text in choices]

    async def handler(request):
        items = prompt(request)["items"]
        return answer([{"id": item["id"], "text": "\u8bd1:" + item["text"]} for item in items])

    with running_gateway(data_dir, handler) as (gateway, received):
        reply = gateway.post("/admin/games/install", json={
            "path": str(renpy_game / "Story.exe"), "source_lang": "auto", "profile": "skip_interaction",
            "renpy_hybrid_wait_ms": 0, "override_font": False,
        })
        assert reply.status_code == 200, reply.text

        with embedded_game(monkeypatch, renpy_game / "game" / SCRIPT_NAME) as runtime:
            config = runtime.config
            config.skipping = mode
            interface = runtime.interface
            say_filter = config.say_menu_text_filters[-1]
            say_event = runtime.SayBehavior().event

            def skipped_dialogue(source):
                assert say_filter(source) == source
                text = runtime.Text(source)
                if mode == "fast":
                    return  # Character.display_say discards fast-skipped dialogue before interacting.
                text.update()  # Ren'Py can tokenize dialogue before ui.interact.
                dialogue = runtime.MultiBox([text], [say_event])

                def advance(root):
                    assert interface.draw_screen(root) == [source]
                    assert root.event(SimpleNamespace(type="timeout", due=False, modal=False)) is None
                    for callback in config.periodic_callbacks:
                        callback()
                    assert interface.draw_screen(root) == [source]
                    assert root.event(SimpleNamespace(type="timeout", due=True, modal=False)) is True

                interface.interact_core(dialogue, advance)

            skipped_dialogue("Dialogue skipped before the wait.")
            assert runtime.translator.worker is None
            # Menu.execute filters labels before display_menu or ui.interact
            # handles skip preferences. The previous interaction type is stale.
            texts = [runtime.Text(say_filter(label)) for label in choices]
            for text, label in zip(texts, choices):
                text.update()
                assert text.value == label
            runtime.context.info._current_interact_type = interaction
            if not keep_skip:
                config.skipping = None
            if interaction == "disabled":
                runtime.store._skipping = False

            def wait_for_input(ev):
                if ev.type == "select":
                    return "selected"
                if interaction == "modal":
                    ev.modal = True
                    return say_event(ev)
                if interaction == "disabled":
                    return say_event(ev)

            visible = runtime.MultiBox(texts, [wait_for_input])

            def wait_at_screen(root):
                interface.draw_screen(root)  # First frame can use the pre-tokenized English.
                assert root.event(SimpleNamespace(type="timeout", due=False, modal=False)) is None
                for callback in config.periodic_callbacks:
                    callback()
                runtime.predict.predicting = True
                predicted = "Choice in a future screen."
                assert runtime.Text(predicted).render() == predicted
                runtime.predict.predicting = False

                interface.draw_screen(root)
                until(lambda: all(label in runtime.translator.cache for label in choices))
                runtime.callbacks.get(timeout=5)()
                assert interface.draw_screen(root) == translated
                assert config.skipping == (mode if keep_skip else None)
                if keep_skip:
                    early = "Dialogue evaluated during the waiting interaction."
                    assert say_filter(early) == early
                return root.event(SimpleNamespace(type="select"))

            assert interface.interact_core(visible, wait_at_screen) == "selected"
            if keep_skip:
                runtime.store._skipping = True
                # The interaction label may still look like a menu. Its
                # permission must already be gone before the next line.
                skipped_dialogue("Dialogue skipped after the selection.")
            assert [body["items"][0]["text"] for body in received] == list(choices)


@pytest.mark.parametrize("stop", ["slow-restart", "slow-idle", "fast-before-display", "tokenized"])
def test_renpy_exports_namespace_predicting_and_skip_stop_recovery(
    data_dir, renpy_game, monkeypatch, renpy_store_collections, stop
) -> None:
    source = "This is the line where skipping stopped."
    translation = "\u8bd1:" + source

    async def handler(request):
        items = prompt(request)["items"]
        return answer([{"id": item["id"], "text": "\u8bd1:" + item["text"]} for item in items])

    with running_gateway(data_dir, handler) as (gateway, received):
        reply = gateway.post("/admin/games/install", json={
            "path": str(renpy_game / "Story.exe"), "source_lang": "auto", "profile": "exports_test",
            "renpy_hybrid_wait_ms": 0, "override_font": False,
        })
        assert reply.status_code == 200, reply.text
        script = renpy_game / "game" / SCRIPT_NAME
        raw = script.read_text(encoding="utf-8")
        body = dedent(raw.split("init 999 python in llgt_local_translator:\n", 1)[1])

        callbacks = Queue()
        invalidated_renders = []
        redraws = []
        restarts = []
        TEXT_KIND = 1
        TAG_KIND = 2

        class Text:
            def __init__(self, source, *, tokenized=False):
                self.tokenized = tokenized
                self.text = (
                    [(TAG_KIND, "b"), (TEXT_KIND, source), (TAG_KIND, "/b")] if tokenized else [source]
                )
                self.dirty = True
                self.tokens = []
                self.displayables = None

            def kill_layout(self):
                pass

            def update(self):
                self.dirty = False
                self.tokens = self.text if self.tokenized else [(TEXT_KIND, config.replace_text(self.text[0]))]
                self.displayables = []

            def visit(self):
                if self.dirty or self.displayables is None:
                    self.update()
                return self.displayables

            def render(self):
                self.visit()
                return "".join(value for kind, value in self.tokens if kind == TEXT_KIND)

        class Screen:
            def __init__(self, child):
                self.child = child
                self.cached_render = None

            def draw(self):
                if self.child in redraws:
                    redraws.remove(self.child)
                    self.cached_render = None
                if self.cached_render is None:
                    self.cached_render = self.child.render()
                return self.cached_render

        # Ren'Py duplicates slow Text by shallow-copying its clean tokens.
        base = Text(source, tokenized=stop == "tokenized")
        retired = Text("Earlier skipped dialogue")
        predict_state = SimpleNamespace(predicting=False)
        interface = SimpleNamespace(
            old_scene={"screens": Screen(retired)}, force_redraw=False, interaction_counter=0,
        )
        engine_config = SimpleNamespace(
            gamedir=str(script.parent),
            say_menu_text_filter=None,
            replace_text=None,
            start_interact_callbacks=[],
            interact_callbacks=[],
            periodic_callbacks=[],
            skipping=None,
        )

        class Config:
            def __getattr__(self, name):
                if name not in vars(engine_config):
                    raise Exception(f"Unknown config variable {name}")
                return getattr(engine_config, name)

            def __setattr__(self, name, value):
                if name not in vars(engine_config):
                    raise Exception(f"Unknown config variable {name}")
                setattr(engine_config, name, value)

        config = Config()
        exports = SimpleNamespace(
            invoke_in_main_thread=callbacks.put,
            restart_interaction=lambda: restarts.append(True),
            redraw=lambda d, delay: redraws.append(d),
            predicting=lambda: predict_state.predicting,
            get_translation_identifier=lambda: "arcade_scene_1",
        )
        engine = ModuleType("renpy")
        engine.config = engine_config
        engine.exports = exports
        engine.text = SimpleNamespace(
            text=SimpleNamespace(Text=Text, TEXT=TEXT_KIND, layout_cache_clear=lambda: None)
        )
        engine.display = SimpleNamespace(
            render=SimpleNamespace(
                invalidate=lambda d: invalidated_renders.append(d),
                redraw=lambda d, delay: redraws.append(d),
            ),
            predict=predict_state,
            interface=interface,
        )
        engine.game = SimpleNamespace(
            context=lambda: SimpleNamespace(scene_lists=SimpleNamespace(layers={})),
            interface=interface,
        )
        store = ModuleType("store")
        store.config = config

        with monkeypatch.context() as patch:
            patch.setitem(sys.modules, "renpy", engine)
            patch.setitem(sys.modules, "store", store)
            patch.setattr(atexit, "register", lambda fn: fn)
            scope = renpy_store_collections
            exec(compile(body, str(script), "exec"), scope)
            translator = scope["translator"]
            try:
                assert len(config.start_interact_callbacks) == 1
                assert len(config.interact_callbacks) == 1
                assert len(config.periodic_callbacks) == 1
                predict_state.predicting = True
                assert config.say_menu_text_filter("Future predicted line") == "Future predicted line"
                predict_state.predicting = False

                engine_config.skipping = "fast" if stop == "fast-before-display" else "slow"
                for index in range(40):
                    skipped = f"Skipped line {index}"
                    assert config.say_menu_text_filter(skipped) == skipped
                assert config.say_menu_text_filter(source) == source

                if stop == "fast-before-display":
                    # Fast skip returns before showing other lines. The engine clears
                    # skipping on the final line before building the screen. Cached
                    # screen text can already have clean tokens from prediction.
                    engine_config.skipping = None
                    predict_state.predicting = True
                    base.visit()
                    predict_state.predicting = False
                else:
                    # Slow skip tokenizes dialogue before start_interact. Both the
                    # displayed copy and the retired line have cached renders.
                    assert interface.old_scene["screens"].draw() == "Earlier skipped dialogue"
                    base.update()

                visible = copy(base)
                screen = Screen(visible)
                if stop != "fast-before-display":
                    assert screen.draw() == source
                    for index in range(40):
                        label = f"Skip-time overlay label {index}"
                        assert Text(label).render() == label
                for callback in config.start_interact_callbacks:
                    callback()
                for callback in config.interact_callbacks:
                    callback()
                assert not translator.pending and not received

                engine_config.skipping = None
                idle_stop = stop in ("slow-idle", "tokenized")
                callbacks_to_run = config.periodic_callbacks if idle_stop else config.interact_callbacks
                for callback in callbacks_to_run:
                    callback()
                assert restarts == ([True] if idle_stop else [])
                # Speculative traversal can run between recovery and the live draw.
                predict_state.predicting = True
                visible.visit()
                predict_state.predicting = False
                assert not translator.pending and not received

                screen.draw()
                callbacks.get(timeout=5)()
                assert len(restarts) == (2 if idle_stop else 1)
                assert visible in invalidated_renders
                assert screen.child is visible and screen.draw() == translation
                assert [body["items"][0]["text"] for body in received] == [source]
                assert received[0]["scene"] == "arcade_scene_1"
                if stop == "tokenized":
                    assert visible.tokens == [(TAG_KIND, "b"), (TEXT_KIND, translation), (TAG_KIND, "/b")]
                    assert visible.text[1] == (TEXT_KIND, source)
            finally:
                translator.close()
                if translator.worker is not None:
                    translator.worker.join(5)
                    assert not translator.worker.is_alive()
