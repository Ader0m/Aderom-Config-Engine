# -*- coding: utf-8 -*-
"""P0-09: открытие OGG, stale-result и маршрутизация из дерева."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.qt_support import qapp
from tests.support import SRC  # noqa: F401

from sdk import FileOpenHandler, TabSpec
from sdk.contracts.paths import AppPaths
from sdk.features.documents import EffectiveBytes, EffectiveText
from app.paths import PathsAdapter
from ui.bus import CommandBus, EventBus
from ui.platform.sdk_bridge import build_module_context
from ui.platform.theme import theme_service
from ui.platform_api import PlatformApi

from modules.ogg_editor import module as ogg_module
from modules.ogg_editor.explorer import (
    NAME_COLUMN,
    OggExplorerWindow,
    SoundOpenHandler,
)
from modules.ogg_editor.module import OggEditorModule

_app = qapp()


class _Sub:
    def unsubscribe(self):
        pass


class _Events:
    def subscribe(self, _name, _callback):
        return _Sub()


class _Ui:
    def __init__(self):
        self.forest = None
        self.status_log = {}
        self.logs = []

    def workspace_forest(self):
        return self.forest

    def project_overlay(self):
        return None

    def is_project_active(self):
        return True

    def theme_color(self, name, fallback=None):
        return theme_service().token(name, fallback)

    def open_window(self, _spec, _window):
        return True

    def read_effective_text(self, path):
        target = Path(path)
        if target.is_file():
            return EffectiveText(
                text=target.read_text(encoding="utf-8", errors="replace"),
                has_draft=False,
                exists=True,
            )
        return EffectiveText(text="", has_draft=False, exists=False)

    def read_effective_bytes(self, path):
        target = Path(path)
        if target.is_file():
            return EffectiveBytes(
                data=target.read_bytes(),
                has_draft=False,
                exists=True,
            )
        return EffectiveBytes(data=b"", has_draft=False, exists=False)

    def project_asset_drafts(self):
        return ()

    def set_editor_tab_dirty(self, _tab_id, _dirty):
        pass

    def save_project_now(self):
        return 0

    def current_file_request_id(self):
        return 0

    def set_status(self, message, _timeout=0):
        self.status = message

    def copy_to_clipboard(self, text):
        self.clipboard = text

    def show_error(self, text):
        self.error = text

    def log(self, message):
        self.logs.append(str(message))

    def log_status(self, key, message):
        self.status_log[str(key)] = str(message)


class _Ctx:
    def __init__(self, tasks):
        root = Path(__file__).resolve().parent
        self.ui = _Ui()
        self.events = _Events()
        self.tasks = tasks
        self.services = None
        self.documents = self.ui
        self.items = self.services
        self.projects = self.ui
        self.paths = PathsAdapter(
            AppPaths(
                app_dir=root,
                generated_dir=root / "generated",
                projects_dir=root / "projects",
            )
        )

    def log(self, message):
        self.ui.log(message)


class _DeferredHandle:
    def __init__(self):
        self.cancelled = False

    def cancel(self):
        self.cancelled = True


class _DeferredTasks:
    """Откладывает выполнение и возвращает отменяемый handle."""

    def __init__(self):
        self.jobs = []

    def run(self, fn, on_done=None, on_log=None, **kwargs):
        handle = _DeferredHandle()
        self.jobs.append(
            {
                "fn": fn,
                "on_done": on_done,
                "kwargs": kwargs,
                "handle": handle,
            }
        )
        return handle

    def result(self, index):
        job = self.jobs[index]
        return job["fn"](lambda _message: None)

    def deliver(self, index, result, error=None):
        self.jobs[index]["on_done"](result, error)

    def complete(self, index):
        self.deliver(index, self.result(index))


class _TreeNamesMixin:
    @staticmethod
    def tree_names(window):
        return {
            window.tree.topLevelItem(index).text(NAME_COLUMN)
            for index in range(window.tree.topLevelItemCount())
        }


class _GraphCapability:
    def register_contributor(self, _contributor):
        return SimpleNamespace(unsubscribe=lambda: None)

    def unregister_contributor(self, _handle):
        pass


class _Commands:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def execute(self, name, *args):
        self.calls.append((name, args))
        return self.result


class OggOpenResultTest(unittest.TestCase):
    def test_sound_open_handler_returns_command_result(self):
        path = Path("C:/game/gamedata/sounds/weapon/shot.ogg")
        for result in (True, False):
            commands = _Commands(result)
            api = SimpleNamespace(commands=commands)
            handler = SoundOpenHandler(object())

            self.assertIs(handler.open(path, api), result)
            self.assertEqual(
                commands.calls,
                [("ogg_editor.open", (path,))],
            )

    def test_module_open_file_returns_real_open_tab_result(self):
        input_path = Path("a.ogg")
        opened_calls = []
        widgets = []
        result = [True]

        def open_tab(spec, widget):
            opened_calls.append(spec)
            widgets.append(widget)
            return result[0]

        ctx = SimpleNamespace(
            paths=SimpleNamespace(key=lambda path: str(path).lower()),
            ui=SimpleNamespace(
                open_tab=open_tab,
                current_file_request_id=lambda: 0,
            ),
        )
        module = OggEditorModule()
        module.ctx = ctx
        module._tabs = {}

        class Tab:
            def __init__(self, *_args):
                self.disposed = False

            def dispose(self):
                self.disposed = True

        with patch.object(ogg_module, "OggEditorTab", Tab):
            self.assertTrue(module.open_file(input_path))
            self.assertFalse(module.open_file(Path("a.txt")))
            self.assertEqual(len(opened_calls), 1)

            result[0] = False
            self.assertFalse(module.open_file(Path("b.ogg")))
            self.assertEqual(len(opened_calls), 2)
            self.assertEqual(len(module._tabs), 1)
            self.assertFalse(widgets[0].disposed)
            self.assertTrue(widgets[1].disposed)

    def test_tree_action_opens_through_router(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            paths = SimpleNamespace(projects_dir=root, app_dir=root)
            events = EventBus()
            commands = CommandBus()
            api = PlatformApi(events, commands, None, object(), paths)
            ctx = build_module_context(
                SimpleNamespace(id="ogg_editor", name="OGG"),
                sdk_version="0.1.0",
                events=events,
                commands=commands,
                ui=api,
                tasks=None,
                services=object(),
                paths=paths,
            )
            ctx.capabilities.provide(
                "section.graph",
                "1.0.0",
                _GraphCapability(),
            )
            module = OggEditorModule()
            module.init(ctx)
            module.register(ctx)
            try:
                actions = {
                    entry[0]: entry[1] for entry in api.context_actions
                }
                action = actions["Открыть в редакторе .ogg"]
                routed = []

                def fake_open(
                    path,
                    _api,
                    context="view",
                    raw=False,
                ):
                    routed.append((Path(path), context, bool(raw)))
                    return True

                original = api.router.open
                api.router.open = fake_open
                try:
                    sound = Path(
                        "C:/game/gamedata/sounds/weapon/shot.ogg"
                    )
                    action(sound)
                finally:
                    api.router.open = original

                self.assertEqual(routed, [(sound, "view", False)])
            finally:
                module.deactivate(ctx)
                ctx.registrations.dispose()

    def test_platform_open_tab_carries_active_request_id(self):
        events = EventBus()
        commands = CommandBus()
        api = PlatformApi(events, commands, None, None, None)
        open_calls = []

        class Editor:
            def open_tab(
                self,
                tab_id,
                title,
                widget,
                source_path=None,
                request_id=0,
                owner=None,
            ):
                open_calls.append(
                    (tab_id, source_path, request_id, owner)
                )
                return True

            def set_tab_close_policy(self, *_args):
                pass

        api.window = SimpleNamespace(editor=Editor())

        class TabHandler(FileOpenHandler):
            contexts = ("view",)
            priority = 100
            handler_id = "tab_handler"

            def can_open(self, path):
                return True

            def open(self, path, api):
                return api.open_tab(
                    TabSpec(
                        id="ogg.tab",
                        title="Sound",
                        owner="ogg_editor",
                        source_path=Path(path),
                    ),
                    object(),
                    owner="ogg_editor",
                )

        api.router.register(TabHandler(), owner="ogg_editor")
        path = Path("C:/game/gamedata/sounds/shot.ogg")
        self.assertTrue(
            api.open_document(path, context="view", line=42)
        )
        self.assertEqual(len(open_calls), 1)
        self.assertEqual(open_calls[0][0], "ogg.tab")
        self.assertEqual(open_calls[0][1], path)
        self.assertTrue(open_calls[0][2] > 0)
        self.assertEqual(open_calls[0][3], "ogg_editor")


class OggExplorerStaleResultTest(_TreeNamesMixin, unittest.TestCase):
    def test_reload_replaces_scan_and_ignores_stale_result(self):
        with tempfile.TemporaryDirectory() as d:
            game = Path(d) / "gamedata"
            sounds = game / "sounds"
            sounds.mkdir(parents=True)
            old_path = sounds / "old.ogg"
            old_path.write_bytes(b"x")

            tasks = _DeferredTasks()
            ctx = _Ctx(tasks)
            window = OggExplorerWindow(
                ctx,
                on_open=lambda _path: None,
                on_add=lambda: None,
            )
            try:
                window.set_game_root(game)
                self.assertEqual(len(tasks.jobs), 1)
                first_key = tasks.jobs[0]["kwargs"]["operation_key"]
                self.assertTrue(first_key.startswith("ogg_editor.scan:"))
                old_result = tasks.result(0)

                old_path.unlink()
                new_path = sounds / "new.ogg"
                new_path.write_bytes(b"x")
                window.reload()

                self.assertEqual(len(tasks.jobs), 2)
                second_key = tasks.jobs[1]["kwargs"]["operation_key"]
                self.assertNotEqual(first_key, second_key)
                self.assertTrue(tasks.jobs[0]["handle"].cancelled)
                self.assertTrue(tasks.jobs[1]["kwargs"]["title"])

                # Завершение старой операции не должно применить
                # устаревшее дерево.
                tasks.deliver(0, old_result)
                self.assertEqual(self.tree_names(window), set())

                tasks.complete(1)
                self.assertEqual(self.tree_names(window), {"new.ogg"})
            finally:
                window.close()

    def test_filter_revision_ignores_stale_filter_result(self):
        with tempfile.TemporaryDirectory() as d:
            game = Path(d) / "gamedata"
            sounds = game / "sounds"
            sounds.mkdir(parents=True)
            (sounds / "a.ogg").write_bytes(b"x")
            (sounds / "b.ogg").write_bytes(b"x")

            tasks = _DeferredTasks()
            ctx = _Ctx(tasks)
            window = OggExplorerWindow(
                ctx,
                on_open=lambda _path: None,
                on_add=lambda: None,
            )
            try:
                window.set_game_root(game)
                tasks.complete(0)
                self.assertEqual(
                    self.tree_names(window),
                    {"a.ogg", "b.ogg"},
                )

                window.filter_edit.setText("a.ogg")
                window._run_filter()
                self.assertEqual(len(tasks.jobs), 2)
                stale_result = tasks.result(1)

                window.filter_edit.setText("b.ogg")
                window._run_filter()
                self.assertEqual(len(tasks.jobs), 3)
                self.assertTrue(tasks.jobs[1]["handle"].cancelled)
                self.assertNotEqual(
                    tasks.jobs[1]["kwargs"]["operation_key"],
                    tasks.jobs[2]["kwargs"]["operation_key"],
                )

                tasks.deliver(1, stale_result)
                self.assertEqual(
                    self.tree_names(window),
                    {"a.ogg", "b.ogg"},
                )

                tasks.complete(2)
                self.assertEqual(self.tree_names(window), {"b.ogg"})
            finally:
                window.close()


if __name__ == "__main__":
    unittest.main()
