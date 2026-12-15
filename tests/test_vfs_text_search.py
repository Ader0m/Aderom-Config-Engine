# -*- coding: utf-8 -*-
"""Полнотекстовый поиск по VFS: ядро и окно результатов."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.support import SRC  # noqa: F401

from core.tools.text_search import (
    TextSearchCancelled,
    search_text_files,
)
from tests.qt_support import qapp
from ui.controllers.vfs_search_actions import VfsSearchAction
from ui.platform.operations import OperationRegistry
from ui.vfs_search import VfsSearchDialog

_app = qapp()


class TextSearchFilesTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name) / "configs"
        self.root.mkdir()

    def _write(self, relative, text, encoding="utf-8"):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding=encoding)
        return path

    def test_finds_literal_in_text_files_only(self):
        ltx = self._write(
            "a.ltx",
            "[section]\nvalue = Needle\nNeedle again\n",
        )
        xml = self._write("sub/b.xml", "<root>needle</root>\n")
        script = self._write("sub/c.script", "local x = 'NEEDLE'\n")
        lua = self._write("d.lua", "print('needle')\n")
        self._write("binary.dds", "needle", encoding="cp1251")

        result = search_text_files(self.root, "needle")

        self.assertEqual(result.files_scanned, 4)
        self.assertEqual(result.files_matched, 4)
        self.assertEqual(result.total_matches, 5)
        by_path = {match.path: match for match in result.matches}
        self.assertEqual(by_path[ltx].matches, 2)
        self.assertEqual(by_path[ltx].first_line, 2)
        self.assertEqual(by_path[ltx].snippet, "value = Needle")
        self.assertEqual(by_path[xml].first_line, 1)
        self.assertEqual(by_path[script].matches, 1)
        self.assertEqual(by_path[lua].matches, 1)

    def test_result_carries_snapshot_and_overlay_tokens(self):
        self._write("a.ltx", "needle\n")

        result = search_text_files(
            self.root,
            "needle",
            snapshot_id="snapshot-1",
            overlay_revision="overlay-1",
        )

        self.assertEqual(result.snapshot_id, "snapshot-1")
        self.assertEqual(result.overlay_revision, "overlay-1")

    def test_result_limit_keeps_total_counts(self):
        for index in range(5):
            self._write("f%d.ltx" % index, "needle\n")

        result = search_text_files(self.root, "needle", max_files=2)

        self.assertEqual(len(result.matches), 2)
        self.assertEqual(result.files_matched, 5)
        self.assertEqual(result.total_matches, 5)
        self.assertTrue(result.truncated)

    def test_case_sensitive_option(self):
        self._write("a.ltx", "needle\nNeedle\n")

        insensitive = search_text_files(self.root, "needle")
        sensitive = search_text_files(
            self.root,
            "needle",
            case_sensitive=True,
        )

        self.assertEqual(insensitive.total_matches, 2)
        self.assertEqual(sensitive.total_matches, 1)

    def test_overlay_replaces_and_adds_files(self):
        existing = self._write("a.ltx", "[a]\nold = 1\n")
        outside = Path(self._temp.name) / "outside.ltx"
        outside.write_text("needle", encoding="utf-8")

        result = search_text_files(
            self.root,
            "needle",
            source_files={
                existing: "[a]\nnew = needle\n",
                self.root / "new" / "b.ltx": "needle draft\n",
                outside: "needle outside\n",
            },
        )

        self.assertEqual(result.files_matched, 2)
        by_name = {
            match.relative_path.replace("\\", "/"): match
            for match in result.matches
        }
        self.assertEqual(by_name["a.ltx"].first_line, 2)
        self.assertEqual(by_name["new/b.ltx"].first_line, 1)
        self.assertNotIn("outside.ltx", by_name)

    def test_cp1251_text_is_read(self):
        self._write("a.ltx", "[секция]\nзначение = игла\n", encoding="cp1251")

        result = search_text_files(self.root, "игла")

        self.assertEqual(result.files_matched, 1)
        self.assertEqual(result.matches[0].snippet, "значение = игла")

    def test_tree_service_searches_scan_dir(self):
        from core.services.tree import TreeServices

        self._write("a.ltx", "needle\n")
        service = TreeServices(None, None)

        result = service.search_text(
            SimpleNamespace(scan_dir=self.root),
            "needle",
        )

        self.assertEqual(result.files_matched, 1)
        self.assertEqual(result.matches[0].relative_path, "a.ltx")

    def test_cancellation_stops_the_search(self):
        self._write("a.ltx", "needle\n")
        checks = {"count": 0}

        def cancelled():
            checks["count"] += 1
            return checks["count"] > 1

        with self.assertRaises(TextSearchCancelled):
            search_text_files(
                self.root,
                "needle",
                cancel_check=cancelled,
            )


class VfsSearchDialogTest(unittest.TestCase):
    def _dialog(self, searched, opened):
        dialog = VfsSearchDialog(
            on_search=lambda query, case: searched.append((query, case)),
            on_open=lambda match, query: opened.append((match, query)),
        )
        self.addCleanup(dialog.close)
        return dialog

    def test_search_button_passes_query_and_case_flag(self):
        searched = []
        dialog = self._dialog(searched, [])
        dialog.query_edit.setText("  needle  ")
        dialog.case_check_box.setChecked(True)

        dialog.search_button.click()

        self.assertEqual(searched, [("needle", True)])
        self.assertFalse(dialog.search_button.isEnabled())
        self.assertFalse(dialog.open_button.isEnabled())
        self.assertIn("Поиск: needle", dialog.info_label.text())

    def test_truncated_result_reports_shown_and_total(self):
        dialog = self._dialog([], [])
        match = SimpleNamespace(
            path=Path("configs/a.ltx"),
            relative_path="a.ltx",
            matches=1,
            first_line=1,
            snippet="needle",
        )
        result = SimpleNamespace(
            query="needle",
            matches=(match,),
            files_scanned=10,
            files_matched=5,
            total_matches=7,
            truncated=True,
        )

        dialog.show_results(result)

        text = dialog.info_label.text()
        self.assertIn("Показано файлов: 1 из 5", text)
        self.assertEqual(dialog.tree.topLevelItemCount(), 1)

    def test_results_are_shown_and_opened_with_result_query(self):
        opened = []
        dialog = self._dialog([], opened)
        match = SimpleNamespace(
            path=Path("configs/a.ltx"),
            relative_path="a.ltx",
            matches=2,
            first_line=3,
            snippet="needle here",
        )
        result = SimpleNamespace(
            query="needle",
            matches=(match,),
            files_scanned=10,
            files_matched=1,
            total_matches=2,
        )

        dialog.show_results(result, elapsed=0.25)
        dialog._open_current()

        self.assertTrue(dialog.search_button.isEnabled())
        self.assertEqual(dialog.tree.topLevelItemCount(), 1)
        item = dialog.tree.topLevelItem(0)
        self.assertEqual(
            [item.text(column) for column in range(4)],
            ["a.ltx", "2", "3", "needle here"],
        )
        self.assertIn("файлов проверено: 10", dialog.info_label.text().lower())
        self.assertEqual(opened, [(match, "needle")])


class VfsSearchActionTest(unittest.TestCase):
    class _Events:
        def __init__(self):
            self.subscriptions = []

        def subscribe(self, name, callback, **_kwargs):
            self.subscriptions.append((name, callback))
            return SimpleNamespace(unsubscribe=lambda: None)

    class _Api:
        def __init__(self, forest):
            self.workspace = SimpleNamespace(forest=forest)
            self.operations = OperationRegistry()
            self.events = VfsSearchActionTest._Events()
            self.window = None
            self.logs = []
            self.statuses = []
            self.errors = []
            self.open_requests = []
            self.window_specs = []
            self.project = SimpleNamespace(
                content_revision="overlay-1",
            )

        def project_overlay(self):
            return SimpleNamespace(
                source_files={Path("configs/a.ltx"): "draft"},
                revision_token="overlay-1",
            )

        def log(self, message):
            self.logs.append(str(message))

        def set_status(self, message, timeout=0):
            self.statuses.append(str(message))

        def show_error(self, message):
            self.errors.append(str(message))

        def cancel_operation(self, key):
            return False

        def open_document(
            self,
            path,
            *,
            context,
            line=None,
            search=None,
            raw=False,
            quiet=False,
            request_id=None,
            owner=None,
        ):
            self.open_requests.append(
                (path, search, context, bool(raw))
            )
            return True

        def open_window(self, spec, widget):
            self.window_specs.append((spec, widget))
            return True

    class _Tasks:
        def __init__(self, operations):
            self.operations = operations
            self.runs = []

        def run(self, fn, **kwargs):
            self.runs.append((fn, kwargs))
            return object()

    class _SearchService:
        def __init__(self):
            self.calls = []

        def search_text(self, forest, query, **kwargs):
            self.calls.append((forest, query, kwargs))
            return "result"

    class _Services:
        def __init__(self):
            self.tree_calls = []
            self.tree = SimpleNamespace(
                search_text=self._tree_search_text,
            )

        def _tree_search_text(self, *args, **kwargs):
            self.tree_calls.append((args, kwargs))
            raise AssertionError("UI не должен обходить процессный поиск")

    def test_search_passes_overlay_to_service_and_uses_operation_key(self):
        forest = SimpleNamespace(cache_id="forest-1", scan_dir=Path("configs"))
        api = self._Api(forest)
        tasks = self._Tasks(api.operations)
        services = self._Services()
        search = self._SearchService()
        action = VfsSearchAction(
            api,
            services,
            tasks,
            search_service=search,
        )

        action._search("Needle", False)

        self.assertEqual(len(tasks.runs), 1)
        _fn, kwargs = tasks.runs[0]
        self.assertTrue(kwargs["operation_key"].startswith("vfs.search:0:"))
        self.assertEqual(kwargs["title"], "Поиск по VFS: Needle")
        _fn(lambda _message: None)
        self.assertEqual(len(search.calls), 1)
        self.assertEqual(services.tree_calls, [])
        _forest, query, call_kwargs = search.calls[0]
        self.assertIs(_forest, forest)
        self.assertEqual(query, "Needle")
        self.assertEqual(
            call_kwargs["source_files"],
            {Path("configs/a.ltx"): "draft"},
        )
        self.assertFalse(call_kwargs["case_sensitive"])
        self.assertEqual(call_kwargs["snapshot_id"], "forest-1")
        self.assertEqual(call_kwargs["overlay_revision"], "overlay-1")
        self.assertEqual(kwargs["owner"], "<platform>")
        self.assertTrue(callable(kwargs["depends_on"]))
        self.assertIn("Поиск по VFS: Needle…", api.statuses)

    def test_open_match_uses_search_navigation(self):
        forest = SimpleNamespace(cache_id="forest-1", scan_dir=Path("configs"))
        api = self._Api(forest)
        action = VfsSearchAction(
            api,
            self._Services(),
            self._Tasks(api.operations),
            search_service=self._SearchService(),
        )
        match = SimpleNamespace(
            path=Path("configs/a.ltx"),
            relative_path="a.ltx",
            first_line=4,
        )

        action._open_match(match, "needle")

        self.assertEqual(
            api.open_requests,
            [(Path("configs/a.ltx"), "needle", "edit", True)],
        )
        self.assertIn("Открытие: a.ltx…", api.statuses)

    def test_show_without_tree_reports_error(self):
        api = self._Api(None)
        action = VfsSearchAction(
            api,
            self._Services(),
            self._Tasks(api.operations),
            search_service=self._SearchService(),
        )

        self.assertFalse(action.show())
        self.assertIn(
            "Дерево не построено: дождитесь окончания сборки.",
            api.errors,
        )

    def test_show_opens_managed_window(self):
        forest = SimpleNamespace(cache_id="forest-1", scan_dir=Path("configs"))
        api = self._Api(forest)
        action = VfsSearchAction(
            api,
            self._Services(),
            self._Tasks(api.operations),
            search_service=self._SearchService(),
        )

        self.assertTrue(action.show())

        self.assertEqual(len(api.window_specs), 1)
        spec, widget = api.window_specs[0]
        self.assertEqual(spec.key, action.WINDOW_KEY)
        self.assertEqual(spec.title, "Поиск по VFS")
        self.assertIs(widget, action._dialog)

    def test_task_depends_on_vfs_rebuild(self):
        forest = SimpleNamespace(cache_id="forest-1", scan_dir=Path("configs"))
        api = self._Api(forest)
        api.operations.upsert_external(
            "vfs.rebuild",
            owner="<platform>",
            title="VFS",
            state="running",
        )
        tasks = self._Tasks(api.operations)
        action = VfsSearchAction(
            api,
            self._Services(),
            tasks,
            search_service=self._SearchService(),
        )

        action._search("needle", False)

        _fn, kwargs = tasks.runs[0]
        self.assertEqual(kwargs["owner"], "<platform>")
        self.assertEqual(kwargs["depends_on"](), ("vfs.rebuild",))

    def test_old_snapshot_result_is_discarded(self):
        forest = SimpleNamespace(cache_id="forest-1", scan_dir=Path("configs"))
        api = self._Api(forest)
        tasks = self._Tasks(api.operations)
        action = VfsSearchAction(
            api,
            self._Services(),
            tasks,
            search_service=self._SearchService(),
        )

        action._search("needle", False)
        _fn, kwargs = tasks.runs[0]
        api.workspace.forest = SimpleNamespace(
            cache_id="forest-2",
            scan_dir=Path("configs"),
        )
        result = SimpleNamespace(
            query="needle",
            matches=(),
            files_scanned=1,
            files_matched=0,
            total_matches=0,
            snapshot_id="forest-1",
            overlay_revision="overlay-1",
            truncated=False,
        )

        kwargs["on_done"](result, None)

        self.assertEqual(action._dialog.tree.topLevelItemCount(), 0)
        self.assertIn("устарели", action._dialog.info_label.text())
        self.assertIn("результаты устарели", api.statuses[-1])

    def test_tree_ready_clears_search_results(self):
        forest = SimpleNamespace(cache_id="forest-1", scan_dir=Path("configs"))
        api = self._Api(forest)
        action = VfsSearchAction(
            api,
            self._Services(),
            self._Tasks(api.operations),
            search_service=self._SearchService(),
        )
        action._ensure_dialog()
        self.addCleanup(action._dialog.close)
        match = SimpleNamespace(
            path=Path("configs/a.ltx"),
            relative_path="a.ltx",
            matches=1,
            first_line=1,
            snippet="needle",
        )
        action._dialog.show_results(
            SimpleNamespace(
                query="needle",
                matches=(match,),
                files_scanned=1,
                files_matched=1,
                total_matches=1,
                truncated=False,
            )
        )
        self.assertEqual(action._dialog.tree.topLevelItemCount(), 1)

        handler = dict(api.events.subscriptions)["ui.tree_ready"]
        handler(None)

        self.assertEqual(action._dialog.tree.topLevelItemCount(), 0)
        self.assertFalse(action._dialog.open_button.isEnabled())
        self.assertIn("сброшены", action._dialog.info_label.text())


if __name__ == "__main__":
    unittest.main()
