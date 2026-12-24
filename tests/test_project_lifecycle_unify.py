# -*- coding: utf-8 -*-
"""P2-03: единый жизненный цикл проекта create/load/delete/close/flush.

Проверяет, что:
- ``ProjectService.create`` не вызывает внутренний ``load`` в обход UI;
- ``save_tabs``/``load_tabs`` выполняются в фоновой задаче, а не в
  UI-потоке контроллера;
- закрытие/сохранение проекта пишут вкладки и черновики.
"""

import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.support import SRC  # noqa: F401

from PyQt5.QtCore import QEventLoop, QTimer

from app.projects import ProjectService
from tests.qt_support import qapp
from ui.bus import EventBus
from ui.file_open_router import TextEditorHandler
from ui.platform_api import PlatformApi
from ui.platform.tasks import TaskService
from tests.test_project_tabs import _Services, _Window


class _LifecycleTasks:
    """Отложенные задачи с доставкой on_log в UI-поток при завершении."""

    def __init__(self):
        self.calls = []
        self.cancelled = []

    def run(self, fn, on_done=None, on_log=None, **kwargs):
        self.calls.append((fn, on_done, on_log, dict(kwargs)))
        return object()

    def cancel_owner(self, owner):
        self.cancelled.append(str(owner))
        return 1

    def cancel_operation(self, key):
        return True

    def complete_next(self):
        fn, on_done, on_log, _kwargs = self.calls.pop(0)

        def log(message):
            if on_log is not None:
                on_log(message)

        try:
            result = fn(log)
        except Exception as exc:
            if on_done is not None:
                on_done(None, exc)
        else:
            if on_done is not None:
                on_done(result, None)


class ProjectServiceLifecycleTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.service = ProjectService(self.root / "projects")
        self.source = self.root / "configs" / "a.ltx"
        self.source.parent.mkdir(parents=True)
        self.source.write_text("[a]\nx = 1\n", encoding="cp1251")

    def test_create_does_not_call_internal_load(self):
        old = self.service.create("old")
        self.service.update_draft(self.source, "[a]\nx = 2\n")

        with patch.object(
            self.service,
            "load",
            side_effect=AssertionError("create не должен вызывать load"),
        ):
            new = self.service.create("new")

        self.assertIs(self.service.active, new)
        self.assertEqual(
            sorted(item.name for item in self.service.list_projects()),
            ["new", "old"],
        )

        # Старый проект был сохранён штатным close/flush, а не потерян.
        self.service.close()
        loaded = self.service.load(old.id)
        self.assertEqual(loaded.id, old.id)
        self.assertEqual(
            self.service.get_text(self.source),
            "[a]\nx = 2\n",
        )

    def test_activation_failure_restores_previous_without_load(self):
        old = self.service.create("old")
        self.service.update_draft(self.source, "[a]\nx = 3\n")
        original_activate = self.service.session.activate
        failed = [False]

        def activate(project):
            if project.name == "new" and not failed[0]:
                failed[0] = True
                raise RuntimeError("activate failed")
            return original_activate(project)

        self.service.session.activate = activate
        with patch.object(
            self.service,
            "load",
            side_effect=AssertionError("create не должен вызывать load"),
        ):
            with self.assertRaises(RuntimeError):
                self.service.create("new")

        self.assertIs(self.service.active, old)
        self.assertEqual(
            self.service.get_text(self.source),
            "[a]\nx = 3\n",
        )
        self.assertEqual(
            [path.name for path in (self.root / "projects").iterdir()],
            [old.root_dir.name],
        )

    def test_single_create_load_delete_close_flush_scenario(self):
        project = self.service.create("life")
        self.service.update_draft(self.source, "[a]\nx = 2\n")
        self.service.flush()
        self.assertFalse(self.service.get_draft(self.source).is_dirty)

        self.service.save_tabs(
            [
                {
                    "tab_id": "ui.editor",
                    "title": "a.ltx",
                    "kind": "editor",
                    "source_path": str(self.source),
                    "active": True,
                }
            ]
        )
        project_id = project.id
        root = project.root_dir
        self.service.close()
        self.assertFalse(self.service.is_active)

        loaded = self.service.load(project_id)
        self.assertEqual(loaded.id, project_id)
        self.assertEqual(
            self.service.get_text(self.source),
            "[a]\nx = 2\n",
        )
        self.assertEqual(
            [record["tab_id"] for record in self.service.load_tabs()],
            ["ui.editor"],
        )

        self.assertTrue(self.service.delete_active_project())
        self.assertFalse(self.service.is_active)
        self.assertFalse(root.exists())


