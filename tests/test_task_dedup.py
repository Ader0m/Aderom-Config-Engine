# -*- coding: utf-8 -*-
"""P2-04: единый контракт задач, helper зависимостей VFS, без поколений."""

from __future__ import annotations

import ast
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.support import ROOT, SRC  # noqa: F401
from tests.item_domain_support import make_viewer_feature
from tests.qt_support import qapp

from sdk.contracts import GraphNode, SectionGraph
from ui.platform.operations import OperationRegistry, RUNNING
from ui.platform.task_runner import TaskRunnerMixin, active_vfs_dependencies
from ui.platform.tasks import TaskService
from modules.base.section_graph import SectionGraphFeature
from modules.ogg_editor.module import OggEditorModule
from ui.controllers.vfs_search_actions import VfsSearchAction

_app = qapp()


class _Handle:
    def __init__(self):
        self.cancelled = False

    def cancel(self):
        self.cancelled = True


class _Tasks:
    """Минимальный TaskService-подобный дублёр для контракта."""

    def __init__(self, active=(), fail=False):
        self.active = set(active)
        self.fail = fail
        self.calls = []
        self.handles = []

    def operation_active(self, key):
        return key in self.active

    def run(self, work, **kwargs):
        if self.fail:
            raise RuntimeError("launch failed")
        handle = _Handle()
        self.handles.append(handle)
        self.calls.append((work, kwargs))
        return handle


class TaskDedupStaticTest(unittest.TestCase):
    SCOPE = (
        "modules/base/section_graph.py",
        "modules/base/ltx_open.py",
        "modules/base/xml_open.py",
        "modules/item_browser/item_viewer.py",
        "modules/ogg_editor/explorer.py",
        "modules/ogg_editor/module.py",
        "modules/ogg_editor/editor_tab.py",
        "ui/controllers/project_controller.py",
        "ui/controllers/vfs_search_actions.py",
    )
    FORBIDDEN_ATTRS = {
        "_running",
        "_inflight",
        "_scan_revision",
        "_filter_revision",
        "_drop_revision",
        "_fields_revision",
        "_fields_batch",
        "_scan_task",
        "_filter_task",
        "_drop_task",
        "_fields_task",
        "_request_seq",
        "_stale_seq",
        "_project_seq",
        "_root_resolve_seq",
        "_entry_refresh_seq",
        "_entry_refresh_tokens",
        "_active_key",
        "_close_flush_running",
        "_close_cleanup_running",
        "_project_activation_running",
        "_patch_write_running",
        "_autosave_running",
    }

    @staticmethod
    def _chain(node):
        parts = []
        while isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        if isinstance(node, ast.Name):
            parts.append(node.id)
        return ".".join(reversed(parts))

    def test_no_local_task_flags_generations_or_raw_task_launches(self):
        offenders = []
        for relative in self.SCOPE:
            path = ROOT / "src" / relative
            tree = ast.parse(
                path.read_text(encoding="utf-8"),
                filename=str(path),
            )
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute):
                    if node.attr in self.FORBIDDEN_ATTRS:
                        offenders.append(
                            "%s:%d attr %s"
                            % (relative, node.lineno, node.attr)
                        )
                if isinstance(node, ast.Call):
                    chain = self._chain(node.func)
                    if chain == "tasks.run" or chain.endswith(
                        ".tasks.run"
                    ):
                        offenders.append(
                            "%s:%d raw %s"
                            % (relative, node.lineno, chain)
                        )
        self.assertEqual(offenders, [])

    def test_canonical_components_expose_one_run_task_contract(self):
        from modules.base.ltx_open import LtxFileOpener
        from modules.base.xml_open import XmlFileOpener
        from modules.item_browser.item_viewer import ItemViewerFeature
        from modules.ogg_editor.editor_tab import OggEditorTab
        from modules.ogg_editor.explorer import OggExplorerWindow
        from ui.controllers.project_controller import ProjectControllerMixin

        for cls in (
            LtxFileOpener,
            XmlFileOpener,
            SectionGraphFeature,
            ItemViewerFeature,
            OggEditorModule,
            OggEditorTab,
            OggExplorerWindow,
            ProjectControllerMixin,
            VfsSearchAction,
        ):
            self.assertTrue(callable(cls._run_task), cls.__name__)


