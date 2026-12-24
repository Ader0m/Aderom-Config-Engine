# -*- coding: utf-8 -*-
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tests.support import SRC  # noqa: F401

from sdk.contracts import FileOpened, FileOpenFailed, TreeReady
from sdk import FileOpenHandler, ForestRef
from sdk.features.documents import EffectiveText
from sdk.features.projects import ProjectSetting, ProjectSettingChoice
from sdk.contracts.events import Events
from sdk.features.documents import ResolvedSection, ResolvedSectionValue
from ui.bus import EventBus
from ui.file_open_router import TextEditorHandler
from ui.platform.operations import DONE, FAILED, RUNNING, OperationRegistry
from ui.platform_api import PlatformApi
from app.patching.models import PreviewItem
from app.projects import ProjectService


def _field_sections(section, key, value):
    return (
        ResolvedSection(
            str(section),
            (),
            (
                ResolvedSectionValue(
                    str(key),
                    str(value),
                    str(section),
                    "",
                    (str(section),),
                ),
            ),
        ),
    )


class FakeEvents:
    def __init__(self):
        self._subscribers = {}

    def subscribe(self, name, callback):
        self._subscribers.setdefault(name, []).append(callback)
        return None

    def publish(self, name, payload=None):
        for callback in self._subscribers.get(name, ()):
            callback(payload)

    def dispatch(self, name, payload=None):
        return False


class FakeCommands:
    def __init__(self):
        self._handlers = {}

    def register(self, name, handler):
        self._handlers[name] = handler

    def execute(self, name, *args, **kwargs):
        return self._handlers[name](*args, **kwargs)


class FakeWidget:
    def __init__(self):
        self.lines = []

    def goto_line(self, line_number):
        self.lines.append(line_number)


class FakeEditor:
    def __init__(self):
        self.widget = FakeWidget()
        self.tabs = {"ui.editor": self.widget}
        self.dirty = {}
        self.current = self.widget
        self.busy = False
        self.tab_busy = set()
        self.calls = []
        self.clean_paths = []

    def currentWidget(self):
        return self.current

    def get_tab(self, tab_id):
        return self.tabs.get(tab_id)

    def owner_of(self, tab_id):
        return ""

    def can_manage_tab(self, tab_id, owner=None):
        return True

    def set_tab_dirty(self, tab_id, dirty, owner=None):
        self.dirty[tab_id] = bool(dirty)

    def mark_tab_clean(self, tab_id):
        self.dirty[tab_id] = False

    def mark_clean(self, path, text=None):
        self.clean_paths.append(Path(path))

    def mark_clean_many(self, saved_texts, edit_states=None):
        for path in saved_texts:
            self.clean_paths.append(Path(path))
        return len(saved_texts)

    def edit_states(self):
        return {}

    def setCurrentWidget(self, widget):
        self.current = widget

    def set_current_tab(self, tab_id):
        widget = self.tabs.get(str(tab_id))
        if widget is None:
            return False
        self.current = widget
        return True

    def set_editable(self, editable):
        self.calls.append(("editable", bool(editable)))

    def set_busy(self, busy):
        self.busy = bool(busy)
        self.calls.append(("busy", bool(busy)))

    def set_tab_busy(self, tab_id, busy, owner=None):
        if busy:
            self.tab_busy.add(str(tab_id))
        else:
            self.tab_busy.discard(str(tab_id))

    def open_paths(self):
        return []

    def resolved_tabs(self):
        return []

    def clear_tab_busy(self):
        self.tab_busy.clear()


class FakeStatusBar:
    def showMessage(self, *_args, **_kwargs):
        pass


class FakeWindow:
    def __init__(self):
        self.editor = FakeEditor()

    def log(self, _message):
        pass

    def log_status(self, _key, _message):
        pass

    def statusBar(self):
        return FakeStatusBar()

    def setWindowTitle(self, _title):
        pass


class PublishingHandler(FileOpenHandler):
    """Имитация обработчика шины: публикует FILE_OPENED после открытия."""

    def __init__(self, events):
        self._events = events

    def can_open(self, path):
        return True

    def open(self, path, api):
        api.events.publish(
            Events.FILE_OPENED,
            FileOpened(path=Path(path), tab_id="ui.editor"),
        )
        return True


class SilentHandler(FileOpenHandler):
    """Открывает файл, не публикуя событие (для проверки pending-навигации)."""

    def can_open(self, path):
        return True

    def open(self, path, api):
        return True


class RecordingHandler(FileOpenHandler):
    """Запоминает вызовы и умеет открывать только в своих контекстах."""

    def __init__(self, contexts=("view",)):
        self.contexts = tuple(contexts)
        self.calls = []

    def can_open(self, path):
        return True

    def open(self, path, api):
        self.calls.append(Path(path))
        return True


class _QueuedTasks:
    """Откладывает выполнение работы до явного complete()."""

    def __init__(self):
        self.jobs = []

    def run(self, fn, on_done=None, on_log=None, **kwargs):
        self.jobs.append((fn, on_done, kwargs))
        return None

    def complete(self, index=0):
        fn, on_done, _kwargs = self.jobs[index]
        try:
            result = fn(lambda _message: None)
        except Exception as exc:
            on_done(None, exc)
            return
        on_done(result, None)


class _EventEditor(FakeEditor):
    """Редактор, публикующий FILE_OPENED как EditorTabs."""

    def __init__(self, events):
        super().__init__()
        self.events = events
        self.open_calls = []

    def open_file(self, path, text=None, request_id=0,
                  baseline_text=None, change_ranges=None):
        self.open_calls.append((Path(path), text, request_id))
        self.events.publish(
            Events.FILE_OPENED,
            FileOpened(
                path=Path(path),
                tab_id="ui.editor",
                request_id=request_id,
            ),
        )
        return True