class ProjectControllerLifecycleTest(unittest.TestCase):
    def setUp(self):
        self.app = qapp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.source = self.root / "configs" / "a.ltx"
        self.source.parent.mkdir(parents=True)
        self.source.write_text("[a]\nx = 1\n", encoding="cp1251")
        self.tasks = _LifecycleTasks()
        self.api, self.window = self._api(self.tasks)

    def tearDown(self):
        window = getattr(self, "window", None)
        if window is not None:
            try:
                window.editor.close()
            except Exception:
                pass

    def _api(self, tasks):
        events = EventBus()
        api = PlatformApi(
            events,
            SimpleNamespace(register=lambda *a, **k: None),
            tasks,
            _Services(),
            SimpleNamespace(
                projects_dir=self.root / "projects",
                app_dir=self.root,
            ),
        )
        window = _Window(events)
        api.window = window
        api.router.set_default(TextEditorHandler(window.editor))
        api.workspace.set_forest(object())
        return api, window

    @staticmethod
    def _create_dialog(name):
        class _Dialog:
            def __init__(self, *_args, **_kwargs):
                pass

            def exec_(self):
                return True

            def project_name(self):
                return name

            def project_directory(self):
                return ""

            def save_mode(self):
                return "root"

            def xml_patch_mode(self):
                return "xml"

            def module_setting_values(self):
                return {}

        return _Dialog

    def test_create_saves_previous_tabs_in_task_not_ui(self):
        old = self.api.project.create("old")
        self.api.project.update_draft(self.source, "[a]\nx = 2\n")
        self.window.editor.open_file(self.source, text="[a]\nx = 2\n")

        calls = []
        original_save = self.api.project.save_tabs

        def tracking_save(tabs):
            calls.append(list(tabs))
            return original_save(tabs)

        self.api.project.save_tabs = tracking_save

        with patch(
            "ui.controllers.project_controller.ProjectCreateDialog",
            self._create_dialog("new"),
        ):
            self.api.create_project()
            # До выполнения фоновой задачи вкладки не пишутся в UI-потоке.
            self.assertEqual(calls, [])

        self.assertEqual(
            self.tasks.calls[-1][3].get("operation_key"),
            "project.create",
        )
        self.tasks.complete_next()

        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0]["tab_id"], "ui.editor")
        self.assertNotEqual(self.api.project.active.id, old.id)
        self.assertTrue(
            (old.root_dir / "tabs.json").is_file()
        )

    def test_load_reads_and_writes_tabs_in_tasks_not_ui(self):
        old = self.api.project.create("old")
        self.api.project.update_draft(self.source, "[a]\nx = 2\n")
        self.window.editor.open_file(self.source, text="[a]\nx = 2\n")

        new = self.api.project.create("new")
        new_source = self.root / "configs" / "b.ltx"
        new_source.write_text("[b]\ny = 1\n", encoding="cp1251")
        self.api.project.save_tabs(
            [
                {
                    "tab_id": "ui.editor",
                    "title": "b.ltx",
                    "kind": "editor",
                    "source_path": str(new_source),
                    "active": True,
                }
            ]
        )
        self.api.project.load(old.id)
        old_id = old.id
        new_id = new.id

        calls = []
        original_save = self.api.project.save_tabs
        original_load = self.api.project.load_tabs

        def tracking_save(tabs):
            calls.append(("save", list(tabs)))
            return original_save(tabs)

        def tracking_load():
            calls.append(("load", None))
            return original_load()

        self.api.project.save_tabs = tracking_save
        self.api.project.load_tabs = tracking_load

        class _Dialog:
            def __init__(self, *_args, **_kwargs):
                pass

            def exec_(self):
                return True

            def selected_id(self):
                return new_id

        with patch(
            "ui.controllers.project_controller.ProjectLoadDialog",
            _Dialog,
        ):
            self.api.load_project()
            # Список проектов — первая фоновая задача.
            first_key = self.tasks.calls[-1][3].get("operation_key")
            self.assertEqual(first_key, "project.list")
            self.assertEqual(calls, [])
            self.tasks.complete_next()
            # После диалога загрузка проекта — вторая задача.
            second_key = self.tasks.calls[-1][3].get("operation_key")
            self.assertEqual(second_key, "project.load")
            self.assertEqual(calls, [])
            self.assertEqual(self.api.project.active.id, old_id)
        self.tasks.complete_next()

        self.assertEqual([name for name, _ in calls], ["save", "load"])
        self.assertEqual(self.api.project.active.id, new_id)
        self.assertTrue((old.root_dir / "tabs.json").is_file())
        # Файловая вкладка открывается каноническим маршрутом (фоновой
        # задачей), поэтому доводим её открытие до конца.
        for _ in range(10):
            if (
                self.window.editor.get_tab("ui.editor") is not None
                or not self.tasks.calls
            ):
                break
            self.tasks.complete_next()
        # Вкладка нового проекта восстановлена из прочитанных в фоне записей.
        tab = self.window.editor.get_tab("ui.editor")
        self.assertIsNotNone(tab)
        self.assertIn("y = 1", tab.text())

    def test_activate_state_does_not_load_tabs_in_ui_thread(self):
        project = self.api.project.create("ui")
        with patch.object(
            self.api.project,
            "load_tabs",
            side_effect=AssertionError("UI-поток не читает вкладки"),
        ):
            self.api._activate_project_state(
                project,
                "Проект загружен",
                saved_tabs=[],
            )

    def test_close_flushes_drafts_and_saves_tabs_in_task(self):
        project = self.api.project.create("close")
        self.api.project.update_draft(self.source, "[a]\nx = 2\n")
        self.window.editor.open_file(self.source, text="[a]\nx = 2\n")
        tabs_path = project.root_dir / "tabs.json"
        self.assertFalse(tabs_path.is_file())

        self.assertFalse(self.api.on_app_close())
        # До выполнения фоновой задачи черновик и вкладки не пишутся.
        self.assertTrue(self.api.project.get_draft(self.source).is_dirty)
        self.assertFalse(tabs_path.is_file())
        self.assertEqual(
            self.tasks.calls[-1][3].get("operation_key"),
            "project.close:%s" % project.id,
        )

        self.tasks.complete_next()
        self.assertFalse(self.api.project.get_draft(self.source).is_dirty)
        self.assertTrue(tabs_path.is_file())
        payload = json.loads(tabs_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["tabs"][0]["tab_id"], "ui.editor")
        self.assertTrue(self.api.on_app_close())
        discovered = self.api.project.get_draft(self.source)
        self.assertEqual(discovered.current_text, "[a]\nx = 2\n")