class RunTaskContractTest(unittest.TestCase):
    def test_module_run_task_passes_contract_and_cancels_previous(self):
        tasks = _Tasks()
        module = OggEditorModule()
        module.ctx = SimpleNamespace(tasks=tasks)
        previous = _Handle()
        dep = lambda: ("vfs.prebuild",)
        logs = []
        done = []
        handle = module._run_task(
            lambda _log: None,
            lambda result, error: done.append((result, error)),
            operation_key="ogg_editor.demo",
            title="Demo",
            on_log=logs.append,
            depends_on=dep,
            cancel_handle=previous,
            on_error=lambda exc: done.append(("error", str(exc))),
        )
        self.assertIs(handle, tasks.handles[0])
        self.assertTrue(previous.cancelled)
        _work, kwargs = tasks.calls[0]
        self.assertEqual(kwargs["operation_key"], "ogg_editor.demo")
        self.assertEqual(kwargs["title"], "Demo")
        self.assertEqual(kwargs["on_log"], logs.append)
        self.assertIs(kwargs["depends_on"], dep)

    def test_module_run_task_reports_launch_error_once(self):
        tasks = _Tasks(fail=True)
        module = OggEditorModule()
        module.ctx = SimpleNamespace(tasks=tasks)
        errors = []
        result = module._run_task(
            lambda _log: None,
            lambda *_args: None,
            operation_key="ogg_editor.fail",
            title="Fail",
            on_error=errors.append,
        )
        self.assertIs(result, False)
        self.assertEqual(len(errors), 1)
        self.assertIn("launch failed", str(errors[0]))

    def test_ui_run_task_passes_owner_and_dependencies(self):
        tasks = _Tasks()
        logs = []

        class Runner(TaskRunnerMixin):
            def __init__(self):
                self.tasks = tasks

        runner = Runner()
        previous = _Handle()
        dep = lambda: ("vfs.rebuild",)
        handle = runner._run_task(
            lambda _log: None,
            lambda *_args: None,
            operation_key="project.demo",
            title="Demo",
            owner="proj-1",
            on_log=logs.append,
            depends_on=dep,
            cancel_handle=previous,
        )
        self.assertIs(handle, tasks.handles[0])
        self.assertTrue(previous.cancelled)
        _work, kwargs = tasks.calls[0]
        self.assertEqual(kwargs["operation_key"], "project.demo")
        self.assertEqual(kwargs["title"], "Demo")
        self.assertEqual(kwargs["owner"], "proj-1")
        self.assertEqual(kwargs["on_log"], logs.append)
        self.assertIs(kwargs["depends_on"], dep)

    def test_repeated_run_task_uses_single_flight_operation_key(self):
        qapp()
        tasks = TaskService()
        self.addCleanup(lambda: tasks.shutdown(1000))
        started = threading.Event()
        release = threading.Event()
        calls = []

        def work(_log):
            calls.append(1)
            started.set()
            release.wait(2.0)

        class Runner(TaskRunnerMixin):
            def __init__(self):
                self.tasks = tasks

        runner = Runner()
        first = runner._run_task(
            work,
            operation_key="project.dup",
            title="Dup",
            owner="<platform>",
        )
        self.assertTrue(first is not False)
        second = runner._run_task(
            work,
            operation_key="project.dup",
            title="Dup",
            owner="<platform>",
        )
        self.assertIs(first, second)
        self.assertEqual(first.duplicate_count, 1)
        self.assertTrue(started.wait(2.0))
        release.set()
        deadline = time.monotonic() + 2.0
        app = qapp()
        while not first.is_finished and time.monotonic() < deadline:
            app.processEvents()
        self.assertTrue(first.is_finished)
        self.assertEqual(calls, [1])