class PlatformApiTest(unittest.TestCase):
    def test_open_document_passes_context_to_router(self):
        events = FakeEvents()
        commands = FakeCommands()
        api = PlatformApi(events, commands, None, None, None)
        view = RecordingHandler(contexts=("view",))
        default = RecordingHandler()
        api.router.register(view, owner="mod_a")
        api.router.set_default(default)

        self.assertTrue(
            api.open_document(Path("a.ltx"), context="view")
        )
        self.assertEqual(view.calls, [Path("a.ltx")])
        self.assertEqual(default.calls, [])

        self.assertTrue(
            api.open_document(Path("a.ltx"), context="edit")
        )
        self.assertEqual(view.calls, [Path("a.ltx")])
        self.assertEqual(default.calls, [Path("a.ltx")])

    def test_open_document_rejects_unknown_context(self):
        api = PlatformApi(FakeEvents(), FakeCommands(), None, None, None)
        self.assertFalse(
            api.open_document(Path("a.ltx"), context="unknown")
        )

    def test_file_opened_uses_tab_id_not_current_widget(self):
        events = FakeEvents()
        commands = FakeCommands()
        api = PlatformApi(events, commands, None, None, None)
        window = FakeWindow()
        target = FakeWidget()
        other = FakeWidget()
        window.editor.tabs["a"] = target
        window.editor.current = other
        api.window = window

        path = Path("a.ltx")
        api._queue_file_action(path, "line", 77)
        events.publish(
            Events.FILE_OPENED,
            FileOpened(path=path, tab_id="a"),
        )

        self.assertEqual(target.lines, [77])
        self.assertEqual(other.lines, [])

    def test_open_document_line_applies_pending_navigation(self):
        events = FakeEvents()
        commands = FakeCommands()
        api = PlatformApi(events, commands, None, None, None)
        api.window = FakeWindow()
        api.router.set_default(PublishingHandler(events))

        path = Path("a.ltx")
        self.assertTrue(
            api.open_document(path, context="view", line=42)
        )

        self.assertEqual(api.window.editor.widget.lines, [42])
        self.assertEqual(api._pending_file_actions, {})

    def test_sync_prebuild_operation_updates_registry(self):
        status = {
            "state": "running",
            "done": 1,
            "total": 4,
            "error": None,
        }
        stopped = []
        services = SimpleNamespace(
            prebuild=SimpleNamespace(
                status=lambda: status,
                stop=lambda: stopped.append(True),
            ),
        )
        api = PlatformApi(
            FakeEvents(),
            FakeCommands(),
            None,
            services,
            None,
        )

        api.sync_prebuild_operation()
        snapshot = api.operation_snapshot("vfs.prebuild")
        self.assertIsNotNone(snapshot)
        self.assertEqual(snapshot.state, "running")
        self.assertEqual((snapshot.done, snapshot.total), (1, 4))

        self.assertTrue(api.cancel_operation("vfs.prebuild"))
        self.assertEqual(stopped, [True])

        status.update(state="done", done=4)
        api.sync_prebuild_operation()
        done_snapshot = api.operation_snapshot("vfs.prebuild")
        self.assertEqual(done_snapshot.state, "done")

        # Повторный тик с тем же статусом не пересобирает операцию.
        api.sync_prebuild_operation()
        self.assertIs(
            api.operation_snapshot("vfs.prebuild"),
            done_snapshot,
        )

    def test_rejected_show_raw_text_does_not_claim_request_id(self):
        events = FakeEvents()
        commands = FakeCommands()
        api = PlatformApi(events, commands, None, None, None)
        api.window = FakeWindow()
        api.window.editor.can_manage_tab = (
            lambda tab_id, owner=None: owner != "mod_x"
        )
        path = Path("a.ltx")
        api._queue_file_action(path, "line", 7)

        with patch.object(
            api,
            "_resolve_file_request_id",
            wraps=api._resolve_file_request_id,
        ) as resolver:
            self.assertFalse(
                api.show_raw_text(
                    "[foreign]\n",
                    "Foreign",
                    source_path=path,
                    tab_id="base.raw:a.ltx",
                    owner="mod_x",
                )
            )
            resolver.assert_not_called()

        self.assertEqual(len(api._pending_file_actions), 1)

    def test_open_document_raw_at_line_bypasses_module_handlers(self):
        events = FakeEvents()
        commands = FakeCommands()
        api = PlatformApi(events, commands, None, None, None)
        api.window = FakeWindow()
        api.router.set_default(PublishingHandler(events))

        class ResolvingHandler(FileOpenHandler):
            priority = 100

            def can_open(self, path):
                return True

            def open(self, path, api):
                raise AssertionError("module handler must be bypassed")

        api.router.register(ResolvingHandler())

        path = Path("a.xml")
        self.assertTrue(
            api.open_document(
                path,
                context="edit",
                raw=True,
                line=42,
            )
        )
        self.assertEqual(api.window.editor.widget.lines, [42])
        self.assertEqual(api._pending_file_actions, {})

    def test_failed_open_cancels_pending_navigation(self):
        events = FakeEvents()
        commands = FakeCommands()
        api = PlatformApi(events, commands, None, None, None)
        api.window = FakeWindow()

        class FailingHandler(FileOpenHandler):
            def can_open(self, path):
                return True

            def open(self, path, api):
                api.events.publish(
                    Events.FILE_OPEN_FAILED,
                    FileOpenFailed(path=Path(path)),
                )
                return True

        api.router.set_default(FailingHandler())

        path = Path("a.ltx")
        self.assertTrue(
            api.open_document(path, context="view", line=42)
        )

        self.assertEqual(api.window.editor.widget.lines, [])
        self.assertEqual(api._pending_file_actions, {})

    def test_navigation_waits_for_matching_path(self):
        events = FakeEvents()
        commands = FakeCommands()
        api = PlatformApi(events, commands, None, None, None)
        api.window = FakeWindow()
        api.router.set_default(SilentHandler())
        path = Path("a.ltx")
        other = Path("b.ltx")

        self.assertTrue(
            api.open_document(path, context="view", line=42)
        )
        # Событие о другом файле не должно применить навигацию.
        events.publish(
            Events.FILE_OPENED,
            FileOpened(path=other, tab_id="ui.editor"),
        )
        self.assertEqual(api.window.editor.widget.lines, [])
        self.assertTrue(
            any(
                Path(record[0]).name == path.name
                for record in api._pending_file_actions.values()
            ),
            api._pending_file_actions,
        )

        events.publish(
            Events.FILE_OPENED,
            FileOpened(path=path, tab_id="ui.editor"),
        )
        self.assertEqual(api.window.editor.widget.lines, [42])
        self.assertEqual(api._pending_file_actions, {})

    def test_async_text_open_applies_deferred_navigation_by_request_id(self):
        events = FakeEvents()
        tasks = _QueuedTasks()
        api = PlatformApi(events, FakeCommands(), tasks, None, None)
        window = FakeWindow()
        editor = _EventEditor(events)
        window.editor = editor
        api.window = window
        api.read_effective_text = lambda _path: EffectiveText(
            text="text",
            has_draft=False,
            exists=True,
        )
        api.router.set_default(TextEditorHandler(editor))
        path = Path("a.ltx")

        self.assertTrue(
            api.open_document(path, context="view", line=42)
        )
        self.assertEqual(editor.open_calls, [])
        self.assertEqual(api.current_file_request_id(), 0)
        request_id = list(api._pending_file_actions)[0]

        tasks.complete(0)

        self.assertEqual(editor.open_calls, [(path, "text", request_id)])
        self.assertEqual(editor.widget.lines, [42])
        self.assertEqual(api._pending_file_actions, {})

    def test_async_text_open_keeps_request_ids_for_same_path(self):
        events = FakeEvents()
        tasks = _QueuedTasks()
        api = PlatformApi(events, FakeCommands(), tasks, None, None)
        window = FakeWindow()
        editor = _EventEditor(events)
        window.editor = editor
        api.window = window
        api.read_effective_text = lambda _path: EffectiveText(
            text="text",
            has_draft=False,
            exists=True,
        )
        api.router.set_default(TextEditorHandler(editor))
        path = Path("a.ltx")

        self.assertTrue(
            api.open_document(path, context="view", line=42)
        )
        self.assertTrue(
            api.open_document(path, context="view", line=77)
        )
        first_id, second_id = list(api._pending_file_actions)

        # Второй запрос завершился раньше первого: навигация должна
        # примениться именно к нему, не забрав чужой pending.
        tasks.complete(1)
        self.assertEqual(editor.widget.lines, [77])
        self.assertIn(first_id, api._pending_file_actions)
        self.assertNotIn(second_id, api._pending_file_actions)

        tasks.complete(0)
        self.assertEqual(editor.widget.lines, [77, 42])
        self.assertEqual(api._pending_file_actions, {})

    def test_async_text_read_error_publishes_failed_for_own_request(self):
        events = FakeEvents()
        tasks = _QueuedTasks()
        api = PlatformApi(events, FakeCommands(), tasks, None, None)
        window = FakeWindow()
        editor = _EventEditor(events)
        window.editor = editor
        api.window = window
        def unreadable(_path):
            raise OSError("unreadable")

        api.read_effective_text = unreadable
        api.router.set_default(TextEditorHandler(editor))
        failed = []
        events.subscribe(Events.FILE_OPEN_FAILED, failed.append)
        path = Path("a.ltx")

        self.assertTrue(
            api.open_document(path, context="view", line=42)
        )
        self.assertTrue(
            api.open_document(path, context="view", line=77)
        )
        first_id, second_id = list(api._pending_file_actions)

        tasks.complete(1)

        self.assertEqual(len(failed), 1)
        self.assertIsInstance(failed[0], FileOpenFailed)
        self.assertEqual(failed[0].request_id, second_id)
        self.assertIn("unreadable", failed[0].reason)
        self.assertIn(first_id, api._pending_file_actions)
        self.assertNotIn(second_id, api._pending_file_actions)
        self.assertEqual(editor.open_calls, [])
        self.assertEqual(editor.widget.lines, [])

    def test_request_open_without_line_does_not_add_navigation(self):
        events = FakeEvents()
        commands = FakeCommands()
        api = PlatformApi(events, commands, None, None, None)
        api.window = FakeWindow()
        api.router.set_default(PublishingHandler(events))

        path = Path("a.ltx")
        self.assertTrue(api.open_document(path, context="view"))

        self.assertEqual(api._pending_file_actions, {})
        self.assertEqual(api.window.editor.widget.lines, [])

    def test_each_open_request_gets_its_own_request_id(self):
        events = FakeEvents()
        commands = FakeCommands()
        api = PlatformApi(events, commands, None, None, None)
        api.window = FakeWindow()

        class RequestAwareHandler(FileOpenHandler):
            def __init__(self):
                self.ids = []

            def can_open(self, path):
                return True

            def open(self, path, api):
                request_id = api.current_file_request_id()
                self.ids.append(request_id)
                api.events.publish(
                    Events.FILE_OPENED,
                    FileOpened(
                        path=Path(path),
                        tab_id="ui.editor",
                        request_id=request_id,
                    ),
                )
                return True

        handler = RequestAwareHandler()
        api.router.set_default(handler)
        path = Path("a.ltx")

        self.assertTrue(
            api.open_document(path, context="view", line=42)
        )
        self.assertTrue(
            api.open_document(path, context="view", line=77)
        )

        self.assertEqual(handler.ids, [1, 2])
        self.assertEqual(api.window.editor.widget.lines, [42, 77])
        self.assertEqual(api._pending_file_actions, {})

    def test_two_pending_requests_for_same_path_are_independent(self):
        events = FakeEvents()
        api = PlatformApi(events, FakeCommands(), None, None, None)
        api.window = FakeWindow()
        api.router.set_default(SilentHandler())
        path = Path("a.ltx")

        self.assertTrue(
            api.open_document(path, context="view", line=42)
        )
        self.assertTrue(
            api.open_document(path, context="view", line=77)
        )
        first_id, second_id = list(api._pending_file_actions)

        events.publish(
            Events.FILE_OPENED,
            FileOpened(path=path, tab_id="ui.editor", request_id=second_id),
        )
        self.assertEqual(api.window.editor.widget.lines, [77])
        self.assertIn(first_id, api._pending_file_actions)

        events.publish(
            Events.FILE_OPENED,
            FileOpened(path=path, tab_id="ui.editor", request_id=first_id),
        )
        self.assertEqual(api.window.editor.widget.lines, [77, 42])
        self.assertEqual(api._pending_file_actions, {})

    def test_failed_open_publishes_request_id_and_cancels_it(self):
        events = FakeEvents()
        api = PlatformApi(events, FakeCommands(), None, None, None)
        api.window = FakeWindow()
        seen = []
        events.subscribe(Events.FILE_OPEN_FAILED, seen.append)
        path = Path("missing.ltx")

        self.assertFalse(
            api.open_document(path, context="view", line=10)
        )

        self.assertEqual(len(seen), 1)
        self.assertIsInstance(seen[0], FileOpenFailed)
        self.assertGreater(seen[0].request_id, 0)
        self.assertEqual(api._pending_file_actions, {})
        self.assertEqual(api._pending_file_request_ids, {})

    def test_notify_failed_fills_request_id(self):
        events = FakeEvents()
        api = PlatformApi(events, FakeCommands(), None, None, None)
        api.window = FakeWindow()
        seen = []
        events.subscribe(Events.FILE_OPEN_FAILED, seen.append)
        path = Path("broken.xml")
        request_id = api._queue_file_action(path, "line", 5)

        api.notify_file_open_failed(path, "broken")

        self.assertEqual(seen[0].request_id, request_id)
        self.assertEqual(api._pending_file_actions, {})

    def test_request_tab_focuses_existing_tab(self):
        api = PlatformApi(FakeEvents(), FakeCommands(), None, None, None)
        api.window = FakeWindow()
        other = FakeWidget()
        api.window.editor.tabs["other"] = other

        self.assertTrue(api.request_tab("other"))
        self.assertIs(api.window.editor.current, other)
        self.assertFalse(api.request_tab("missing"))

    def test_request_window_falls_back_to_window_manager(self):
        api = PlatformApi(FakeEvents(), FakeCommands(), None, None, None)
        focused = []

        class Windows:
            def focus(self, key):
                focused.append(key)
                return key == "known"

        api._window_manager = Windows()

        self.assertTrue(api.request_window("known"))
        self.assertFalse(api.request_window("missing"))
        self.assertEqual(focused, ["known", "missing"])

    def test_open_document_dispatches_interceptable_action(self):
        events = EventBus()
        api = PlatformApi(events, FakeCommands(), None, None, None)
        seen = []
        api.register_action_handler(
            Events.UI_FILE_OPEN_REQUESTED,
            lambda path: seen.append(Path(path)) or True,
        )

        self.assertTrue(api.open_document(Path("a.ltx"), context="view"))
        self.assertEqual(seen, [Path("a.ltx")])

    def test_old_open_entries_are_removed(self):
        api = PlatformApi(FakeEvents(), FakeCommands(), None, None, None)
        for name in (
            "request_file_open",
            "request_open_file",
            "request_open_file_raw",
            "request_open_file_at_line",
            "request_open_file_with_search",
            "request_open_file_raw_at_line",
            "request_open_file_raw_with_search",
        ):
            self.assertFalse(hasattr(api, name), name)


    def test_project_activation_locks_tabs_and_marks_busy(self):
        with tempfile.TemporaryDirectory() as d:
            paths = SimpleNamespace(
                projects_dir=Path(d) / "projects",
                app_dir=Path(d),
            )
            api = PlatformApi(
                FakeEvents(),
                FakeCommands(),
                None,
                None,
                paths,
            )
            api.window = FakeWindow()
            api.project.create("busy", save_mode="root")

            api._begin_project_activation()
            self.assertTrue(api.window.editor.busy)

            api._end_project_activation()
            self.assertFalse(api.window.editor.busy)
            self.assertEqual(
                api.window.editor.calls,
                [
                    ("editable", False),
                    ("busy", True),
                    ("editable", True),
                    ("busy", False),
                ],
            )


    def test_busy_marks_are_cleared_without_active_project(self):
        with tempfile.TemporaryDirectory() as d:
            paths = SimpleNamespace(
                projects_dir=Path(d) / "projects",
                app_dir=Path(d),
            )
            api = PlatformApi(
                FakeEvents(),
                FakeCommands(),
                None,
                None,
                paths,
            )
            api.window = FakeWindow()
            api.window.editor.set_tab_busy("stale.tab", True)

            api._end_project_activation()

            self.assertFalse(api.window.editor.busy)
            self.assertEqual(api.window.editor.tab_busy, set())


