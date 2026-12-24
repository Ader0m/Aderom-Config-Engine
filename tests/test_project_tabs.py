# -*- coding: utf-8 -*-
"""Сохранение и восстановление открытых вкладок проекта."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.support import SRC  # noqa: F401

from PyQt5.QtCore import QEventLoop, Qt, QTimer
from PyQt5.QtWidgets import QDialog, QMainWindow, QWidget

from app.projects import ProjectService
from sdk import FileOpenHandler
from sdk.ui import DockSpec, TabSpec, WindowSpec
from tests.qt_support import qapp
from ui.bus import EventBus
from ui.editor import _CHANGE_MARKER
from ui.editor_tabs import EditorTabs, MissingOwnerTab
from ui.file_open_router import TextEditorHandler
from ui.platform.window_service import WindowService
from ui.platform_api import PlatformApi
from ui.platform.tasks import TaskService


class _Services:
    def __init__(self):
        self.tree = self
        self.cache_control = self

    def invalidate_paths(self, _roots):
        pass

    def invalidate_resolver_cache(self):
        pass

    def read_text(self, path):
        from core.tools.fs import read_text_safe

        return read_text_safe(path)

    def read_xml_text(self, path):
        from core.tools.fs import read_xml_text

        return read_xml_text(path)

    def read_bytes(self, path):
        from core.tools.fs import read_bytes

        return read_bytes(path)


class _Window(QMainWindow):
    def __init__(self, events):
        super().__init__()
        self.editor = EditorTabs(events=events)

    def log(self, _message):
        pass

    def log_status(self, _key, _message):
        pass


_ALIVE = []


class ProjectTabsStorageTest(unittest.TestCase):
    def test_tabs_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            service = ProjectService(Path(d) / "projects")
            project = service.create("tabs")

            service.save_tabs(
                [
                    {
                        "tab_id": "ui.editor",
                        "title": "a.ltx",
                        "kind": "editor",
                        "source_path": str(Path(d) / "a.ltx"),
                        "active": False,
                    },
                    {
                        "tab_id": "ogg_editor.abc",
                        "title": "sound.ogg",
                        "kind": "module",
                        "source_path": None,
                        "state": {"custom": 1},
                        "active": True,
                    },
                    {"title": "без id"},
                ]
            )

            data = json.loads(
                (project.root_dir / "tabs.json").read_text(encoding="utf-8")
            )
            self.assertEqual(data["version"], service.TABS_VERSION)
            self.assertEqual(len(data["tabs"]), 2)

            loaded = service.load_tabs()
            self.assertEqual(
                [record["tab_id"] for record in loaded],
                ["ui.editor", "ogg_editor.abc"],
            )
            self.assertTrue(loaded[1]["active"])
            self.assertEqual(loaded[1]["state"], {"custom": 1})

            project_id = project.id
            service.close()
            service.load(project_id)
            self.assertEqual(len(service.load_tabs()), 2)

    def test_empty_tabs_are_remembered(self):
        with tempfile.TemporaryDirectory() as d:
            service = ProjectService(Path(d) / "projects")
            project = service.create("empty")
            service.save_tabs([])
            self.assertEqual(service.load_tabs(), [])
            self.assertTrue((project.root_dir / "tabs.json").is_file())


class EditorTabsSessionTest(unittest.TestCase):
    def setUp(self):
        self.app = qapp()

    def test_session_records_kind_order_and_active_tab(self):
        tabs = EditorTabs()
        self.addCleanup(tabs.deleteLater)
        tabs.open_file("a.ltx", text="[a]\n")
        tabs.open_tab("plugin.tab", "Plugin", QWidget(), owner="plugin")
        tabs.set_tab_dirty("plugin.tab", True)
        tabs.set_current_tab("plugin.tab")

        records = tabs.session_tabs()
        self.assertEqual(
            [record["tab_id"] for record in records],
            ["ui.editor", "plugin.tab"],
        )
        self.assertEqual(records[0]["kind"], "editor")
        self.assertEqual(records[1]["kind"], "module")
        self.assertEqual(records[1]["owner"], "plugin")
        self.assertEqual(records[1]["title"], "Plugin")
        self.assertTrue(records[1]["active"])
        self.assertFalse(records[0]["active"])

    def test_session_state_keeps_readonly_and_notice(self):
        tabs = EditorTabs()
        self.addCleanup(tabs.deleteLater)
        tabs.show_text(
            "[a]\n",
            "Сырой файл",
            readonly=True,
            source_path="a.ltx",
            notice="без резолва",
        )

        record = tabs.session_tabs()[0]
        self.assertEqual(record["kind"], "editor")
        self.assertTrue(record["state"]["readonly"])
        self.assertEqual(record["state"]["notice"], "без резолва")

    def test_reload_path_preserves_readonly_and_notice(self):
        tabs = EditorTabs(can_edit=lambda: True)
        self.addCleanup(tabs.deleteLater)
        tabs.show_text(
            "[a]\nx = 1\n",
            "[Raw]a.ltx",
            readonly=True,
            source_path="a.ltx",
            notice="Только чтение",
        )
        editor = tabs.get_tab("ui.editor")
        self.assertTrue(editor.editor.isReadOnly())

        tabs.reload_path("a.ltx", "[a]\nx = 2\n")

        self.assertTrue(editor.editor.isReadOnly())
        self.assertEqual(editor.notice_label.text(), "Только чтение")
        self.assertFalse(editor.notice_label.isHidden())
        self.assertIn("x = 2", editor.text())
        self.assertEqual(
            tabs.tabText(tabs.indexOf(editor)),
            "[read-only] [Raw]a.ltx",
        )

    def test_reload_path_preserves_markers(self):
        tabs = EditorTabs(can_edit=lambda: True)
        self.addCleanup(tabs.deleteLater)
        path = "a.ltx"
        tabs.show_text(
            "[a]\nx = 1\n",
            "[Raw]a.ltx",
            readonly=False,
            source_path=path,
            tab_id="base.raw:a.ltx",
            baseline_text="[a]\nx = 0\n",
            notice="notice",
            change_ranges=((1, 2),),
        )
        raw = tabs.get_tab("base.raw:a.ltx")
        self.assertTrue(
            raw.editor.markersAtLine(1) & (1 << _CHANGE_MARKER)
        )

        self.assertEqual(
            tabs.reload_path(
                path,
                "[a]\nx = 4\n",
                baseline_text="[a]\nx = 0\n",
                preserve_change_ranges=True,
            ),
            1,
        )
        self.assertIn("x = 4", raw.text())
        self.assertTrue(
            raw.editor.markersAtLine(1) & (1 << _CHANGE_MARKER)
        )
        self.assertEqual(
            tabs.tabText(tabs.indexOf(raw)),
            "[Raw]a.ltx",
        )
        self.assertEqual(raw.notice_label.text(), "notice")

    def test_reload_path_skips_pending_input(self):
        tabs = EditorTabs(can_edit=lambda: True)
        self.addCleanup(tabs.deleteLater)
        path = "a.ltx"
        tabs.show_text(
            "[a]\nx = 1\n",
            "[Raw]a.ltx",
            readonly=False,
            source_path=path,
            tab_id="base.raw:a.ltx",
        )
        raw = tabs.get_tab("base.raw:a.ltx")

        raw.editor.setText("[a]\nx = 2\n")
        self.assertTrue(raw.has_pending)
        self.assertEqual(
            tabs.reload_path(
                path,
                "[a]\ny = 3\n",
                skip_pending=True,
                preserve_change_ranges=True,
            ),
            0,
        )
        self.assertTrue(raw.has_pending)
        self.assertIn("x = 2", raw.text())
        self.assertNotIn("y = 3", raw.text())

    def test_resolved_readonly_notice_explains_mode(self):
        from ui.editor import ResolvedView

        view = ResolvedView()
        self.addCleanup(view.deleteLater)
        self.addCleanup(view._lexer_scheduler.stop)

        view.set_editable(False)
        self.assertTrue(view.editor.isReadOnly())
        self.assertFalse(view.notice_label.isHidden())
        self.assertIn("Только чтение", view.notice_label.text())

        view.set_editable(True)
        self.assertFalse(view.editor.isReadOnly())
        self.assertTrue(view.notice_label.isHidden())

        view.set_editing_supported(False)
        view.set_editable(True)
        self.assertTrue(view.editor.isReadOnly())
        self.assertFalse(view.notice_label.isHidden())
        self.assertIn("не привязана", view.notice_label.text())

    def test_missing_owner_tab_shows_message(self):
        tabs = EditorTabs()
        self.addCleanup(tabs.deleteLater)
        widget = tabs.open_missing_owner_tab("plugin.tab", "Plugin")

        self.assertIsInstance(widget, MissingOwnerTab)
        self.assertEqual(
            widget.label.text(),
            "Не обнаружен плагин-владелец вкладки",
        )


class RestoreProjectTabsTest(unittest.TestCase):
    def setUp(self):
        self.app = qapp()

    @staticmethod
    def _save_open_tabs(api):
        records = api._collect_open_tabs()
        if records is None:
            return False
        return api.project.save_tabs(records)

    @staticmethod
    def _load_saved_tabs(api):
        return api.project.load_tabs()

    def _api(self, root, tasks=None, window_service=None):
        events = EventBus()
        api = PlatformApi(
            events,
            SimpleNamespace(register=lambda *a, **k: None),
            tasks,
            _Services(),
            SimpleNamespace(
                projects_dir=Path(root) / "projects",
                app_dir=Path(root),
            ),
            window_service=window_service,
        )
        window = _Window(events)
        api.window = window
        api.router.set_default(TextEditorHandler(window.editor))
        project = api.project.create("restore", save_mode="root")
        _ALIVE.append((api, window))
        return api, window, project

    def test_file_and_plugin_tabs_are_restored(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / "a.ltx"
            source.write_text("[a]\nx = 1\n", encoding="windows-1251")

            api, window, _project = self._api(d)
            api.project.update_draft(source, "[a]\nx = 2\n")
            window.editor.open_file(source, text="[a]\nx = 2\n")
            window.editor.open_tab(
                "ogg_editor.abc",
                "sound.ogg",
                QWidget(),
                owner="ogg_editor",
            )
            window.editor.set_current_tab("ogg_editor.abc")

            self.assertTrue(self._save_open_tabs(api))
            window.editor.close_all_tabs()
            api._restore_editor_tabs(self._load_saved_tabs(api))

            file_tab = window.editor.get_tab("ui.editor")
            self.assertIsNotNone(file_tab)
            self.assertIn("x = 2", file_tab.text())

            plugin_tab = window.editor.get_tab("ogg_editor.abc")
            self.assertIsInstance(plugin_tab, MissingOwnerTab)
            self.assertEqual(
                plugin_tab.label.text(),
                "Не обнаружен плагин-владелец вкладки",
            )
            self.assertEqual(
                window.editor.current_tab_id,
                "ogg_editor.abc",
            )

    @staticmethod
    def _has_change_marker(editor, line):
        return bool(
            editor.markersAtLine(line) & (1 << _CHANGE_MARKER)
        )

    def test_restored_file_tab_keeps_change_markers(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / "a.ltx"
            source.write_text("[a]\nx = 1\n", encoding="windows-1251")

            api, window, project = self._api(d)
            api.project.save_draft(source, "[a]\nx = 2\n")
            window.editor.open_file(source, text="[a]\nx = 2\n")
            self.assertTrue(self._save_open_tabs(api))

            project_id = project.id
            api._begin_project_activation()
            try:
                loaded = api.project.load(project_id)
                api._activate_project_state(
                    loaded,
                    "Проект загружен",
                    saved_tabs=self._load_saved_tabs(api),
                )
            finally:
                api._end_project_activation()

            file_tab = window.editor.get_tab("ui.editor")
            self.assertIsNotNone(file_tab)
            self.assertIn("x = 2", file_tab.text())
            self.assertTrue(self._has_change_marker(file_tab.editor, 1))
            self.assertFalse(self._has_change_marker(file_tab.editor, 0))
            self.assertIn(
                1,
                file_tab._change_margin._scroll_markers._lines,
            )

    def test_restore_recomputes_missing_change_map(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / "a.ltx"
            source.write_text("[a]\nx = 1\n", encoding="windows-1251")

            tasks = TaskService()
            api, window, project = self._api(d, tasks=tasks)
            api.project.save_draft(source, "[a]\nx = 2\n")
            window.editor.open_file(source, text="[a]\nx = 2\n")
            self.assertTrue(self._save_open_tabs(api))

            project_id = project.id
            api._begin_project_activation()
            try:
                loaded = api.project.load(project_id)
                draft = api.project.get_draft(source)
                self.assertIsNotNone(draft)
                draft.change_ranges = None
                api._activate_project_state(
                    loaded,
                    "Проект загружен",
                    saved_tabs=self._load_saved_tabs(api),
                )
            finally:
                api._end_project_activation()

            self.assertTrue(
                self._wait_until(
                    lambda: bool(
                        window.editor.get_tab("ui.editor") is not None
                        and self._has_change_marker(
                            window.editor.get_tab("ui.editor").editor,
                            1,
                        )
                    )
                )
            )

    def test_named_raw_tab_is_restored_with_its_own_id(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / "mod_a.ltx"
            source.write_text("[a]\nx = 1\n", encoding="windows-1251")

            api, window, project = self._api(d)
            api.project.save_draft(source, "[a]\nx = 2\n")
            tab_id = "base.raw:mod_a.ltx"
            self.assertTrue(
                api.show_raw_text(
                    "[a]\nx = 2\n",
                    "[Raw]mod_a.ltx",
                    readonly=False,
                    source_path=source,
                    tab_id=tab_id,
                    owner="base",
                )
            )
            self.assertTrue(self._save_open_tabs(api))

            project_id = project.id
            api._begin_project_activation()
            try:
                loaded = api.project.load(project_id)
                api._activate_project_state(
                    loaded,
                    "Проект загружен",
                    saved_tabs=self._load_saved_tabs(api),
                )
            finally:
                api._end_project_activation()

            tab = window.editor.get_tab(tab_id)
            self.assertIsNotNone(tab)
            self.assertIn("x = 2", tab.text())
            self.assertTrue(self._has_change_marker(tab.editor, 1))

    def test_module_show_raw_text_uses_project_change_map(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / "mod_a.ltx"
            source.write_text("[a]\nx = 1\n", encoding="windows-1251")

            api, window, _project = self._api(d)
            api.project.save_draft(source, "[a]\nx = 2\n")
            tab_id = "base.raw:mod_a.ltx"
            self.assertTrue(
                api.show_raw_text(
                    "[a]\nx = 2\n",
                    "[Raw]mod_a.ltx",
                    readonly=False,
                    source_path=source,
                    tab_id=tab_id,
                    owner="base",
                )
            )

            tab = window.editor.get_tab(tab_id)
            self.assertIsNotNone(tab)
            self.assertTrue(self._has_change_marker(tab.editor, 1))
            self.assertFalse(self._has_change_marker(tab.editor, 0))

    def test_named_raw_tab_is_restored_by_owner_pipeline(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / "mod_items_patch.ltx"
            source.write_text("[a]\nx = 1\n", encoding="windows-1251")

            api, window, _project = self._api(d)
            tab_id = "base.raw:mod_items_patch.ltx"

            class _RawHandler(FileOpenHandler):
                priority = 200

                def can_open(self, path):
                    return Path(path).suffix.lower() == ".ltx"

                def open(self, path, ctx):
                    ctx.show_raw_text(
                        "[a]\nx = 1\n",
                        "DLTX PATCH: mod_items_patch.ltx",
                        readonly=False,
                        source_path=path,
                        notice="DLTX-ПАТЧ",
                        tab_id=tab_id,
                        owner="base",
                    )
                    return True

            api.register_open_handler(_RawHandler(), owner="base")
            window.editor.show_text(
                "[a]\nx = 1\n",
                "DLTX PATCH: mod_items_patch.ltx",
                readonly=False,
                source_path=source,
                notice="DLTX-ПАТЧ",
                tab_id=tab_id,
                owner="base",
            )

            self.assertTrue(self._save_open_tabs(api))
            window.editor.close_all_tabs()
            api._restore_editor_tabs(self._load_saved_tabs(api))

            restored = window.editor.get_tab(tab_id)
            self.assertIsNotNone(restored)
            self.assertIn("x = 1", restored.text())
            self.assertEqual(window.editor.current_tab_id, tab_id)

    def test_create_activation_preserves_tabs_and_marks_invalidated(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / "a.ltx"
            source.write_text("[a]\nx = 1\n", encoding="windows-1251")

            api, window, project = self._api(d)
            tab_id = "base.raw:a.ltx"
            window.editor.show_text(
                "[a]\nx = 1\n",
                "[Raw]a.ltx",
                readonly=True,
                source_path=source,
                tab_id=tab_id,
            )
            records = api._collect_open_tabs()
            self.assertEqual(len(records), 1)

            api.open_document = (
                lambda _path, context=None, **_kwargs: True
            )
            api._activate_project_state(
                project,
                "Проект создан",
                preserve_tabs=records,
            )

            self.assertIsNotNone(window.editor.get_tab(tab_id))
            self.assertTrue(window.editor.is_tab_invalidated(tab_id))
            self.assertTrue(window.editor.is_tab_busy(tab_id))
            widget = window.editor.get_tab(tab_id)
            self.assertTrue(
                window.editor.tabText(
                    window.editor.indexOf(widget)
                ).startswith("[read-only] [Raw]")
            )

            api._complete_reassigned_tabs(source, "base.resolved:a.ltx")
            self.assertFalse(window.editor.is_tab_invalidated(tab_id))
            self.assertFalse(window.editor.is_tab_busy(tab_id))

    def test_project_activation_replaces_tabs_from_session(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / "a.ltx"
            source.write_text("[a]\nx = 1\n", encoding="windows-1251")

            api, window, project = self._api(d)
            window.editor.open_file(source, text="[a]\nx = 1\n")
            window.editor.open_tab(
                "ogg_editor.abc",
                "sound.ogg",
                QWidget(),
                owner="ogg_editor",
            )
            self.assertTrue(self._save_open_tabs(api))

            project_id = project.id
            api._begin_project_activation()
            try:
                loaded = api.project.load(project_id)
                api._activate_project_state(
                    loaded,
                    "Проект загружен",
                    saved_tabs=self._load_saved_tabs(api),
                )
            finally:
                api._end_project_activation()

            self.assertIsNotNone(window.editor.get_tab("ui.editor"))
            self.assertIsInstance(
                window.editor.get_tab("ogg_editor.abc"),
                MissingOwnerTab,
            )

    def _wait_until(self, predicate, timeout=3000):
        loop = QEventLoop()
        timer = QTimer()
        timer.setInterval(10)

        def check():
            if predicate():
                loop.quit()

        timer.timeout.connect(check)
        timer.start()
        QTimer.singleShot(timeout, loop.quit)
        loop.exec_()
        timer.stop()
        return predicate()

    def test_load_project_runs_in_tasks(self):
        with tempfile.TemporaryDirectory() as d:
            tasks = TaskService()
            api, _window, first = self._api(d, tasks=tasks)
            first_id = first.id
            second = api.project.create("second", save_mode="root")
            second_id = second.id
            api.workspace.set_forest(object())

            class _Dialog:
                def __init__(self, *_args, **_kwargs):
                    pass

                def exec_(self):
                    return True

                def selected_id(self):
                    return first_id

            with patch(
                "ui.controllers.project_controller.ProjectLoadDialog",
                _Dialog,
            ):
                api.load_project()
                self.assertTrue(self._wait_until(
                    lambda: bool(
                        api.project.active
                        and api.project.active.id == first_id
                        and not tasks.operations.is_active(
                            "project.load"
                        )
                    )
                ))
            self.assertFalse(
                tasks.operations.is_active("project.load")
            )
            snapshot = tasks.operations.get("project.load")
            self.assertIsNotNone(snapshot)
            self.assertEqual(snapshot.owner, second_id)

    def test_platform_api_checks_tab_owner(self):
        with tempfile.TemporaryDirectory() as d:
            api, window, _project = self._api(d)
            widget = QWidget()
            self.assertFalse(
                api.open_editor_tab(
                    "ui.editor",
                    "Reserved",
                    QWidget(),
                    owner="demo",
                )
            )
            self.assertTrue(
                api.open_editor_tab(
                    "demo.tab",
                    "Demo",
                    widget,
                    owner="demo",
                )
            )
            self.assertFalse(
                api.close_editor_tab("demo.tab", owner="other")
            )
            self.assertTrue(window.editor.has_tab("demo.tab"))
            self.assertTrue(
                api.close_editor_tab("demo.tab", owner="demo")
            )
            self.assertFalse(window.editor.has_tab("demo.tab"))

    def test_platform_api_checks_window_owner(self):
        with tempfile.TemporaryDirectory() as d:
            api, _window, _project = self._api(d)
            widget = QWidget()

            self.assertTrue(
                api.show_module_window(
                    "demo.window",
                    widget,
                    owner="demo",
                )
            )
            self.assertFalse(
                api.close_module_window("demo.window", owner="other")
            )
            self.assertTrue(widget.isVisible())
            self.assertTrue(
                api.close_module_window("demo.window", owner="demo")
            )
            self.assertFalse(widget.isVisible())

    def test_platform_api_open_specs(self):
        with tempfile.TemporaryDirectory() as d:
            api, window, _project = self._api(d)

            self.assertTrue(
                api.open_tab(
                    TabSpec(
                        id="demo.tab",
                        title="Tab",
                        owner="demo",
                        dirty=True,
                        busy=True,
                    ),
                    QWidget(),
                    owner="demo",
                )
            )
            self.assertTrue(window.editor.has_tab("demo.tab"))
            self.assertIn("demo.tab", window.editor._tab_dirty)
            self.assertTrue(
                window.editor.is_tab_busy("demo.tab")
            )

            self.assertTrue(
                api.open_window(
                    WindowSpec(
                        key="demo.window",
                        title="Window",
                        kind="floating",
                        owner="demo",
                        size=(320, 200),
                    ),
                    QWidget(),
                    owner="demo",
                )
            )
            self.assertIn("demo.window", api._window_manager._windows)

            self.assertTrue(
                api.open_dock(
                    DockSpec(
                        key="demo.dock",
                        title="Dock",
                        owner="demo",
                    ),
                    QWidget(),
                    owner="demo",
                )
            )
            self.assertIn("demo.dock", api._docks)

            self.assertTrue(
                api.save_state("demo.state", {"value": 1})
            )
            self.assertEqual(
                api.load_state("demo.state"),
                {"value": 1},
            )

            self.assertFalse(
                api.close_module_window("demo.dock", owner="other")
            )
            self.assertTrue(
                api.close_module_window("demo.dock", owner="demo")
            )
            self.assertNotIn("demo.dock", api._docks)
            self.assertTrue(
                api.close_editor_tab("demo.tab", owner="demo")
            )

    def test_platform_api_restores_dock_geometry(self):
        with tempfile.TemporaryDirectory() as d:
            layout_path = Path(d) / "layout.json"
            service = WindowService(layout_path)
            api, window, _project = self._api(
                d,
                window_service=service,
            )
            self.assertTrue(
                api.open_dock(
                    DockSpec(
                        key="demo.dock",
                        title="Dock",
                        area="left",
                        size=(320, 200),
                        owner="demo",
                    ),
                    QWidget(),
                    owner="demo",
                )
            )
            dock = api._docks["demo.dock"][0]
            self.assertEqual(
                window.dockWidgetArea(dock),
                Qt.LeftDockWidgetArea,
            )
            dock.resize(340, 220)
            api._persist_dock("demo.dock")
            service.save_main_window(window)
            api.close_module_windows()

            events = EventBus()
            service2 = WindowService(layout_path)
            api2 = PlatformApi(
                events,
                SimpleNamespace(register=lambda *a, **k: None),
                None,
                _Services(),
                SimpleNamespace(
                    projects_dir=Path(d) / "projects",
                    app_dir=Path(d),
                ),
                window_service=service2,
            )
            window2 = _Window(events)
            api2.window = window2
            service2.restore_main_window(window2)
            _ALIVE.append((api2, window2))
            saved = WindowService(layout_path).load_dock("demo.dock")
            self.assertGreater(saved["size"][0], 0)
            self.assertGreater(saved["size"][1], 0)
            self.assertTrue(
                api2.open_dock(
                    DockSpec(
                        key="demo.dock",
                        title="Dock",
                        area="right",
                        owner="demo",
                    ),
                    QWidget(),
                    owner="demo",
                )
            )
            dock2 = api2._docks["demo.dock"][0]
            self.assertEqual(
                window2.dockWidgetArea(dock2),
                Qt.LeftDockWidgetArea,
            )
            self.assertFalse(
                api2.open_dock(
                    DockSpec(
                        key="demo.dock",
                        title="Dock",
                        area="right",
                        owner="other",
                    ),
                    QWidget(),
                    owner="other",
                )
            )

    def test_window_spec_dialog_and_closable(self):
        with tempfile.TemporaryDirectory() as d:
            api, _window, _project = self._api(d)
            widget = QWidget()
            self.assertTrue(
                api.open_window(
                    WindowSpec(
                        key="demo.dialog",
                        title="Dialog",
                        kind="dialog",
                        owner="demo",
                        closable=False,
                    ),
                    widget,
                    owner="demo",
                )
            )
            flags = widget.windowFlags()
            self.assertTrue(flags & Qt.Dialog)
            self.assertFalse(flags & Qt.WindowCloseButtonHint)

    def test_window_spec_dialog_executes_qdialog(self):
        with tempfile.TemporaryDirectory() as d:
            api, _window, _project = self._api(d)
            dialog = QDialog()
            QTimer.singleShot(0, dialog.accept)

            self.assertTrue(
                api.open_window(
                    WindowSpec(
                        key="demo.dialog",
                        title="Dialog",
                        kind="dialog",
                        owner="demo",
                    ),
                    dialog,
                    owner="demo",
                )
            )
            self.assertFalse(dialog.isVisible())

    def test_hidden_dock_stays_hidden(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "layout.json"
            service = WindowService(path)
            api, window, _project = self._api(
                d,
                window_service=service,
            )
            window.show()
            self.assertTrue(
                api.open_dock(
                    DockSpec(
                        key="demo.hidden",
                        title="Hidden",
                        owner="demo",
                        visible=False,
                    ),
                    QWidget(),
                    owner="demo",
                )
            )
            dock = api._docks["demo.hidden"][0]
            self.assertFalse(dock.isVisible())
            self.assertFalse(service.load_dock("demo.hidden")["visible"])


if __name__ == "__main__":
    unittest.main()
