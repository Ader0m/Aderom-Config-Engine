# -*- coding: utf-8 -*-
"""P1-01: единый канонический вход открытия ``open_document``."""

from __future__ import annotations

import inspect
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.support import SRC, TEST_PATHS  # noqa: F401

from sdk.contracts.events import Events
from sdk.contracts.models import FileOpenFailed
from sdk.features.documents import DocumentApi, EffectiveText
from sdk.ui import FileOpenHandler, TabSpec, UiApi
from sdk.ui.windows import TabSpec as WindowsTabSpec
from ui.bus import EventBus
from ui.file_open_router import TextEditorHandler
from ui.platform.sdk_bridge import UiApiAdapter
from ui.platform_api import PlatformApi


class _FakeCommands:
    def __init__(self):
        self.handlers = {}

    def register(self, name, handler):
        self.handlers[name] = handler

    def execute(self, name, *args, **kwargs):
        return self.handlers[name](*args, **kwargs)


class _FakeWidget:
    def __init__(self):
        self.lines = []
        self.found = []

    def goto_line(self, line_number):
        self.lines.append(line_number)

    def find_first(self, text):
        self.found.append(text)
        return True


class _FakeEditor:
    def __init__(self):
        self.widget = _FakeWidget()
        self.tabs = {"ui.editor": self.widget}
        self.busy = False
        self.tab_busy = set()
        self.calls = []
        self.open_calls = []

    def currentWidget(self):
        return self.widget

    def get_tab(self, tab_id):
        return self.tabs.get(tab_id)

    def owner_of(self, tab_id):
        return ""

    def can_manage_tab(self, tab_id, owner=None):
        return True

    def set_tab_dirty(self, tab_id, dirty, owner=None):
        pass

    def set_tab_busy(self, tab_id, busy, owner=None):
        if busy:
            self.tab_busy.add(str(tab_id))
        else:
            self.tab_busy.discard(str(tab_id))

    def set_editable(self, editable):
        self.calls.append(("editable", bool(editable)))

    def set_busy(self, busy):
        self.busy = bool(busy)
        self.calls.append(("busy", bool(busy)))

    def clear_tab_busy(self):
        self.tab_busy.clear()

    def open_tab(self, tab_id, title, widget, source_path=None,
                 request_id=0, owner=None):
        self.open_calls.append(
            (tab_id, source_path, request_id, owner)
        )
        return True

    def set_tab_close_policy(self, *_args):
        pass


class _FakeWindow:
    def __init__(self):
        self.editor = _FakeEditor()
        self.logs = []

    def log(self, message):
        self.logs.append(str(message))

    def log_status(self, *_args, **_kwargs):
        pass

    def statusBar(self):
        return SimpleNamespace(showMessage=lambda *_a, **_k: None)

    def setWindowTitle(self, _title):
        pass


class _QueuedTasks:
    def __init__(self):
        self.jobs = []

    def run(self, fn, on_done=None, on_log=None, **kwargs):
        self.jobs.append((fn, on_done, kwargs))
        return None

    def complete(self, index=0, error=None):
        fn, on_done, _kwargs = self.jobs[index]
        if error is not None:
            on_done(None, error)
            return
        try:
            result = fn(lambda _message: None)
        except Exception as exc:
            on_done(None, exc)
            return
        on_done(result, None)


class _PublishingHandler(FileOpenHandler):
    def __init__(self, editor, events):
        self.editor = editor
        self.events = events
        self.calls = []

    def can_open(self, path):
        return True

    def open(self, path, api):
        from sdk.contracts import FileOpened

        self.calls.append(Path(path))
        request_id = api.current_file_request_id()
        self.events.publish(
            Events.FILE_OPENED,
            FileOpened(
                path=Path(path),
                tab_id="ui.editor",
                request_id=request_id,
            ),
        )
        return True


class _EventEditor(_FakeEditor):
    def __init__(self, events):
        super().__init__()
        self.events = events

    def open_file(self, path, text=None, request_id=0,
                  baseline_text=None, change_ranges=None):
        from sdk.contracts import FileOpened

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