class ProjectDialogsRequireTreeTest(unittest.TestCase):
    def _api(self, root):
        api = PlatformApi(
            FakeEvents(),
            FakeCommands(),
            None,
            None,
            SimpleNamespace(
                projects_dir=Path(root) / "projects",
                app_dir=Path(root),
            ),
        )
        api.window = FakeWindow()
        errors = []
        api.show_error = errors.append
        return api, errors

    def test_create_project_requires_built_tree(self):
        with tempfile.TemporaryDirectory() as d:
            api, errors = self._api(d)

            api.create_project()

            self.assertEqual(
                errors,
                ["Дерево не построено: дождитесь окончания сборки."],
            )
            self.assertFalse(api.project.is_active)

    def test_load_project_requires_built_tree(self):
        with tempfile.TemporaryDirectory() as d:
            api, errors = self._api(d)

            api.load_project()

            self.assertEqual(
                errors,
                ["Дерево не построено: дождитесь окончания сборки."],
            )
            self.assertFalse(api.project.is_active)


class ProjectSettingPlatformTest(unittest.TestCase):
    def test_register_read_and_persist_module_setting(self):
        with tempfile.TemporaryDirectory() as d:
            paths = SimpleNamespace(
                projects_dir=Path(d) / "projects",
                app_dir=Path(d),
            )
            api = PlatformApi(
                FakeEvents(),
                FakeCommands(),
                None,
                None,
                paths,
            )
            api.project.create("settings", save_mode="root")

            setting = ProjectSetting(
                key="test.mode",
                label="Режим",
                kind="choice",
                default="override",
                choices=(
                    ProjectSettingChoice("override", "Override"),
                    ProjectSettingChoice("merge", "Merge"),
                ),
            )

            self.assertTrue(api.register_project_setting(setting))
            self.assertEqual(
                api.project_setting(setting.key),
                "override",
            )

            self.assertTrue(
                api.set_project_setting(setting.key, "merge")
            )
            self.assertEqual(
                api.project.module_setting(setting.key),
                "merge",
            )
            self.assertEqual(
                api.project_setting(setting.key),
                "merge",
            )

            self.assertFalse(
                api.set_project_setting("unknown.setting", 1)
            )
            self.assertTrue(
                api.unregister_project_setting(setting.key)
            )

    def test_module_title_uses_loader_manifest_name(self):
        with tempfile.TemporaryDirectory() as d:
            api = PlatformApi(
                FakeEvents(),
                FakeCommands(),
                None,
                None,
                SimpleNamespace(
                    projects_dir=Path(d) / "projects",
                    app_dir=Path(d),
                ),
            )
            record = SimpleNamespace(
                manifest=SimpleNamespace(name="Демо-модуль")
            )
            loader = SimpleNamespace(records={"demo": record})
            api.bind_module_loader(loader)

            self.assertEqual(api.module_title("demo"), "Демо-модуль")
            self.assertEqual(api.module_title("missing"), "missing")


class _RestoreResolver:
    def __init__(self):
        self.invalidations = 0

    def invalidate_cache(self):
        self.invalidations += 1


class _RestoreServices:
    def __init__(self):
        self.tree = self
        self.resolver = _RestoreResolver()
        self.resolve = SimpleNamespace(resolver=self.resolver)
        self.cache_control = SimpleNamespace(
            invalidate_paths=lambda roots: self.resolver.invalidate_cache(),
            invalidate_resolver_cache=self.resolver.invalidate_cache,
        )

    def add_virtual_file(self, forest, path, text):
        if path in forest.files:
            return False
        forest.files.append(Path(path))
        return True

    def remove_virtual_file(self, forest, path):
        if path not in forest.files:
            return False
        forest.files = [item for item in forest.files if item != path]
        return True


class _RestoreForest:
    def __init__(self):
        self.files = []
        self.xml_files = []


class TreeReadyPayloadTest(unittest.TestCase):
    def test_tree_ready_is_lightweight_and_sets_workspace(self):
        with tempfile.TemporaryDirectory() as d:
            events = FakeEvents()
            api = PlatformApi(
                events,
                FakeCommands(),
                None,
                None,
                SimpleNamespace(
                    projects_dir=Path(d) / "projects",
                    app_dir=Path(d),
                ),
            )
            forest = _RestoreForest()
            forest.cache_id = "forest-1"
            seen = []
            events.subscribe(Events.TREE_READY, seen.append)

            payload = api.publish_tree_ready(forest)

            ref = api.workspace_forest()
            self.assertIsInstance(ref, ForestRef)
            self.assertEqual(ref.cache_id, "forest-1")
            self.assertIs(api.workspace.forest, forest)
            self.assertIsInstance(payload, TreeReady)
            self.assertEqual(payload.cache_id, "forest-1")
            self.assertIsNotNone(payload.summary)
            self.assertEqual(payload.summary.roots, 0)
            self.assertFalse(hasattr(payload, "forest"))
            self.assertEqual(seen, [payload])

    def test_file_open_failed_is_published_by_platform(self):
        with tempfile.TemporaryDirectory() as d:
            events = FakeEvents()
            api = PlatformApi(
                events,
                FakeCommands(),
                None,
                None,
                SimpleNamespace(
                    projects_dir=Path(d) / "projects",
                    app_dir=Path(d),
                ),
            )
            seen = []
            events.subscribe(Events.FILE_OPEN_FAILED, seen.append)
            path = Path("gamedata/configs/items/test.xml")

            api.notify_file_open_failed(path, "broken")

            self.assertEqual(len(seen), 1)
            self.assertIsInstance(seen[0], FileOpenFailed)
            self.assertEqual(seen[0].path, path)
            self.assertEqual(seen[0].reason, "broken")