class VfsDependencyHelperTest(unittest.TestCase):
    def test_active_vfs_dependencies_returns_real_active_keys(self):
        operations = OperationRegistry()
        operations.upsert_external(
            "vfs.rebuild", owner="<platform>", state=RUNNING
        )
        operations.upsert_external(
            "vfs.prebuild", owner="<platform>", state=RUNNING
        )
        self.assertEqual(
            active_vfs_dependencies(operations),
            ("vfs.rebuild", "vfs.prebuild"),
        )
        self.assertEqual(
            active_vfs_dependencies(operations, include_prebuild=False),
            ("vfs.rebuild",),
        )

    def test_section_graph_task_depends_on_vfs_rebuild_and_prebuild(self):
        tasks = _Tasks(active=("vfs.rebuild", "vfs.prebuild"))

        class _Ui:
            def project_overlay(self):
                return None

            def set_status(self, *_args, **_kwargs):
                pass

            def log(self, *_args, **_kwargs):
                pass

            def log_status(self, *_args, **_kwargs):
                pass

            def show_error(self, *_args, **_kwargs):
                pass

        ctx = SimpleNamespace(
            tasks=tasks,
            ui=_Ui(),
            services=SimpleNamespace(),
            paths=SimpleNamespace(key=lambda value: str(value).lower()),
        )
        session = SimpleNamespace(
            forest=object(),
            config_dir=Path("configs"),
            has_tree=True,
        )
        feature = SectionGraphFeature(ctx, session)
        feature._request_graph("test_section", False)
        self.assertEqual(len(tasks.calls), 1)
        _work, kwargs = tasks.calls[0]
        self.assertEqual(kwargs["operation_key"], "section.graph:test_section:resolved")
        self.assertTrue(kwargs["title"])
        self.assertTrue(callable(kwargs["depends_on"]))
        self.assertEqual(
            kwargs["depends_on"](),
            ("vfs.rebuild", "vfs.prebuild"),
        )

    def test_section_graph_ignores_stale_result_after_new_request(self):
        tasks = _Tasks()
        ui_calls = []

        class _Ui:
            def project_overlay(self):
                return None

            def set_status(self, message, *_args, **_kwargs):
                ui_calls.append(("status", message))

            def log(self, message, *_args, **_kwargs):
                ui_calls.append(("log", message))

            def log_status(self, *_args, **_kwargs):
                pass

            def show_error(self, message):
                ui_calls.append(("error", message))

        ctx = SimpleNamespace(
            tasks=tasks,
            ui=_Ui(),
            services=SimpleNamespace(),
            paths=SimpleNamespace(key=lambda value: str(value).lower()),
        )
        session = SimpleNamespace(
            forest=object(),
            config_dir=Path("configs"),
            has_tree=True,
        )
        feature = SectionGraphFeature(ctx, session)
        feature._request_graph("first", False)
        old_kwargs = tasks.calls[0][1]
        result = SectionGraph(
            section_name="first",
            root=GraphNode(
                display_name="root",
                file_path=Path("a.ltx"),
                first_match_line=1,
            ),
            children=(),
        )
        feature._request_graph("second", False)
        self.assertTrue(tasks.handles[0].cancelled)
        # Старый результат (через переданный on_done) не должен
        # перезаписать новый запрос.
        old_kwargs["on_done"]((result, None), None)
        self.assertIsNone(feature._live_section)


