# SPDX-License-Identifier: MIT
# Local LLM Game Translator. The deployed script runs on Ren'Py 7 and 8.
init 999 python in llgt_local_translator:
    import atexit
    import binascii
    import io
    import json
    import os
    import re
    import sys
    import threading
    import time
    import weakref
    from collections import deque
    import renpy as renpy_pkg
    from store import config

    try:
        renpy_api = getattr(renpy_pkg, "exports", renpy_pkg)
    except Exception:
        renpy_api = renpy_pkg
    engine_config = getattr(renpy_pkg, "config", config)

    try:
        from urllib.request import Request, build_opener, ProxyHandler
        import builtins as python_builtins
    except ImportError:
        from urllib2 import Request, build_opener, ProxyHandler
        import __builtin__ as python_builtins

    # Script stores can bind list and dict to Ren'Py's rollback-aware subclasses.
    # Engine config, Text and scene lists also use plain Python containers.
    list_type = python_builtins.list
    dict_type = python_builtins.dict

    try:
        text_type = unicode
    except NameError:
        text_type = str

    settings = json.loads(__LLGT_CONFIG__)
    clock = getattr(time, "monotonic", time.time)
    early_syntax = re.compile(r"[\[\]{}%\\\r\n]")
    cjk_ranges = (
        (0x2014, 0x2014), (0x2018, 0x201f), (0x2026, 0x2026),
        (0x2e80, 0x9fff), (0xf900, 0xfaff), (0xff00, 0xffef),
    )

    def has_cjk(text):
        for ch in text:
            if ord(ch) >= 0x2e80:
                return True
        return False

    def is_cjk_char(ch):
        code = ord(ch)
        return (
            code >= 0x2e80
            or code == 0x2014
            or code == 0x2026
            or code == 0x00b7
            or (0x2018 <= code <= 0x201f)
        )

    def safe_get(obj, name, default=None):
        try:
            return getattr(obj, name)
        except Exception:
            return default

    def safe_set(obj, name, value):
        try:
            setattr(obj, name, value)
            return True
        except Exception:
            return False

    def replace_file(source, target):
        if hasattr(os, "replace"):
            os.replace(source, target)
        elif os.name == "nt":
            # Python 2's Windows os.rename cannot replace an existing file.
            import ctypes
            move = ctypes.WinDLL("kernel32", use_last_error=True).MoveFileExW
            move.argtypes = (ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint)
            move.restype = ctypes.c_int
            if not move(source, target, 0x9):
                raise ctypes.WinError(ctypes.get_last_error())
        else:
            os.rename(source, target)

    class SkipInteraction(python_builtins.object):
        def __init__(self, context):
            self.context = context
            self.root = None
            self.can_skip = True
            self.checking_timeout = False
            self.saw_skip_behavior = False

    class Translator(object):
        def __init__(self, options):
            self.options = options
            self.session = binascii.hexlify(os.urandom(16)).decode("ascii")
            game_dir = config.gamedir
            if isinstance(game_dir, bytes) and not isinstance(game_dir, text_type):
                game_dir = game_dir.decode(sys.getfilesystemencoding())
            self.cache_path = os.path.join(game_dir, "llgt_cache_" + options["profile"] + ".json")
            self.languages = [options["source_lang"], options["target_lang"]]
            self.cache = self.load()
            self.outputs = set(self.cache.values())
            self.pending = {}
            self.jobs = deque()
            self.lock = threading.RLock()
            self.job_wakeup = threading.Condition(self.lock)
            self.disk_lock = threading.Lock()
            self.stopping = threading.Event()
            self.local = threading.local()
            self.tracked = {}
            self.ready = {}
            self.completed = set()
            self.refresh_queued = False
            self.pending_refresh = False
            self.deferred_text = weakref.WeakValueDictionary()
            self.cooldown_until = 0
            self.wait_ms = options["hybrid_wait_ms"] / 1000.0
            self.wait_left = self.wait_ms
            self.revision = 0
            self.saved_revision = 0
            self.last_save = 0
            self.worker = None

        def load(self):
            try:
                with io.open(self.cache_path, "r", encoding="utf-8") as stream:
                    data = json.load(stream)
                if data.get("languages") == self.languages:
                    return dict((key, value) for key, value in data["translations"].items()
                                if isinstance(key, text_type) and isinstance(value, text_type))
            except Exception:
                pass
            return {}

        def flush(self):
            with self.disk_lock:
                with self.lock:
                    if self.revision == self.saved_revision:
                        return
                    revision = self.revision
                    data = {"languages": self.languages, "translations": dict(self.cache)}
                temporary = self.cache_path + ".tmp"
                try:
                    with io.open(temporary, "w", encoding="utf-8") as stream:
                        encoded = json.dumps(data, ensure_ascii=False)
                        if not isinstance(encoded, text_type):
                            encoded = encoded.decode("utf-8")
                        stream.write(encoded)
                        stream.flush()
                        os.fsync(stream.fileno())
                    replace_file(temporary, self.cache_path)
                except Exception:
                    try:
                        os.unlink(temporary)
                    except OSError:
                        pass
                    return
                self.saved_revision = revision
                self.last_save = clock()

        def scene(self):
            try:
                identifier = safe_get(renpy_api, "get_translation_identifier", None)
                if callable(identifier):
                    scene = identifier()
                    if isinstance(scene, text_type) and scene:
                        return scene
                get_line = safe_get(renpy_api, "get_filename_line", None)
                if callable(get_line):
                    name, line = get_line()
                    return u"%s:%s" % (name, line)
            except Exception:
                pass
            return "game"

        def is_predicting(self):
            try:
                predict_mod = safe_get(safe_get(renpy_pkg, "display", None), "predict", None)
                if safe_get(predict_mod, "predicting", False):
                    return True
                pred_fn = safe_get(renpy_api, "predicting", None)
                if callable(pred_fn) and pred_fn():
                    return True
            except Exception:
                return False
            return False

        def skip_armed(self):
            return bool(safe_get(engine_config, "skipping", None))

        def is_skipping(self, early=False):
            if not self.skip_armed():
                return False
            interaction = getattr(self.local, "skip_interaction", None)
            # Say and Menu filter text before entering an interaction. Only
            # display-time lookups can use the live interaction's skip state.
            if early or interaction is None or interaction.context is not renpy_pkg.game.context():
                return True
            return (
                interaction.can_skip
                and bool(safe_get(engine_config, "allow_skipping", True))
                and bool(safe_get(safe_get(renpy_pkg, "store", None), "_skipping", True))
            )

        def track_skip_interactions(self):
            try:
                display = renpy_pkg.display
                interface_cls = display.core.Interface
                root_cls = display.layout.MultiBox
                behavior_cls = display.behavior.SayBehavior
                time_event = display.core.TIMEEVENT
                original_interact = interface_cls.interact_core
                original_draw = interface_cls.draw_screen
                original_root_event = root_cls.event
                original_say_event = behavior_cls.event
            except AttributeError:
                return

            def interact_core(interface, *args, **kwargs):
                previous = getattr(self.local, "skip_interaction", None)
                self.local.skip_interaction = SkipInteraction(renpy_pkg.game.context())
                try:
                    return original_interact(interface, *args, **kwargs)
                finally:
                    self.local.skip_interaction = previous

            def draw_screen(interface, root_widget, *args, **kwargs):
                interaction = getattr(self.local, "skip_interaction", None)
                if interaction is not None:
                    interaction.root = root_widget
                return original_draw(interface, root_widget, *args, **kwargs)

            def root_event(root, ev, *args, **kwargs):
                interaction = getattr(self.local, "skip_interaction", None)
                if interaction is None or interaction.root is not root or ev.type != time_event:
                    return original_root_event(root, ev, *args, **kwargs)
                # Ren'Py posts a TIMEEVENT at interaction start. Observe the
                # normal dispatch so modal layers and custom containers can
                # block the skip behavior using the engine's own rules.
                interaction.checking_timeout = True
                interaction.saw_skip_behavior = False
                try:
                    return original_root_event(root, ev, *args, **kwargs)
                finally:
                    interaction.can_skip = interaction.saw_skip_behavior
                    interaction.checking_timeout = False

            def say_event(behavior, ev, *args, **kwargs):
                interaction = getattr(self.local, "skip_interaction", None)
                if (
                    interaction is not None and interaction.checking_timeout
                    and ev.type == time_event and not getattr(ev, "modal", False)
                ):
                    interaction.saw_skip_behavior = True
                return original_say_event(behavior, ev, *args, **kwargs)

            root_cls.event = root_event
            behavior_cls.event = say_event
            interface_cls.draw_screen = draw_screen
            interface_cls.interact_core = interact_core

        def request(self, text, scene):
            payload = {
                "profile": self.options["profile"], "engine": "renpy",
                "from": self.options["source_lang"], "to": self.options["target_lang"],
                "session_id": self.session, "scene": scene,
                "items": [{"id": "0", "text": text}],
            }
            request = Request(self.options["url"], data=json.dumps(payload).encode("utf-8"),
                              headers={"Content-Type": "application/json", "Accept": "application/json"})
            response = build_opener(ProxyHandler({})).open(request, timeout=30)
            try:
                items = json.loads(response.read().decode("utf-8"))["items"]
            finally:
                response.close()
            item = items[0]
            if item["id"] != "0" or item["status"] not in ("translated", "cached"):
                raise ValueError("Translation unavailable")
            if not isinstance(item["text"], text_type) or not item["text"].strip():
                raise ValueError("Invalid translation")
            return item["text"]

        def run(self):
            while True:
                with self.job_wakeup:
                    if not self.jobs and not self.stopping.is_set():
                        self.job_wakeup.wait(1)
                    if self.stopping.is_set():
                        return
                    work = self.jobs.popleft() if self.jobs else None
                if work is None:
                    self.flush()
                    continue
                text, scene, job = work
                translated = None
                try:
                    if clock() >= self.cooldown_until:
                        translated = self.request(text, scene)
                except Exception:
                    self.cooldown_until = clock() + 5
                with self.lock:
                    self.pending.pop(text, None)
                    tracked = self.tracked.pop(text, None)
                    need_refresh = bool(job[1] or tracked)
                    if translated is not None:
                        self.cache[text] = translated
                        self.outputs.add(translated)
                        self.revision += 1
                        if translated != text and need_refresh:
                            self.completed.add(text)
                            if job[2]:
                                self.ready.update(job[2])
                            if tracked:
                                self.ready.update(tracked)
                    refresh = translated is not None and translated != text and need_refresh
                    job[0].set()
                if refresh:
                    self.schedule_refresh()
                if clock() - self.last_save >= 1:
                    self.flush()

        def close(self):
            with self.job_wakeup:
                self.stopping.set()
                self.job_wakeup.notify()
            self.flush()

        def schedule_refresh(self):
            with self.lock:
                self.pending_refresh = True
                if self.refresh_queued:
                    return
                self.refresh_queued = True
            try:
                invoke = safe_get(renpy_api, "invoke_in_main_thread", None)
                if callable(invoke):
                    invoke(self.refresh)
                else:
                    # Older Ren'Py runs interact_callbacks on the main thread after a restart.
                    restart = safe_get(renpy_api, "restart_interaction", None)
                    if callable(restart):
                        restart()
            except Exception:
                with self.lock:
                    self.refresh_queued = False

        def _mark_text_dirty(self, displayable, invalidate_render):
            try:
                displayable.dirty = True
                kill = safe_get(displayable, "kill_layout", None)
                if callable(kill):
                    kill()
                if callable(invalidate_render):
                    invalidate_render(displayable)
                redraw = safe_get(renpy_api, "redraw", None)
                if callable(redraw):
                    redraw(displayable, 0)
            except Exception:
                pass

        def _collect_scene_roots(self):
            roots = []
            try:
                ctx_fn = safe_get(safe_get(renpy_pkg, "game", None), "context", None)
                ctx = ctx_fn() if callable(ctx_fn) else None
                layers = safe_get(safe_get(ctx, "scene_lists", None), "layers", None)
                if isinstance(layers, dict_type):
                    for entries in layers.values():
                        if isinstance(entries, (list_type, tuple)):
                            for entry in entries:
                                item = safe_get(entry, "displayable", None)
                                if item is not None:
                                    roots.append(item)
            except Exception:
                pass
            try:
                interface = (
                    safe_get(safe_get(renpy_pkg, "game", None), "interface", None)
                    or safe_get(safe_get(renpy_pkg, "display", None), "interface", None)
                )
                old_scene = safe_get(interface, "old_scene", None)
                if isinstance(old_scene, dict_type):
                    for item in old_scene.values():
                        if item is not None:
                            roots.append(item)
            except Exception:
                pass
            return roots

        def _invalidate_active_scene(self, invalidate_render, cache_snapshot, completed):
            text_mod = safe_get(safe_get(renpy_pkg, "text", None), "text", None)
            text_cls = safe_get(text_mod, "Text", None)
            if not isinstance(text_cls, type):
                return
            text_token_kind = safe_get(text_mod, "TEXT", None)
            screen_mod = safe_get(safe_get(renpy_pkg, "display", None), "screen", None)
            screen_cls = safe_get(screen_mod, "ScreenDisplayable", None)
            if not isinstance(screen_cls, type):
                screen_cls = None
            roots = self._collect_scene_roots()
            if not roots:
                return

            seen = set()
            dirty_screens = []
            dirty_screen_ids = set()
            stack = [(root, None) for root in roots]
            visited = 0
            while stack and visited < 4000:
                node, current_screen = stack.pop()
                if node is None:
                    continue
                node_id = id(node)
                if node_id in seen:
                    continue
                seen.add(node_id)
                visited += 1
                if screen_cls is not None and isinstance(node, screen_cls):
                    current_screen = node
                    for attr in ("widgets", "base_widgets"):
                        widget_map = safe_get(node, attr, None)
                        if isinstance(widget_map, dict_type):
                            for item in widget_map.values():
                                if item is not None:
                                    stack.append((item, current_screen))
                if isinstance(node, text_cls):
                    matched = False
                    tokens = safe_get(node, "tokens", None)
                    if isinstance(tokens, (list_type, tuple)):
                        for token in tokens:
                            if isinstance(token, tuple) and len(token) == 2:
                                kind, value = token
                                if text_token_kind is not None and kind != text_token_kind:
                                    continue
                                if isinstance(value, text_type) and value.strip():
                                    translated = cache_snapshot.get(value)
                                    if translated is not None and translated != value:
                                        matched = True
                                        break
                    if not matched:
                        raw_text = safe_get(node, "text", None)
                        parts_iter = raw_text if isinstance(raw_text, (list_type, tuple)) else ((raw_text,) if isinstance(raw_text, text_type) else ())
                        for part in parts_iter:
                            if isinstance(part, text_type) and part.strip():
                                if part in completed:
                                    matched = True
                                    break
                    if matched:
                        self._mark_text_dirty(node, invalidate_render)
                        if current_screen is not None and id(current_screen) not in dirty_screen_ids:
                            dirty_screen_ids.add(id(current_screen))
                            dirty_screens.append(current_screen)
                    continue
                for attr in ("child", "displayable", "new_widget", "old_widget"):
                    child = safe_get(node, attr, None)
                    if child is not None:
                        stack.append((child, current_screen))
                for attr in ("children", "_composite_parts"):
                    children = safe_get(node, attr, None)
                    if isinstance(children, (list_type, tuple)):
                        for item in children:
                            if item is not None:
                                stack.append((item, current_screen))

            redraw = safe_get(renpy_api, "redraw", None)
            for screen in dirty_screens:
                try:
                    if callable(invalidate_render):
                        invalidate_render(screen)
                    if callable(redraw):
                        redraw(screen, 0)
                except Exception:
                    pass

        def invalidate(self, pending_only=False):
            with self.lock:
                if pending_only and not self.pending_refresh:
                    return
                ready = self.ready
                completed = self.completed
                self.ready = {}
                self.completed = set()
                self.refresh_queued = False
                self.pending_refresh = False
                cache_snapshot = dict(self.cache) if completed else None
            render_mod = safe_get(safe_get(renpy_pkg, "display", None), "render", None)
            invalidate_render = safe_get(render_mod, "invalidate", None)
            for reference in ready.values():
                displayable = reference()
                if displayable is not None:
                    self._mark_text_dirty(displayable, invalidate_render)
            if cache_snapshot:
                self._invalidate_active_scene(invalidate_render, cache_snapshot, completed)
            try:
                text_mod = safe_get(safe_get(renpy_pkg, "text", None), "text", None)
                clear_layout = safe_get(text_mod, "layout_cache_clear", None)
                if callable(clear_layout):
                    clear_layout()
            except Exception:
                pass
            try:
                interface = (
                    safe_get(safe_get(renpy_pkg, "game", None), "interface", None)
                    or safe_get(safe_get(renpy_pkg, "display", None), "interface", None)
                )
                if interface is not None:
                    safe_set(interface, "force_redraw", True)
            except Exception:
                pass

        def refresh(self):
            self.invalidate()
            self.restart_interaction()

        def restart_interaction(self):
            try:
                interface = (
                    safe_get(safe_get(renpy_pkg, "game", None), "interface", None)
                    or safe_get(safe_get(renpy_pkg, "display", None), "interface", None)
                )
                counter = safe_get(interface, "interaction_counter", 0)
                restart = safe_get(renpy_api, "restart_interaction", None)
                if callable(restart) and (not isinstance(counter, int) or counter < 40):
                    restart()
            except Exception:
                pass

        def wake_deferred_text(self):
            if not self.deferred_text or self.is_skipping() or self.is_predicting():
                return
            displayables = list_type(self.deferred_text.values())
            self.deferred_text.clear()
            self.wait_left = self.wait_ms
            # Let the live draw retry. Updating here could translate retired Text
            # or let a prediction pass consume the dirty flag before drawing.
            render_mod = safe_get(safe_get(renpy_pkg, "display", None), "render", None)
            redraw = safe_get(render_mod, "redraw", None) or safe_get(renpy_api, "redraw", None)
            if callable(redraw):
                for displayable in displayables:
                    redraw(displayable, 0)
                return True

        def poll_main_thread(self):
            woke_text = self.wake_deferred_text()
            with self.lock:
                needs_refresh = self.pending_refresh
            if needs_refresh:
                self.refresh()
            elif woke_text and not self.skip_armed():
                # A stop detected in an idle interaction may still have skip-only
                # overlays in its render tree. Rebuild the screens before drawing.
                self.restart_interaction()

        def reset_budget(self):
            self.wait_left = self.wait_ms

        def lookup(self, text, early=False):
            if isinstance(text, bytes) and not isinstance(text, text_type):
                try:
                    text = text.decode("utf-8")
                except UnicodeError:
                    return text
            if not isinstance(text, text_type) or not text.strip():
                return text
            if early and early_syntax.search(text):
                return text
            with self.lock:
                if text in self.cache:
                    result = self.cache[text]
                    return text if early and early_syntax.search(result) else result
                if text in self.outputs or clock() < self.cooldown_until or not any(c.isalpha() for c in text):
                    return text
                if self.is_predicting() or self.is_skipping(early=early):
                    displayable = None if early else getattr(self.local, "displayable", None)
                    if displayable is not None:
                        displayable._llgt_deferred_text = True
                    return text
                job = self.pending.get(text)
                if job is None:
                    if len(self.jobs) >= 128:
                        return text
                    if self.worker is None:
                        worker = threading.Thread(target=self.run, name="llgt-translator")
                        worker.daemon = True
                        try:
                            worker.start()
                        except RuntimeError:
                            self.cooldown_until = clock() + 5
                            return text
                        self.worker = worker
                    job = [threading.Event(), False, {}]
                    self.jobs.append((text, self.scene(), job))
                    self.pending[text] = job
                    self.job_wakeup.notify()
                displayable = None if early else getattr(self.local, "displayable", None)
                if displayable is not None:
                    try:
                        job[2][id(displayable)] = weakref.ref(displayable)
                    except TypeError:
                        displayable = None
            started = clock()
            if self.wait_left > 0:
                job[0].wait(self.wait_left)
                self.wait_left = max(0, self.wait_left - (clock() - started))
            with self.lock:
                result = self.cache.get(text)
                if result is None:
                    job[1] = True
                    if displayable is not None:
                        try:
                            self.tracked.setdefault(text, {})[id(displayable)] = weakref.ref(displayable)
                        except TypeError:
                            pass
                    return text
                return text if early and early_syntax.search(result) else result

        def say(self, text):
            return self.lookup(text, early=True)

        def chain(self, previous, callback, flag):
            def wrapped(text):
                if getattr(self.local, flag, False):
                    return text
                setattr(self.local, flag, True)
                try:
                    with self.lock:
                        already_translated = isinstance(text, text_type) and text in self.outputs
                    if callable(previous):
                        text = previous(text)
                    return text if already_translated else callback(text)
                finally:
                    setattr(self.local, flag, False)
            return wrapped

        def track_displayables(self):
            try:
                text_mod = renpy_pkg.text.text
                cls = text_mod.Text
                original_update = cls.update
                original_render = cls.render
            except Exception:
                return

            def update(displayable, *args, **kwargs):
                previous = getattr(self.local, "displayable", None)
                self.local.displayable = displayable
                displayable._llgt_deferred_text = False
                try:
                    result = original_update(displayable, *args, **kwargs)
                    # Already-tokenized Text bypasses apply_custom_tags and replace_text.
                    if safe_get(displayable, "tokenized", False):
                        displayable.tokens = [
                            (kind, self.lookup(value)) if kind == text_mod.TEXT else (kind, value)
                            for kind, value in displayable.tokens
                        ]
                    return result
                finally:
                    self.local.displayable = previous

            def render(displayable, *args, **kwargs):
                # Text._copy preserves the flag when it copies clean tokens. Retry on a
                # real draw, even if an earlier prediction or interaction reused them.
                if safe_get(displayable, "_llgt_deferred_text", False):
                    if not self.is_skipping() and not self.is_predicting():
                        displayable.dirty = True
                result = original_render(displayable, *args, **kwargs)
                if safe_get(displayable, "_llgt_deferred_text", False):
                    # The engine can reuse a cached render without calling Text.render.
                    # Record the drawn instance, including copies, so we can wake it.
                    self.deferred_text[id(displayable)] = displayable
                return result

            try:
                cls.update = update
                cls.render = render
            except Exception:
                return

        def install(self):
            filters = safe_get(config, "say_menu_text_filters", None)
            if isinstance(filters, list_type):
                filters.append(self.say)
            else:
                safe_set(config, "say_menu_text_filter", self.chain(
                    safe_get(config, "say_menu_text_filter", None), self.say, "in_say"))
            safe_set(config, "replace_text", self.chain(
                safe_get(config, "replace_text", None), self.lookup, "in_replace"))
            self.track_skip_interactions()
            self.track_displayables()
            start_callbacks = safe_get(config, "start_interact_callbacks", None)
            if isinstance(start_callbacks, list_type):
                start_callbacks.append(self.reset_budget)
            callbacks = safe_get(config, "interact_callbacks", None)
            if isinstance(callbacks, list_type):
                if not callable(safe_get(renpy_api, "invoke_in_main_thread", None)):
                    callbacks.append(lambda: self.invalidate(pending_only=True))
                if not isinstance(start_callbacks, list_type):
                    def on_interact():
                        self.reset_budget()
                        self.wake_deferred_text()
                    callbacks.append(on_interact)
                else:
                    callbacks.append(self.wake_deferred_text)
            periodic_callbacks = safe_get(config, "periodic_callbacks", None)
            if isinstance(periodic_callbacks, list_type):
                periodic_callbacks.append(self.poll_main_thread)
            atexit.register(self.close)

    def configure_fonts(options):
        font = options["font"]
        if not options["override_font"] or not os.path.isfile(os.path.join(config.gamedir, font)):
            return

        # Universal engine-level fallback: intercepts every TextSegment regardless of custom style,
        # hover state, inline font="..." property, {font=...} tag, font_name_map alias, or FontGroup.
        segment_hooked = False
        try:
            segment_cls = renpy_pkg.text.text.TextSegment
            original_subsegment = segment_cls.subsegment

            def subsegment_with_cjk(self, s):
                if not isinstance(s, text_type) or not has_cjk(s):
                    for item in original_subsegment(self, s):
                        yield item
                    return
                cjk_seg = None
                start = 0
                in_cjk = is_cjk_char(s[0])
                length = len(s)
                for idx in range(1, length + 1):
                    if idx < length:
                        ch = s[idx]
                        ch_cjk = in_cjk if ch == " " else is_cjk_char(ch)
                        if ch_cjk == in_cjk:
                            continue
                    part = s[start:idx]
                    if in_cjk:
                        if cjk_seg is None:
                            if self.font == font:
                                cjk_seg = self
                            else:
                                cjk_seg = segment_cls(self)
                                cjk_seg.font = font
                        yield (cjk_seg, part)
                    else:
                        for item in original_subsegment(self, part):
                            yield item
                    if idx < length:
                        start = idx
                        in_cjk = ch_cjk

            segment_cls.subsegment = subsegment_with_cjk
            segment_hooked = True
        except Exception:
            segment_hooked = False

        if segment_hooked:
            return

        from renpy.text.font import FontGroup

        font_groups = {}

        def resolve_alias(value):
            if isinstance(value, bytes) and not isinstance(value, text_type):
                value = value.decode("utf-8")
            name_map = safe_get(config, "font_name_map", None)
            if isinstance(name_map, dict_type) and isinstance(value, text_type):
                return name_map.get(value, value)
            return value

        def with_cjk(original):
            resolved = resolve_alias(original)
            if resolved is None or resolved == "" or resolved == font:
                return font
            cached = font_groups.get(resolved)
            if cached is not None:
                return cached
            group = FontGroup()
            for first, last in cjk_ranges:
                group.add(font, first, last)
            if isinstance(resolved, (FontGroup, text_type)):
                group.add(resolved, None, None)
            else:
                return font
            font_groups[resolved] = group
            return group

        try:
            from store import style
            for name in ("default", "say_dialogue", "say_label", "choice_button_text",
                         "button_text", "input", "label_text", "navigation_button_text"):
                try:
                    target = getattr(style, name)
                    target.font = with_cjk(target.font)
                except Exception:
                    pass
        except Exception:
            pass
        try:
            from store import gui
            for name in ("text_font", "name_text_font", "interface_text_font", "button_text_font"):
                try:
                    original = getattr(gui, name)
                    setattr(gui, name, with_cjk(original))
                except Exception:
                    pass
        except Exception:
            pass

    translator = Translator(settings)
    translator.install()
    try:
        configure_fonts(settings)
    except Exception:
        pass