class TriggerActionIsolationTest(unittest.TestCase):
    def _api(self):
        return PlatformApi(
            EventBus(),
            FakeCommands(),
            None,
            None,
            None,
        )

    def test_callback_error_is_logged_and_does_not_escape(self):
        api = self._api()

        def fail():
            raise RuntimeError("action failed")

        self.assertFalse(api.trigger_action("demo.action", fail))
        log_text = "\n".join(api._log_buffer)
        self.assertIn("Ошибка действия demo.action", log_text)
        self.assertIn("RuntimeError", log_text)

        self.assertTrue(api.trigger_action("demo.action", lambda: True))

    def test_intercepted_action_does_not_call_callback(self):
        api = self._api()
        calls = []
        api.register_action_handler(
            "demo.action",
            lambda payload: calls.append("handler") or True,
            priority=10,
        )

        self.assertTrue(
            api.trigger_action(
                "demo.action",
                lambda: calls.append("callback"),
            )
        )
        self.assertEqual(calls, ["handler"])

    def test_intercepted_fallback_does_not_call_callback(self):
        api = self._api()
        calls = []
        api.register_action_handler(
            "ui.shortcut",
            lambda payload: calls.append("fallback") or True,
        )

        self.assertTrue(
            api.trigger_action(
                None,
                lambda: calls.append("callback"),
                fallback="ui.shortcut",
            )
        )
        self.assertEqual(calls, ["fallback"])


class ProjectVfsRestoreTest(unittest.TestCase):
    def test_loading_project_adds_and_removes_new_files(self):
        with tempfile.TemporaryDirectory() as d:
            events = FakeEvents()
            commands = FakeCommands()
            api = PlatformApi(events, commands, None, None, None)
            api.window = FakeWindow()
            api.services = _RestoreServices()
            api.workspace.set_forest(_RestoreForest())
            api.project = ProjectService(Path(d) / "projects")
            api.project.create("Proj")

            path = (
                Path(d)
                / "gamedata"
                / "configs"
                / "items"
                / "mod_item_base_~ace_p.ltx"
            )
            api.project.save_draft(path, "[item]\n")
            # Лес в этом тесте не пересобирается; фиксируем ревизию и
            # снимок, для которых он актуален, чтобы проверить именно
            # механизм добавления/удаления виртуальных файлов.
            api.project_overlay()
            api.workspace.forest.overlay_revision = str(
                api.project.content_revision
            )
            api.workspace.forest.cache_id = api.workspace.snapshot_id

            added, removed = api._restore_project_virtual_files()

            self.assertEqual((added, removed), (1, 0))
            self.assertIn(path, api.workspace.forest.files)
            self.assertEqual(api.services.resolver.invalidations, 1)

            api.project.remove_draft(path)
            api.project_overlay()
            api.workspace.forest.overlay_revision = str(
                api.project.content_revision
            )
            api.workspace.forest.cache_id = api.workspace.snapshot_id
            added, removed = api._restore_project_virtual_files()

            self.assertEqual((added, removed), (0, 1))
            self.assertNotIn(path, api.workspace.forest.files)
            self.assertEqual(api.services.resolver.invalidations, 2)


class ProjectRollbackTest(unittest.TestCase):
    def test_rollback_preview_item_removes_text_draft(self):
        with tempfile.TemporaryDirectory() as d:
            api = PlatformApi(FakeEvents(), FakeCommands(), None, None, None)
            api.window = FakeWindow()
            api.project = ProjectService(Path(d) / "projects")
            api.project.create("Proj")

            source = Path(d) / "gamedata" / "configs" / "a.ltx"
            source.parent.mkdir(parents=True)
            source.write_text("[a]\nx = 1\n", encoding="cp1251")
            api.project.update_draft(source, "[a]\nx = 2\n")

            item = PreviewItem(
                title=source.name,
                source_path=source,
                plan=None,
                generated=None,
                rollback_paths=(source,),
            )

            self.assertTrue(api.rollback_preview_item(item))

            self.assertIsNone(api.project.get_draft(source))
            self.assertTrue(api._patch_preview_ready)