class ProjectControllerTabsThreadTest(unittest.TestCase):
    """Реальный TaskService: tabs.json читается и пишется не в UI-потоке."""

    def setUp(self):
        self.app = qapp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.tasks = TaskService()
        self.addCleanup(self.tasks.shutdown, 1000)
        self.source = self.root / "configs" / "a.ltx"
        self.source.parent.mkdir(parents=True)
        self.source.write_text("[a]\nx = 1\n", encoding="cp1251")
        events = EventBus()
        self.api = PlatformApi(
            events,
            SimpleNamespace(register=lambda *a, **k: None),
            self.tasks,
            _Services(),
            SimpleNamespace(
                projects_dir=self.root / "projects",
                app_dir=self.root,
            ),
        )
        self.window = _Window(events)
        self.addCleanup(self.window.editor.close)
        self.api.window = self.window
        self.api.router.set_default(TextEditorHandler(self.window.editor))
        self.api.workspace.set_forest(object())

    def _wait_until(self, predicate, timeout=5000):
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

    def test_load_project_tabs_io_runs_outside_ui_thread(self):
        old = self.api.project.create("old")
        self.api.project.update_draft(self.source, "[a]\nx = 2\n")
        self.window.editor.open_file(self.source, text="[a]\nx = 2\n")

        new = self.api.project.create("new")
        new_source = self.root / "configs" / "b.ltx"
        new_source.write_text("[b]\ny = 1\n", encoding="cp1251")
        self.api.project.save_tabs(
            [
                {
                    "tab_id": "ui.editor",
                    "title": "b.ltx",
                    "kind": "editor",
                    "source_path": str(new_source),
                    "active": True,
                }
            ]
        )
        self.api.project.load(old.id)

        threads = []
        original_save = self.api.project.save_tabs
        original_load = self.api.project.load_tabs

        def tracking_save(tabs):
            threads.append(("save", threading.current_thread()))
            return original_save(tabs)

        def tracking_load():
            threads.append(("load", threading.current_thread()))
            return original_load()

        self.api.project.save_tabs = tracking_save
        self.api.project.load_tabs = tracking_load

        class _Dialog:
            def __init__(self, *_args, **_kwargs):
                pass

            def exec_(self):
                return True

            def selected_id(self):
                return new.id

        with patch(
            "ui.controllers.project_controller.ProjectLoadDialog",
            _Dialog,
        ):
            self.api.load_project()
            self.assertTrue(
                self._wait_until(
                    lambda: bool(
                        self.api.project.active is not None
                        and self.api.project.active.id == new.id
                        and not self.tasks.operations.is_active(
                            "project.load"
                        )
                    )
                )
            )

        self.assertEqual([name for name, _ in threads], ["save", "load"])
        self.assertTrue(
            all(thread is not threading.main_thread() for _, thread in threads)
        )
        tab = self.window.editor.get_tab("ui.editor")
        self.assertIsNotNone(tab)
        self.assertIn("y = 1", tab.text())


if __name__ == "__main__":
    unittest.main()