class OpenDocumentContractTest(unittest.TestCase):
    def _api(self, tasks=None):
        events = EventBus()
        api = PlatformApi(
            events,
            _FakeCommands(),
            tasks,
            None,
            None,
        )
        window = _FakeWindow()
        api.window = window
        return api, events, window

    def test_public_surface_has_one_open_document_contract(self):
        signature = inspect.signature(UiApi.open_document)
        parameters = list(signature.parameters.values())
        self.assertEqual(
            [parameter.name for parameter in parameters],
            [
                "self",
                "path",
                "context",
                "line",
                "search",
                "raw",
                "quiet",
                "request_id",
                "owner",
            ],
        )
        self.assertEqual(
            parameters[2].kind,
            inspect.Parameter.KEYWORD_ONLY,
        )
        self.assertIs(parameters[2].default, inspect.Parameter.empty)
        self.assertEqual(parameters[3].default, None)
        self.assertEqual(parameters[4].default, None)
        self.assertIs(parameters[5].default, False)
        self.assertIs(parameters[6].default, False)
        self.assertEqual(parameters[7].default, None)
        self.assertEqual(parameters[8].default, None)

        for name in (
            "open_file",
            "open_at_line",
            "open_raw",
            "open_raw_at_line",
            "open_file_with_search",
            "request_file_open",
        ):
            self.assertFalse(hasattr(UiApi, name), name)
            self.assertFalse(hasattr(UiApiAdapter, name), name)
            self.assertFalse(hasattr(PlatformApi, name), name)
        for name in (
            "request_file_open",
            "request_open_file",
            "request_open_file_raw",
            "request_open_file_at_line",
            "request_open_file_with_search",
            "request_open_file_raw_at_line",
            "request_open_file_raw_with_search",
        ):
            self.assertFalse(hasattr(PlatformApi, name), name)

        self.assertNotIn("open", DocumentApi.__dict__)
        from ui.platform.sdk_bridge import DocumentApiAdapter

        self.assertFalse(hasattr(DocumentApiAdapter, "open"))
        import sdk.features.documents as documents

        self.assertFalse(hasattr(documents, "DocumentViewerApi"))

        api, _events, _window = self._api()
        for name in (
            "ui.open_file",
            "ui.open_file_raw",
            "ui.open_file_at_line",
            "ui.open_file_raw_at_line",
            "ui.open_file_with_search",
        ):
            self.assertNotIn(name, api.commands.handlers)

    def test_tab_spec_carries_source_path_and_request_id(self):
        path = Path("a.ltx")
        spec = TabSpec(
            id="mod.tab",
            title="Tab",
            owner="mod",
            source_path=path,
            request_id=41,
        )
        self.assertIs(spec.source_path, path)
        self.assertEqual(spec.request_id, 41)
        self.assertIs(WindowsTabSpec, TabSpec)

        with tempfile.TemporaryDirectory() as d:
            paths = SimpleNamespace(
                projects_dir=Path(d) / "projects",
                app_dir=Path(d),
            )
            events = EventBus()
            api = PlatformApi(
                events,
                _FakeCommands(),
                None,
                None,
                paths,
            )
            window = _FakeWindow()
            api.window = window
            self.assertTrue(
                api._run_file_request(
                    7,
                    lambda: api.open_tab(
                        spec,
                        object(),
                        owner="mod",
                    ),
                )
            )
            self.assertEqual(
                window.editor.open_calls,
                [("mod.tab", path, 41, "mod")],
            )

            window.editor.open_calls.clear()
            explicit_zero = TabSpec(
                id="mod.zero",
                owner="mod",
                source_path=path,
                request_id=0,
            )
            self.assertTrue(
                api._run_file_request(
                    9,
                    lambda: api.open_tab(
                        explicit_zero,
                        object(),
                        owner="mod",
                    ),
                )
            )
            self.assertEqual(
                window.editor.open_calls,
                [("mod.zero", path, 0, "mod")],
            )

    def test_search_navigation_applies_on_matching_path(self):
        api, events, window = self._api()
        handler = _PublishingHandler(window.editor, events)
        api.router.set_default(handler)
        path = Path("a.ltx")

        self.assertTrue(
            api.open_document(
                path,
                context="view",
                search="needle",
            )
        )
        self.assertEqual(handler.calls, [path])
        self.assertEqual(window.editor.widget.found, ["needle"])
        self.assertEqual(window.editor.widget.lines, [])
        self.assertEqual(api._pending_file_actions, {})

    def test_quiet_failure_publishes_failure_but_suppresses_dialog(self):
        api, events, _window = self._api()
        failed = []
        errors = []
        events.subscribe(Events.FILE_OPEN_FAILED, failed.append)
        api.show_error = errors.append
        path = Path("missing.ltx")

        self.assertFalse(
            api.open_document(path, context="view", quiet=True)
        )
        self.assertEqual(errors, [])
        self.assertEqual(len(failed), 1)
        self.assertIsInstance(failed[0], FileOpenFailed)
        self.assertEqual(failed[0].path, path)
        self.assertIn("обработчик", failed[0].reason)

        self.assertFalse(api.open_document(path, context="view"))
        self.assertEqual(len(errors), 1)
        self.assertEqual(len(failed), 2)

    def test_handler_failure_notification_is_not_duplicated(self):
        api, events, _window = self._api()
        failed = []
        events.subscribe(Events.FILE_OPEN_FAILED, failed.append)

        class _NotifyingFailure(FileOpenHandler):
            def can_open(self, path):
                return True

            def open(self, path, api):
                api.notify_file_open_failed(
                    path,
                    "не открылось",
                    request_id=api.current_file_request_id() or None,
                )
                return False

        api.router.set_default(_NotifyingFailure())
        path = Path("broken.ltx")
        self.assertFalse(
            api.open_document(
                path,
                context="view",
                line=5,
                quiet=True,
            )
        )
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0].request_id, 1)
        self.assertEqual(api._pending_file_actions, {})

    def test_handler_exception_is_isolated_and_reported(self):
        api, events, _window = self._api()
        failed = []
        errors = []
        events.subscribe(Events.FILE_OPEN_FAILED, failed.append)
        api.show_error = errors.append

        class _CrashingHandler(FileOpenHandler):
            def can_open(self, path):
                return True

            def open(self, path, api):
                raise RuntimeError("boom")

        api.router.set_default(_CrashingHandler())
        with self.assertLogs("ui.file_open_router", level="ERROR"):
            self.assertFalse(
                api.open_document(Path("a.ltx"), context="view")
            )
        self.assertEqual(len(failed), 1)
        self.assertEqual(len(errors), 1)

    def test_raw_bypasses_registered_handlers_and_passes_owner(self):
        api, _events, _window = self._api()
        calls = []

        class _Registered(FileOpenHandler):
            def can_open(self, path):
                return True

            def open(self, path, api):
                raise AssertionError("raw must bypass handlers")

        class _Default(FileOpenHandler):
            def can_open(self, path):
                return True

            def open(self, path, api):
                calls.append(
                    (
                        Path(path),
                        api.current_file_request_id(),
                        api.current_file_owner(),
                    )
                )
                return True

        api.router.register(_Registered(), owner="mod")
        api.router.set_default(_Default())
        path = Path("a.xml")
        self.assertTrue(
            api.open_document(
                path,
                context="edit",
                raw=True,
                request_id=17,
                owner="mod_x",
            )
        )
        self.assertEqual(calls, [(path, 17, "mod_x")])

    def test_async_owner_and_explicit_request_id_reach_task_and_event(self):
        events = EventBus()
        tasks = _QueuedTasks()
        api = PlatformApi(
            events,
            _FakeCommands(),
            tasks,
            None,
            None,
        )
        window = _FakeWindow()
        window.editor = _EventEditor(events)
        api.window = window
        api.read_effective_text = lambda _path: EffectiveText(
            text="text",
            has_draft=False,
            exists=True,
        )
        api.router.set_default(TextEditorHandler(window.editor))
        path = Path("a.ltx")

        self.assertTrue(
            api.open_document(
                path,
                context="view",
                request_id=23,
                owner="mod_x",
            )
        )
        self.assertEqual(len(tasks.jobs), 1)
        _fn, _done, kwargs = tasks.jobs[0]
        self.assertEqual(kwargs["owner"], "mod_x")
        self.assertEqual(
            kwargs["operation_key"],
            "ui.open_text:%s" % api.paths.key(path),
        )
        self.assertTrue(kwargs["title"])
        tasks.complete()
        self.assertEqual(
            window.editor.open_calls,
            [(path, "text", 23)],
        )

    def test_async_error_publishes_failure_with_captured_request_id(self):
        events = EventBus()
        tasks = _QueuedTasks()
        api = PlatformApi(
            events,
            _FakeCommands(),
            tasks,
            None,
            None,
        )
        window = _FakeWindow()
        window.editor = _EventEditor(events)
        api.window = window

        def unreadable(_path):
            raise OSError("unreadable")

        api.read_effective_text = unreadable
        api.router.set_default(TextEditorHandler(window.editor))
        failed = []
        events.subscribe(Events.FILE_OPEN_FAILED, failed.append)
        errors = []
        api.show_error = errors.append
        path = Path("bad.ltx")

        self.assertTrue(
            api.open_document(
                path,
                context="view",
                request_id=31,
            )
        )
        tasks.complete()
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0].request_id, 31)
        self.assertIn("unreadable", failed[0].reason)
        self.assertEqual(len(errors), 1)
        self.assertEqual(window.editor.open_calls, [])

    def test_sdk_ui_adapter_forwards_canonical_contract(self):
        calls = []

        class _Platform:
            def open_document(self, path, **kwargs):
                calls.append((Path(path), kwargs))
                return True

        ui = UiApiAdapter(_Platform())
        ui.bind_owner("mod_a")
        path = Path("a.ltx")
        self.assertTrue(
            ui.open_document(
                path,
                context="edit",
                line=4,
                search="needle",
                raw=True,
                quiet=True,
                request_id=13,
            )
        )
        self.assertEqual(
            calls,
            [
                (
                    path,
                    {
                        "context": "edit",
                        "line": 4,
                        "search": "needle",
                        "raw": True,
                        "quiet": True,
                        "request_id": 13,
                        "owner": "mod_a",
                    },
                )
            ],
        )

    def test_base_context_actions_and_graph_use_canonical_entry(self):
        from modules.base.module import BaseModule
        from modules.base.section_graph import SectionGraphFeature

        calls = []
        commands = []

        class _Ui:
            def __init__(self):
                self.actions = {}

            def open_document(self, path, **kwargs):
                calls.append(("open", Path(path), kwargs))
                return True

            def register_tree_context_action(
                self,
                label,
                handler,
                predicate=None,
            ):
                self.actions[("tree", label)] = (handler, predicate)

            def register_file_action(
                self,
                label,
                handler,
                predicate=None,
            ):
                self.actions[("file", label)] = (handler, predicate)

        ui = _Ui()

        def execute(name, *args):
            commands.append((name, args))
            return True

        module = BaseModule()
        module.ctx = SimpleNamespace(
            ui=ui,
            commands=SimpleNamespace(execute=execute),
        )
        module._xml_opener = SimpleNamespace(
            open_resolved_in_external_editor=lambda *a, **k: True,
        )
        module._register_tree_actions(module.ctx)

        path = Path("a.ltx")
        xml_path = Path("a.xml")
        ui.actions[("tree", "Собрать и открыть в Notepad++")][0](path)
        ui.actions[("file", "Открыть resolved")][0](path)
        ui.actions[("tree", "Открыть обработанный XML")][0](xml_path)
        ui.actions[("file", "Открыть resolved в Notepad++")][0](path)
        ui.actions[("file", "Открыть resolved в Notepad++")][0](xml_path)
        ui.actions[("tree", "Открыть обработанный XML в Notepad++")][0](
            xml_path
        )
        self.assertEqual(
            commands,
            [
                ("platform.assemble_open", (path,)),
                ("platform.assemble_open", (path,)),
            ],
        )
        self.assertEqual(
            calls,
            [
                ("open", path, {"context": "view"}),
                ("open", xml_path, {"context": "view"}),
            ],
        )
        self.assertNotIn(
            ("tree", "Открыть исходный файл (без резолва)"),
            ui.actions,
        )
        self.assertNotIn(("tree", "Открыть исходный XML"), ui.actions)
        self.assertNotIn(("file", "Открыть исходный"), ui.actions)

        calls.clear()
        graph = SectionGraphFeature(
            module.ctx,
            SimpleNamespace(has_tree=True),
            open_raw=module._open_raw_at_line,
        )
        graph._open_at_line(path, 12)
        module._open_raw_at_line(path, 14)
        self.assertEqual(
            calls,
            [
                ("open", path, {"context": "view", "line": 12}),
                (
                    "open",
                    path,
                    {"context": "edit", "raw": True, "line": 14},
                ),
            ],
        )


if __name__ == "__main__":
    unittest.main()