class ResolvedDocumentPlatformTest(unittest.TestCase):
    def _api(self, root):
        events = FakeEvents()
        commands = FakeCommands()
        paths = SimpleNamespace(
            projects_dir=Path(root) / "projects",
            app_dir=Path(root),
        )
        api = PlatformApi(
            events,
            commands,
            _InlineTasks(),
            None,
            paths,
        )
        api.window = FakeWindow()
        api.project.create("documents", save_mode="root")
        api.workspace.set_forest(object())
        return api, events

    def test_line_edit_updates_document_and_project_draft(self):
        with tempfile.TemporaryDirectory() as d:
            api, _events = self._api(d)
            tab_id = "base.resolved:system.ltx"
            root_path = Path(d) / "system.ltx"
            root_path.write_text(
                "[sec]\nx = 1\n",
                encoding="cp1251",
            )
            owner = SimpleNamespace(path=root_path)
            self.assertTrue(
                api.update_resolved_draft(
                    tab_id,
                    root_path,
                    "[Res]system.ltx",
                    "[sec]\nx = 1\n",
                    "[sec]\nx = 1\n",
                    (owner, owner, owner),
                    sections=_field_sections("sec", "x", "1"),
                )
            )
            self.assertTrue(
                api.apply_resolved_line_edit(
                    tab_id,
                    "replace",
                    2,
                    "x = 9",
                )
            )

            document = api.resolved_document(tab_id)
            self.assertEqual(document.current_text, "[sec]\nx = 9\n")
            self.assertTrue(document.is_dirty)
            self.assertEqual(api.project.active.resolved_drafts, {})
            self.assertEqual(
                api.project.get_draft(root_path).current_text,
                "[sec]\nx = 9\n",
            )

    def test_resolved_edit_marks_patch_preview_stale(self):
        with tempfile.TemporaryDirectory() as d:
            api, _events = self._api(d)
            calls = []
            api._patch_preview_dialog = SimpleNamespace(
                set_stale=lambda stale, reason="": calls.append((stale, reason)),
            )
            api._patch_preview_stale = False
            tab_id = "base.resolved:system.ltx"

            api.update_resolved_draft(
                tab_id,
                Path(d) / "system.ltx",
                "[Res]system.ltx",
                "[sec]\nx = 1\n",
                "[sec]\nx = 1\n",
                (None, None, None),
                sections=_field_sections("sec", "x", "1"),
            )
            api.apply_resolved_line_edit(
                tab_id,
                "insert",
                2,
                "; note",
            )

            self.assertTrue(api._patch_preview_stale)
            self.assertTrue(calls)

    def test_update_with_line_edit_ignores_stale_full_text(self):
        with tempfile.TemporaryDirectory() as d:
            api, _events = self._api(d)
            tab_id = "base.resolved:system.ltx"

            api.update_resolved_draft(
                tab_id,
                Path(d) / "system.ltx",
                "[Res]system.ltx",
                "[sec]\nx = 1\n",
                "[sec]\nx = 1\n",
                (None, None, None),
                sections=_field_sections("sec", "x", "1"),
            )
            # Карточка присылает устаревший полный текст, но актуальную
            # строчную правку — должна примениться только она.
            from sdk.features.documents import ResolvedLineEdit

            self.assertTrue(
                api.update_resolved_draft(
                    tab_id,
                    Path(d) / "system.ltx",
                    "[Res]system.ltx",
                    "[sec]\nx = 1\n",
                    "[sec]\nx = 999\n",
                    (None, None, None),
                    line_edit=ResolvedLineEdit(
                        action="insert",
                        line_number=2,
                        text="; note",
                    ),
                    sections=_field_sections("sec", "x", "1"),
                )
            )
            self.assertEqual(
                api.resolved_document(tab_id).current_text,
                "[sec]\nx = 1\n; note\n",
            )

    def test_document_change_is_published(self):
        with tempfile.TemporaryDirectory() as d:
            api, events = self._api(d)
            tab_id = "base.resolved:system.ltx"
            api.update_resolved_draft(
                tab_id,
                Path(d) / "system.ltx",
                "[Res]system.ltx",
                "[sec]\nx = 1\n",
                "[sec]\nx = 1\n",
                (None, None, None),
                sections=_field_sections("sec", "x", "1"),
            )
            seen = []
            events.subscribe(
                Events.RESOLVED_DOCUMENT_CHANGED,
                lambda change: seen.append(change),
            )
            api.apply_resolved_line_edit(
                tab_id,
                "insert",
                2,
                "; note",
            )
            self.assertEqual(len(seen), 1)
            self.assertEqual(seen[0].tab_id, tab_id)
            self.assertIn("sec", seen[0].sections)

    def test_platform_has_no_item_domain_hooks(self):
        with tempfile.TemporaryDirectory() as d:
            api, _events = self._api(d)
            self.assertFalse(hasattr(api, "items"))
            self.assertFalse(hasattr(api, "item_entry"))
            self.assertFalse(
                hasattr(api, "open_item_card_at_cursor")
            )
            self.assertFalse(
                hasattr(api, "request_item_card_at_cursor")
            )

    def test_generic_editor_section_action_and_drop_mime(self):
        from sdk.ui import EditorSectionActionContext

        events = FakeEvents()
        commands = FakeCommands()
        api = PlatformApi(
            events,
            commands,
            None,
            None,
            None,
        )
        seen = []
        handle = api.register_editor_section_action(
            "Demo action",
            lambda context: seen.append(context) or True,
            shortcut="Ctrl+Shift+J",
            predicate=lambda context: context.section == "sec",
        )
        mime_handle = api.register_drop_mime(
            "application/x-demo+json"
        )
        self.assertTrue(api.accepts_drop_mime("application/x-demo+json"))
        self.assertIn(
            "application/x-demo+json",
            api.drop_mime_types,
        )

        visible = api.editor_section_actions_for(
            EditorSectionActionContext(
                tab_id="tab",
                section="sec",
                line_number=3,
                document_format="ltx",
            )
        )
        self.assertEqual([item[0] for item in visible], ["Demo action"])
        self.assertEqual(
            api.editor_section_actions_for(
                EditorSectionActionContext(
                    tab_id="tab",
                    section="other",
                )
            ),
            (),
        )
        self.assertTrue(visible[0][1]())
        self.assertEqual(
            [(item.tab_id, item.section, item.line_number)
             for item in seen],
            [("tab", "sec", 3)],
        )
        self.assertEqual(
            [item["key"] for item in api._shortcut_manager._registrations],
            ["Ctrl+Shift+J"],
        )

        self.assertTrue(handle.unsubscribe())
        self.assertTrue(mime_handle.unsubscribe())
        self.assertEqual(api.editor_section_actions_for(
            EditorSectionActionContext(tab_id="tab", section="sec")
        ), ())
        self.assertEqual(api._shortcut_manager._registrations, [])
        self.assertEqual(api.drop_mime_types, ())

    def test_editor_section_actions_isolate_predicate_and_handler_errors(self):
        from sdk.ui import EditorSectionActionContext

        api = PlatformApi(FakeEvents(), FakeCommands(), None, None, None)
        seen = []
        api.register_editor_section_action(
            "Broken predicate",
            lambda context: seen.append("broken") or True,
            predicate=lambda context: 1 / 0,
        )
        api.register_editor_section_action(
            "Broken handler",
            lambda context: 1 / 0,
        )
        api.register_editor_section_action(
            "Working",
            lambda context: seen.append(context.section) or True,
        )
        context = EditorSectionActionContext(tab_id="tab", section="sec")

        visible = api.editor_section_actions_for(context)
        self.assertEqual(
            [label for label, _callback in visible],
            ["Broken handler", "Working"],
        )
        self.assertFalse(
            api.run_editor_section_action("Broken handler", context)
        )
        self.assertIn("Ошибка действия редактора", api._log_buffer[-1])
        self.assertFalse(
            api.run_editor_section_action("Broken predicate", context)
        )
        self.assertTrue(api.run_editor_section_action("Working", context))
        self.assertEqual(seen, ["sec"])
        self.assertFalse(
            api.run_editor_section_action(
                "Working",
                EditorSectionActionContext(tab_id="tab", section=""),
            )
        )

    def test_editor_section_action_shortcut_runs_through_shortcut_manager(self):
        from sdk.ui import EditorSectionActionContext

        api = PlatformApi(FakeEvents(), FakeCommands(), None, None, None)
        context = EditorSectionActionContext(tab_id="tab", section="sec")
        seen = []
        registered = []
        original_register_shortcut = api.register_shortcut

        def spy_register_shortcut(*args, **kwargs):
            registered.append((args, kwargs))
            return original_register_shortcut(*args, **kwargs)

        api.register_shortcut = spy_register_shortcut
        handle = api.register_editor_section_action(
            "Shortcut action",
            lambda ctx: seen.append(ctx) or True,
            shortcut="Ctrl+Shift+K",
            predicate=lambda ctx: ctx.section == "sec",
            owner="demo",
        )

        self.assertEqual(len(registered), 1)
        self.assertEqual(registered[0][0][0], "Ctrl+Shift+K")
        self.assertEqual(registered[0][1]["scope"], "editor")
        self.assertEqual(registered[0][1]["owner"], "demo")
        registration = api._shortcut_manager._registrations[0]
        self.assertEqual(registration["key"], "Ctrl+Shift+K")
        self.assertEqual(registration["scope"], "editor")
        self.assertEqual(registration["owner"], "demo")

        payload = {
            "key": registration["key"],
            "scope": registration["scope"],
        }
        with patch.object(
            api,
            "_current_editor_section_context",
            return_value=context,
        ):
            self.assertTrue(
                api._shortcut_manager._trigger(
                    registration["action"],
                    registration["callback"],
                    payload,
                    Events.UI_SHORTCUT,
                )
            )
        self.assertEqual(seen, [context])

        with patch.object(
            api,
            "_current_editor_section_context",
            return_value=EditorSectionActionContext(
                tab_id="tab",
                section="other",
            ),
        ):
            self.assertFalse(
                api._shortcut_manager._trigger(
                    registration["action"],
                    registration["callback"],
                    payload,
                    Events.UI_SHORTCUT,
                )
            )
        self.assertEqual(seen, [context])

        self.assertTrue(handle.unsubscribe())
        self.assertEqual(api._shortcut_manager._registrations, [])
        self.assertEqual(api.registrations.editor_section_actions, [])

    def test_save_resolved_without_live_document_does_not_raise(self):
        """Ctrl+S в осиротевшей resolved-вкладке не должен ронять приложение."""
        with tempfile.TemporaryDirectory() as d:
            api, _events = self._api(d)
            tab_id = "base.resolved:system.ltx"
            root_path = Path(d) / "system.ltx"

            # Живого документа и черновика нет — сохранять нечего.
            api.save_resolved_document(tab_id)

            # Черновик есть, документ потерян (например, после смены
            # проекта): сохраняется именно черновик, без view и без
            # AttributeError.
            api.project.update_resolved_draft(
                tab_id,
                root_path,
                "[Res]system.ltx",
                "[sec]\nx = 1\n",
                "[sec]\nx = 2\n",
                (None, None, None),
            )
            api.save_resolved_document(tab_id)

            draft = api.project.get_resolved_draft(tab_id)
            self.assertEqual(draft.saved_text, "[sec]\nx = 2\n")

    def test_ctrl_s_saves_through_background_task(self):
        """Ctrl+S не пишет файл и не считает diff в UI-потоке."""
        with tempfile.TemporaryDirectory() as d:
            api, _events = self._api(d)
            tasks = _DeferredTasks()
            api.tasks = tasks
            path = Path(d) / "a.ltx"
            path.write_text("[a]\n", encoding="cp1251")
            api.project.save_draft = Mock()
            api._schedule_change_map = Mock()

            api.save_current_document(path, "[a]\nx = 1\n")

            api.project.save_draft.assert_not_called()
            api._schedule_change_map.assert_not_called()
            self.assertEqual(len(tasks.calls), 1)
            self.assertEqual(
                tasks.last_kwargs.get("operation_key"),
                "project.autosave:%s" % api.project.active.id,
            )
            self.assertEqual(
                api.project.get_draft(path).current_text,
                "[a]\nx = 1\n",
            )

            work, on_done = tasks.calls[0]
            saved = work(lambda _message: None)
            on_done(saved, None)

            self.assertFalse(api.project.get_draft(path).is_dirty)

    def test_save_text_draft_batch_rolls_back_on_failure(self):
        from unittest.mock import patch

        from app.projects import ProjectError

        with tempfile.TemporaryDirectory() as d:
            api, _events = self._api(d)
            tasks = _DeferredTasks()
            api.tasks = tasks
            first = Path(d) / "first.ltx"
            second = Path(d) / "second.ltx"
            api.project.save_draft(first, "old")

            original_write = api.project.write_staged_draft
            calls = {"count": 0}

            def failing_write(path, target, payload, revision):
                calls["count"] += 1
                if calls["count"] == 2:
                    raise ProjectError("disk full")
                return original_write(path, target, payload, revision)

            done = []
            with patch.object(
                api.project,
                "write_staged_draft",
                side_effect=failing_write,
            ):
                self.assertTrue(
                    api.save_text_draft(
                        ((first, "new"), (second, "new")),
                        on_done=lambda ok, error: done.append(
                            (ok, error)
                        ),
                    )
                )
                self.assertEqual(len(tasks.calls), 1)
                work, on_done = tasks.calls[0]
                try:
                    work(lambda _message: None)
                except Exception as exc:
                    on_done(None, exc)

            self.assertEqual(done[0][0], False)
            self.assertIsNotNone(done[0][1])
            self.assertEqual(api.project.get_text(first), "old")
            self.assertIsNone(api.project.get_text(second))

    def test_update_creates_live_document_and_skips_same_text(self):
        with tempfile.TemporaryDirectory() as d:
            api, _events = self._api(d)
            tab_id = "base.resolved:system.ltx"
            self.assertTrue(
                api.update_resolved_draft(
                    tab_id,
                    Path(d) / "system.ltx",
                    "[Res]system.ltx",
                    "[a]\nx = 1\n",
                    "[a]\nx = 1\n",
                    (None, None, None),
                    sections=_field_sections("a", "x", "1"),
                )
            )
            document = api.resolved_document(tab_id)
            self.assertIsNotNone(document)
            revision = document.revision
            self.assertTrue(
                api.update_resolved_draft(
                    tab_id,
                    Path(d) / "system.ltx",
                    "[Res]system.ltx",
                    "[a]\nx = 1\n",
                    "[a]\nx = 1\n",
                    (None, None, None),
                    sections=_field_sections("a", "x", "1"),
                )
            )
            self.assertEqual(document.revision, revision)

    def test_update_keeps_document_text_on_repeated_snapshot(self):
        with tempfile.TemporaryDirectory() as d:
            api, _events = self._api(d)
            tab_id = "base.resolved:system.ltx"
            self.assertTrue(
                api.update_resolved_draft(
                    tab_id,
                    Path(d) / "system.ltx",
                    "[Res]system.ltx",
                    "[a]\nx = 1\n",
                    "[a]\nx = 1\n",
                    (None, None, None),
                    sections=_field_sections("a", "x", "1"),
                )
            )
            api.apply_resolved_line_edit(
                tab_id,
                "insert",
                2,
                "; note",
            )
            snapshot = api.resolved_draft(tab_id)
            edited_text = snapshot.text
            self.assertTrue(
                api.update_resolved_draft(
                    tab_id,
                    Path(d) / "system.ltx",
                    "[Res]system.ltx",
                    snapshot.original_text,
                    snapshot.text,
                    snapshot.line_sources,
                    sections=snapshot.sections,
                )
            )
            self.assertEqual(
                api.resolved_document(tab_id).current_text,
                edited_text,
            )