class VfsSearchTaskDedupTest(unittest.TestCase):
    def _action(self, api, tasks):
        return VfsSearchAction(api, SimpleNamespace(), tasks)

    def test_cancel_active_searches_uses_operation_registry(self):
        operations = OperationRegistry()
        operations.upsert_external(
            "vfs.search:old", owner="<platform>", state=RUNNING
        )
        operations.upsert_external(
            "vfs.search:keep", owner="<platform>", state=RUNNING
        )
        cancelled = []

        class _Api:
            def __init__(self):
                self.operations = operations
                self.events = SimpleNamespace(
                    subscribe=lambda *_a, **_k: SimpleNamespace(
                        unsubscribe=lambda: None
                    )
                )

            def cancel_operation(self, key):
                cancelled.append(key)
                return True

        action = self._action(_Api(), _Tasks())
        action._cancel_active_searches(keep="vfs.search:keep")
        self.assertEqual(cancelled, ["vfs.search:old"])

    def test_cancelled_search_result_is_not_applied(self):
        qapp()
        operations = OperationRegistry()
        forest = SimpleNamespace(cache_id="forest-1", scan_dir=Path("configs"))

        class _Api:
            def __init__(self):
                self.operations = operations
                self.workspace = SimpleNamespace(forest=forest)
                self.events = SimpleNamespace(
                    subscribe=lambda *_a, **_k: SimpleNamespace(
                        unsubscribe=lambda: None
                    )
                )
                self.statuses = []
                self.logs = []
                self.errors = []
                self.project = SimpleNamespace(
                    content_revision="overlay-1",
                )

            def project_overlay(self):
                return SimpleNamespace(
                    source_files={},
                )

            def cancel_operation(self, key):
                return self.operations.cancel(key)

            def log(self, message):
                self.logs.append(str(message))

            def set_status(self, message, *_args):
                self.statuses.append(str(message))

            def show_error(self, message):
                self.errors.append(str(message))

            def open_window(self, *_args):
                return True

        class _DeferredTasks:
            def __init__(self):
                self.runs = []

            def run(self, fn, **kwargs):
                self.runs.append((fn, kwargs))
                return object()

        tasks = _DeferredTasks()
        action = self._action(_Api(), tasks)
        action._search("needle", False)
        self.addCleanup(action._dialog.close)
        self.assertEqual(len(tasks.runs), 1)
        _fn, kwargs = tasks.runs[0]
        operation_key = kwargs["operation_key"]
        operations.upsert_external(
            operation_key,
            owner="<platform>",
            title="Поиск по VFS",
            state="cancelled",
        )
        kwargs["on_done"](None, None)
        self.assertIn("Поиск по VFS отменён", action.api.statuses)
        self.assertEqual(action._dialog.tree.topLevelItemCount(), 0)


class ItemBrowserTaskDedupTest(unittest.TestCase):
    def test_item_viewer_uses_shared_run_task_without_local_tokens(self):
        from tests.test_item_viewer_show import (
            _Ctx,
            _Events,
            _Session,
            _WaitingTasks,
        )
        from modules.item_browser.item_viewer import ItemViewerFeature

        ctx = _Ctx()
        ctx.events = _Events()
        ctx.tasks = _WaitingTasks()
        feature = make_viewer_feature(ctx, _Session())
        try:
            for name in (
                "_request_seq",
                "_stale_seq",
                "_project_seq",
                "_root_resolve_seq",
                "_entry_refresh_seq",
                "_entry_refresh_tokens",
            ):
                self.assertFalse(hasattr(feature, name), name)

            feature._tab_id = "tab"
            feature._request_entry_refresh("tab", "item")
            feature._request_entry_refresh("tab", "item")
            self.assertEqual(len(ctx.tasks.calls), 2)
            first_kwargs = ctx.tasks.calls[0][2]
            second_kwargs = ctx.tasks.calls[1][2]
            self.assertEqual(
                first_kwargs["operation_key"],
                second_kwargs["operation_key"],
            )
            self.assertEqual(
                first_kwargs["operation_key"],
                "items.entry:tab:item",
            )
            self.assertTrue(first_kwargs["title"])

            # После закрытия результат старой задачи не применяется.
            feature._disposed = True
            _work, on_done, _kwargs = ctx.tasks.calls[0]
            on_done(None, "late")
            self.assertNotIn("item", feature._entry_by_section)
        finally:
            feature.close()


if __name__ == "__main__":
    unittest.main()