class _InlineTasks:
    def __init__(self):
        self.count = 0

    def run(self, fn, on_done=None, on_log=None, owner=None, **kwargs):
        self.count += 1
        try:
            result = fn(lambda _message: None)
        except Exception as exc:
            if on_done is not None:
                on_done(None, exc)
            return None
        if on_done is not None:
            on_done(result, None)
        return None


class _DeferredTasks:
    def __init__(self):
        self.calls = []
        self.cancelled = []
        self.cancelled_operations = []
        self.last_kwargs = {}
        self.operations = OperationRegistry()

    def run(self, fn, on_done=None, on_log=None, owner=None, **kwargs):
        key = kwargs.get("operation_key")
        title = kwargs.get("title") or ""
        if key:
            self.operations.upsert_external(
                key,
                owner=owner or "",
                title=title,
                state=RUNNING,
            )

        def finish(result, error):
            if key:
                self.operations.upsert_external(
                    key,
                    owner=owner or "",
                    title=title,
                    state=FAILED if error is not None else DONE,
                    error="" if error is None else str(error),
                )
            if on_done is not None:
                on_done(result, error)

        self.calls.append((fn, finish if on_done is not None else None))
        self.last_kwargs = dict(kwargs)
        return object()

    def cancel_owner(self, owner):
        self.cancelled.append(str(owner))
        return 1

    def cancel_operation(self, key):
        self.cancelled_operations.append(str(key))
        return self.operations.cancel(key)

    def wait_owner(self, owner, timeout_ms=5000):
        return True


class ProjectAutosaveTest(unittest.TestCase):
    def _api(self, tasks):
        api = PlatformApi(FakeEvents(), FakeCommands(), tasks, None, None)
        api.window = FakeWindow()
        return api

    def test_create_project_waits_for_vfs_rebuild(self):
        with tempfile.TemporaryDirectory() as d:
            tasks = _DeferredTasks()
            api = self._api(tasks)
            # Старый forest уже есть, но идёт пересборка: dependency
            # всё равно обязательна.
            api.workspace.set_forest(object())
            api.operations.upsert_external(
                "vfs.rebuild",
                owner="<platform>",
                title="VFS",
                state="running",
            )

            class _Dialog:
                def __init__(self, *_args, **_kwargs):
                    pass

                def exec_(self):
                    return True

                def project_name(self):
                    return "new_project"

                def project_directory(self):
                    return ""

                def save_mode(self):
                    return "root"

                def xml_patch_mode(self):
                    return "xml"

                def module_setting_values(self):
                    return {}

            with patch(
                "ui.controllers.project_controller.ProjectCreateDialog",
                _Dialog,
            ):
                api.create_project()

            self.assertEqual(len(tasks.calls), 1)
            depends_on = tasks.last_kwargs.get("depends_on")
            if callable(depends_on):
                depends_on = depends_on()
            self.assertEqual(depends_on, ("vfs.rebuild",))
            self.assertEqual(
                tasks.last_kwargs.get("operation_key"),
                "project.create",
            )
            self.assertNotIn(("busy", True), api.window.editor.calls)

    def test_load_project_uses_dependency_provider(self):
        with tempfile.TemporaryDirectory() as d:
            tasks = _DeferredTasks()
            api = self._api(tasks)
            project = api.project.create("existing")
            api.workspace.set_forest(object())
            api.operations.upsert_external(
                "vfs.rebuild",
                owner="<platform>",
                title="VFS",
                state="running",
            )

            class _Dialog:
                def __init__(self, *_args, **_kwargs):
                    pass

                def exec_(self):
                    return True

                def selected_id(self):
                    return project.id

            with patch(
                "ui.controllers.project_controller.ProjectLoadDialog",
                _Dialog,
            ):
                api.load_project()
                self.assertEqual(
                    tasks.last_kwargs.get("operation_key"),
                    "project.list",
                )
                work, on_done = tasks.calls[-1]
                projects = work(lambda _message: None)
                on_done(projects, None)

            self.assertEqual(len(tasks.calls), 2)
            depends_on = tasks.last_kwargs.get("depends_on")
            self.assertTrue(callable(depends_on))
            self.assertEqual(depends_on(), ("vfs.rebuild",))
            self.assertEqual(
                tasks.last_kwargs.get("operation_key"),
                "project.load",
            )

    def test_load_project_scans_off_ui_thread(self):
        with tempfile.TemporaryDirectory() as d:
            tasks = _DeferredTasks()
            api = self._api(tasks)
            api.workspace.set_forest(object())
            calls = []

            def list_projects(should_stop=None):
                calls.append("list")
                return []

            api.project.list_projects = list_projects
            api.load_project()

            self.assertEqual(calls, [])
            work, on_done = tasks.calls[-1]
            work(lambda _message: None)
            self.assertEqual(calls, ["list"])

    def test_create_project_single_flight(self):
        with tempfile.TemporaryDirectory() as d:
            tasks = _DeferredTasks()
            api = self._api(tasks)
            api.operations.upsert_external(
                "project.create",
                owner="<platform>",
                title="Create",
                state="running",
            )

            with patch(
                "ui.controllers.project_controller.ProjectCreateDialog",
            ) as dialog_type:
                api.create_project()

            dialog_type.assert_not_called()
            self.assertEqual(tasks.calls, [])

    def _dirty_project(self, api, root):
        api.project.create("Auto")
        source = Path(root) / "configs" / "a.ltx"
        source.parent.mkdir(parents=True)
        source.write_text("[a]\nx = 1\n", encoding="cp1251")
        api.project.update_draft(source, "[a]\nx = 2\n")
        return source

    def test_autosave_runs_through_tasks_and_publishes_event(self):
        with tempfile.TemporaryDirectory() as d:
            tasks = _InlineTasks()
            api = self._api(tasks)
            source = self._dirty_project(api, d)
            events = []
            api.events.subscribe(Events.PROJECT_SAVED, events.append)

            api.autosave_project()

            self.assertEqual(tasks.count, 1)
            self.assertFalse(api.project.get_draft(source).is_dirty)
            self.assertEqual(len(events), 1)
            self.assertIn(source, api.window.editor.clean_paths)

    def test_repeated_requests_without_changes_are_cancelled(self):
        with tempfile.TemporaryDirectory() as d:
            tasks = _DeferredTasks()
            api = self._api(tasks)
            source = self._dirty_project(api, d)

            api.autosave_project()
            api.autosave_project()
            api.autosave_project()

            self.assertEqual(len(tasks.calls), 1)
            self.assertTrue(api._autosave_pending)

            work, on_done = tasks.calls[0]
            saved = work(lambda _message: None)
            on_done(saved, None)

            # После записи изменений не осталось: отложенный проход
            # отменяется, второй задачи нет.
            self.assertEqual(len(tasks.calls), 1)
            self.assertFalse(api._autosave_pending)
            self.assertIn(source, api.window.editor.clean_paths)

    def test_pending_save_runs_when_new_changes_arrived(self):
        with tempfile.TemporaryDirectory() as d:
            tasks = _DeferredTasks()
            api = self._api(tasks)
            source = self._dirty_project(api, d)

            api.autosave_project()
            api.autosave_project()
            work, on_done = tasks.calls[0]
            saved = work(lambda _message: None)

            # Пока первая задача писала, пользователь изменил файл ещё раз.
            api.project.update_draft(source, "[a]\nx = 3\n")
            on_done(saved, None)

            self.assertEqual(len(tasks.calls), 2)
            self.assertFalse(api._autosave_pending)

            work, on_done = tasks.calls[1]
            saved = work(lambda _message: None)
            on_done(saved, None)

            self.assertFalse(api.project.get_draft(source).is_dirty)
            self.assertIn(source, api.window.editor.clean_paths)

    def test_closing_dirty_tab_starts_save(self):
        with tempfile.TemporaryDirectory() as d:
            tasks = _DeferredTasks()
            api = self._api(tasks)
            source = self._dirty_project(api, d)

            api.events.publish(Events.UI_TAB_CLOSED, "ui.editor")

            self.assertEqual(len(tasks.calls), 1)
            self.assertEqual(
                tasks.last_kwargs.get("operation_key"),
                "project.autosave:%s" % api.project.active.id,
            )

            work, on_done = tasks.calls[0]
            saved = work(lambda _message: None)
            on_done(saved, None)

            self.assertFalse(api.project.get_draft(source).is_dirty)

    def test_closing_clean_tab_does_not_start_save(self):
        with tempfile.TemporaryDirectory() as d:
            tasks = _DeferredTasks()
            api = self._api(tasks)
            api.project.create("clean")
            api.events.publish(Events.UI_TAB_CLOSED, "ui.editor")

            self.assertEqual(tasks.calls, [])

    def test_stale_save_does_not_mark_editor_clean(self):
        with tempfile.TemporaryDirectory() as d:
            tasks = _DeferredTasks()
            api = self._api(tasks)
            source = self._dirty_project(api, d)

            api.autosave_project()
            work, on_done = tasks.calls[0]
            saved = work(lambda _message: None)

            api.project.update_draft(source, "[a]\nx = 3\n")
            on_done(saved, None)

            self.assertNotIn(source, api.window.editor.clean_paths)
            self.assertTrue(api.project.get_draft(source).is_dirty)

    def test_switched_project_is_not_autosaved(self):
        with tempfile.TemporaryDirectory() as d:
            tasks = _DeferredTasks()
            api = self._api(tasks)
            self._dirty_project(api, d)

            api.autosave_project()
            work, _on_done = tasks.calls[0]

            api.project.create("Other")
            other = Path(d) / "other" / "b.ltx"
            other.parent.mkdir(parents=True)
            other.write_text("[b]\nx = 1\n", encoding="cp1251")
            api.project.update_draft(other, "[b]\nx = 2\n")

            self.assertEqual(work(lambda _message: None), [])
            self.assertTrue(api.project.get_draft(other).is_dirty)

    def test_events_from_old_project_are_discarded(self):
        with tempfile.TemporaryDirectory() as d:
            tasks = _DeferredTasks()
            api = self._api(tasks)
            source = self._dirty_project(api, d)
            events = []
            api.events.subscribe(Events.PROJECT_SAVED, events.append)

            api.autosave_project()
            work, on_done = tasks.calls[0]
            saved = work(lambda _message: None)

            api.project.create("Other")
            on_done(saved, None)

            self.assertEqual(events, [])
            self.assertNotIn(source, api.window.editor.clean_paths)

    def test_removed_draft_event_is_not_published(self):
        with tempfile.TemporaryDirectory() as d:
            tasks = _DeferredTasks()
            api = self._api(tasks)
            source = self._dirty_project(api, d)
            events = []
            api.events.subscribe(Events.PROJECT_SAVED, events.append)

            api.autosave_project()
            work, on_done = tasks.calls[0]
            saved = work(lambda _message: None)
            api.project.remove_draft(source)
            on_done(saved, None)

            self.assertEqual(events, [])
            self.assertNotIn(source, api.window.editor.clean_paths)
            target = api.project.draft_store.text_target(
                api.project.active.root_dir,
                source,
            )
            self.assertFalse(target.is_file())

    def test_app_close_cancels_vfs_rebuild(self):
        tasks = _DeferredTasks()
        api = self._api(tasks)
        api.operations.upsert_external(
            "vfs.rebuild",
            owner="<platform>",
            title="VFS",
            state="running",
        )

        self.assertTrue(api.on_app_close())
        self.assertIn("vfs.rebuild", tasks.cancelled_operations)

    def test_app_close_is_deferred_while_patch_write_runs(self):
        with tempfile.TemporaryDirectory() as d:
            api = self._api(_DeferredTasks())
            self._dirty_project(api, d)
            api.operations.upsert_external(
                "project.patch_write:%s" % api.project.active.id,
                owner=api.project.active.id,
                title="Запись патча",
                state=RUNNING,
            )

            self.assertFalse(api.on_app_close())
            self.assertTrue(api._close_pending)
            self.assertEqual(api.tasks.cancelled, [api.project.active.id])

    def test_show_error_is_logged_not_dialoged_during_close(self):
        api = PlatformApi(FakeEvents(), FakeCommands(), None, None, None)
        api._closing = True
        api.window = object()
        api.log = Mock()

        with patch("ui.platform_api.QMessageBox.critical") as critical:
            api.show_error("boom")

        critical.assert_not_called()
        api.log.assert_called_once()

    def test_app_close_invalidates_running_autosave(self):
        with tempfile.TemporaryDirectory() as d:
            tasks = _DeferredTasks()
            api = self._api(tasks)
            source = self._dirty_project(api, d)

            api.autosave_project()
            before = api.project._autosave_epoch
            self.assertFalse(api.on_app_close())

            self.assertGreater(api.project._autosave_epoch, before)
            self.assertFalse(api._autosave_pending)
            # Сохранение выполняется в задаче, а не в UI-потоке.
            self.assertTrue(api.project.get_draft(source).is_dirty)

            work, on_done = tasks.calls[-1]
            work(lambda _message: None)
            on_done([], None)
            self.assertFalse(api.project.get_draft(source).is_dirty)

    def test_app_close_does_not_flush_in_ui_thread(self):
        with tempfile.TemporaryDirectory() as d:
            tasks = _DeferredTasks()
            api = self._api(tasks)
            source = self._dirty_project(api, d)

            self.assertFalse(api.on_app_close())
            self.assertTrue(api.project.get_draft(source).is_dirty)
            self.assertTrue(api._close_flush_active())
            self.assertEqual(
                tasks.last_kwargs.get("operation_key"),
                "project.close:%s" % api.project.active.id,
            )

            work, on_done = tasks.calls[-1]
            work(lambda _message: None)
            on_done([], None)

            self.assertFalse(api._close_flush_active())
            self.assertFalse(api.project.get_draft(source).is_dirty)
            self.assertTrue(api.on_app_close())

    def test_app_close_drains_cleanup_without_active_project(self):
        with tempfile.TemporaryDirectory() as d:
            tasks = _DeferredTasks()
            api = self._api(tasks)
            target = Path(d) / "stale-draft.json"
            target.write_text("{}", encoding="utf-8")
            api.project._queue_deferred_delete(target)

            self.assertFalse(api.on_app_close())
            self.assertTrue(target.exists())
            self.assertEqual(
                tasks.last_kwargs.get("operation_key"),
                "project.close_cleanup",
            )

            work, on_done = tasks.calls[-1]
            work(lambda _message: None)
            on_done(True, None)

            self.assertFalse(target.exists())
            self.assertFalse(api.project.has_pending_cleanup())
            self.assertTrue(api.on_app_close())

    def test_app_close_waits_for_platform_project_create(self):
        with tempfile.TemporaryDirectory() as d:
            tasks = _DeferredTasks()
            api = self._api(tasks)
            project = api.project.create("Active")
            snapshot = api.operations.upsert_external(
                "project.create",
                owner="<platform>",
                title="Создание",
                state="running",
            )

            self.assertFalse(api.on_app_close())
            self.assertTrue(api._closing)
            self.assertEqual(tasks.calls, [])
            self.assertEqual(
                tasks.cancelled_operations,
                ["project.create"],
            )

            api.operations.finish(
                replace(snapshot, state=DONE),
                notify=False,
            )
            self.assertFalse(api.on_app_close())
            self.assertEqual(
                tasks.last_kwargs.get("operation_key"),
                "project.close:%s" % project.id,
            )

    def test_app_close_suppresses_load_done_ui(self):
        with tempfile.TemporaryDirectory() as d:
            tasks = _DeferredTasks()
            api = self._api(tasks)
            api.workspace.set_forest(object())
            first = api.project.create("first")
            api.project.create("second")

            class _Dialog:
                def __init__(self, *_args, **_kwargs):
                    pass

                def exec_(self):
                    return True

                def selected_id(self):
                    return first.id

            activated = []
            errors = []
            api._activate_project_state = lambda *_args: activated.append(
                _args
            )
            api.show_error = errors.append

            with patch(
                "ui.controllers.project_controller.ProjectLoadDialog",
                _Dialog,
            ):
                api.load_project()
                list_work, list_done = tasks.calls[-1]
                projects = list_work(lambda _message: None)
                list_done(projects, None)

                load_work, load_done = tasks.calls[-1]
                loaded = load_work(lambda _message: None)
                api._closing = True
                load_done(loaded, None)

            self.assertEqual(activated, [])
            self.assertEqual(errors, [])

    def test_app_close_does_not_retry_failed_flush_forever(self):
        with tempfile.TemporaryDirectory() as d:
            tasks = _DeferredTasks()
            api = self._api(tasks)
            self._dirty_project(api, d)

            self.assertFalse(api.on_app_close())
            _work, on_done = tasks.calls[-1]
            on_done(None, RuntimeError("disk full"))

            # Ошибка сохранения не зацикливает закрытие: одна попытка,
            # затем окно закрывается (как и до шага 6.9).
            self.assertTrue(api.on_app_close())

    def test_delete_project_runs_in_task(self):
        with tempfile.TemporaryDirectory() as d:
            tasks = _DeferredTasks()
            api = self._api(tasks)
            project = api.project.create("Delete")
            root = project.root_dir
            actions = []
            api._after_project_deleted = lambda: actions.append("after")

            self.assertTrue(api._delete_project())
            self.assertTrue(root.is_dir())
            self.assertEqual(
                tasks.last_kwargs.get("operation_key"),
                "project.delete:%s" % project.id,
            )

            work, on_done = tasks.calls[-1]
            self.assertTrue(work(lambda _message: None))
            on_done(True, None)

            self.assertFalse(root.exists())
            self.assertFalse(api.project.is_active)
            self.assertEqual(actions, ["after"])

    def test_project_activation_cancels_autosave_owner(self):
        with tempfile.TemporaryDirectory() as d:
            tasks = _DeferredTasks()
            api = self._api(tasks)
            self._dirty_project(api, d)
            project = api.project.active

            api.autosave_project()
            api._begin_project_activation()

            self.assertIn(project.id, tasks.cancelled)
            self.assertFalse(api._autosave_pending)


class PatchPreviewVfsDependencyTest(unittest.TestCase):
    def _api(self, tasks):
        api = PlatformApi(FakeEvents(), FakeCommands(), tasks, None, None)
        api.window = FakeWindow()
        api.autosave_project = lambda: None
        project = SimpleNamespace(id="proj-1", name="Proj")
        api.project = SimpleNamespace(
            active=project,
            has_changes=lambda: True,
            has_dirty=lambda: False,
        )
        api.errors = []
        api.show_error = api.errors.append
        return api, project

    def _mark_rebuild(self, api, state="running"):
        api.operations.upsert_external(
            "vfs.rebuild",
            owner="<platform>",
            title="VFS",
            state=state,
        )

    def test_build_patch_preview_waits_for_vfs_rebuild(self):
        tasks = _DeferredTasks()
        api, _project = self._api(tasks)
        api.workspace.set_forest(SimpleNamespace(
            cache_id="OLD",
            scan_dir=Path("gamedata"),
        ))
        self._mark_rebuild(api)

        api.build_patch_preview()

        self.assertEqual(api.errors, [])
        self.assertEqual(len(tasks.calls), 1)
        depends_on = tasks.last_kwargs.get("depends_on")
        self.assertTrue(callable(depends_on))
        self.assertEqual(depends_on(), ("vfs.rebuild",))
        self.assertEqual(
            tasks.last_kwargs.get("operation_key"),
            "project.patch_preview:proj-1:OLD",
        )

    def test_build_patch_preview_waits_for_prebuild(self):
        tasks = _DeferredTasks()
        api, _project = self._api(tasks)
        api.workspace.set_forest(SimpleNamespace(
            cache_id="SNAP",
            scan_dir=Path("gamedata"),
        ))
        api.operations.upsert_external(
            "vfs.prebuild",
            owner="<platform>",
            title="Prebuild",
            state="running",
        )

        api.build_patch_preview()

        self.assertEqual(api.errors, [])
        self.assertEqual(len(tasks.calls), 1)
        depends_on = tasks.last_kwargs.get("depends_on")
        self.assertTrue(callable(depends_on))
        self.assertEqual(depends_on(), ("vfs.prebuild",))

    def test_build_patch_preview_does_not_reuse_dialog_during_rebuild(self):
        tasks = _DeferredTasks()
        api, project = self._api(tasks)
        api.workspace.set_forest(SimpleNamespace(
            cache_id="OLD",
            scan_dir=Path("gamedata"),
        ))
        api._patch_preview_dialog = SimpleNamespace(
            preview=SimpleNamespace(project=project),
            set_log_lines=lambda _lines: None,
            append_log=lambda _message: None,
            set_stale=lambda *_args: None,
        )
        api._patch_preview_stale = False
        api._patch_preview_snapshot = "OLD"
        api._present_patch_preview = Mock(return_value=True)
        self._mark_rebuild(api)

        api.build_patch_preview()

        api._present_patch_preview.assert_not_called()
        self.assertTrue(api._patch_preview_stale)
        self.assertEqual(len(tasks.calls), 1)

    def test_build_patch_preview_uses_forest_after_dependency(self):
        tasks = _DeferredTasks()
        api, project = self._api(tasks)
        api.services = SimpleNamespace(patch=object())
        old_forest = SimpleNamespace(
            cache_id="OLD",
            scan_dir=Path("gamedata"),
        )
        new_forest = SimpleNamespace(
            cache_id="NEW",
            scan_dir=Path("gamedata"),
        )
        api.workspace.set_forest(old_forest)
        self._mark_rebuild(api)
        seen = []
        preview = SimpleNamespace(project=project)

        def build_preview(
            patch_services,
            forest,
            log=None,
            expected_project=None,
        ):
            seen.append((patch_services, forest, expected_project))
            return preview

        api.project.build_preview = build_preview

        api.build_patch_preview()
        work, _on_done = tasks.calls[-1]
        api.workspace.set_forest(new_forest)
        result = work(lambda _message: None)

        self.assertIs(result, preview)
        self.assertEqual(len(seen), 1)
        self.assertIs(seen[0][0], api.services.patch)
        self.assertIs(seen[0][1], new_forest)
        self.assertIs(seen[0][2], project)

    def test_build_patch_preview_requires_tree_without_rebuild(self):
        tasks = _DeferredTasks()
        api, _project = self._api(tasks)
        api.workspace.set_forest(None)

        api.build_patch_preview()

        self.assertEqual(tasks.calls, [])
        self.assertTrue(api.errors)
        self.assertIn("Дерево не построено", api.errors[0])

    def _patch_ready_api(self, tasks):
        api, project = self._api(tasks)
        api.workspace.set_forest(SimpleNamespace(
            cache_id="SNAP",
            scan_dir=Path("gamedata"),
        ))
        saves = []
        api.request_project_save = lambda reason="manual": (
            saves.append(reason) or 0
        )
        return api, project, saves

    def test_build_patch_preview_waits_for_dirty_project(self):
        tasks = _DeferredTasks()
        api, _project, saves = self._patch_ready_api(tasks)
        api.project.has_dirty = lambda: True

        api.build_patch_preview()

        self.assertEqual(tasks.calls, [])
        self.assertEqual(saves, ["manual"])
        self.assertTrue(api._patch_preview_after_save)

    def test_build_patch_preview_waits_for_running_save(self):
        tasks = _DeferredTasks()
        api, _project, saves = self._patch_ready_api(tasks)
        api._save_queue.autosave_running = True

        api.build_patch_preview()

        self.assertEqual(tasks.calls, [])
        self.assertEqual(saves, ["manual"])
        self.assertTrue(api._patch_preview_after_save)

    def test_build_patch_preview_waits_for_document_edit(self):
        tasks = _DeferredTasks()
        api, _project, saves = self._patch_ready_api(tasks)
        api._resolved_edit_active.add("tab-1")

        api.build_patch_preview()

        self.assertEqual(tasks.calls, [])
        self.assertEqual(saves, ["manual"])
        self.assertTrue(api._patch_preview_after_save)

    def test_build_patch_preview_resumes_after_save(self):
        tasks = _DeferredTasks()
        api, project, _saves = self._patch_ready_api(tasks)
        api._patch_preview_after_save = True
        built = []
        api.build_patch_preview = lambda: built.append(True)

        api._resume_patch_preview_after_save(project, None)

        self.assertEqual(built, [True])
        self.assertFalse(api._patch_preview_after_save)


class EffectiveTextReaderTest(unittest.TestCase):
    def test_read_effective_text_uses_services_instead_of_core_import(self):
        with tempfile.TemporaryDirectory() as d:
            calls = []

            class Services:
                tree = None

                def __init__(self):
                    self.tree = self

                def read_text(self, path):
                    calls.append(("text", Path(path)))
                    return "TEXT"

                def read_xml_text(self, path):
                    calls.append(("xml", Path(path)))
                    return "XML"

                def read_bytes(self, path):
                    calls.append(("bytes", Path(path)))
                    return b"BYTES"

            api = PlatformApi(
                FakeEvents(),
                FakeCommands(),
                None,
                Services(),
                SimpleNamespace(
                    projects_dir=Path(d) / "projects",
                    app_dir=Path(d),
                ),
            )

            self.assertEqual(
                api.read_effective_text(Path("a.ltx")),
                EffectiveText(text="TEXT", has_draft=False, exists=True),
            )
            self.assertEqual(
                api.read_effective_text(Path("a.xml")),
                EffectiveText(text="XML", has_draft=False, exists=True),
            )
            self.assertEqual(
                api.read_effective_bytes(Path("a.ogg")).data,
                b"BYTES",
            )
            self.assertEqual(
                calls,
                [
                    ("text", Path("a.ltx")),
                    ("xml", Path("a.xml")),
                    ("bytes", Path("a.ogg")),
                ],
            )


if __name__ == "__main__":
    unittest.main()
