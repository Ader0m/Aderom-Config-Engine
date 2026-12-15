# -*- coding: utf-8 -*-
"""P2-05: единый движок поиска и единый find-bar редактора."""

from __future__ import annotations

import ast
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests.support import ROOT, SRC  # noqa: F401
from tests.qt_support import qapp

from app.search import VfsSearchService
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QKeyEvent

from core.tools.text_search import (
    TextSearchCancelled,
    TextSearchResult,
    search_text_file_job,
    search_text_files,
)
from ui import editor as editor_module
from ui.editor import CodeEditor, EditorFindBar, ResolvedView
from ui.controllers.vfs_search_actions import VfsSearchAction

_app = qapp()


class CanonicalSearchEngineTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name) / "configs"
        self.root.mkdir()

    def _write(self, relative, text):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_empty_query_keeps_snapshot_and_overlay_tokens(self):
        result = search_text_files(
            self.root,
            "   ",
            snapshot_id="snap",
            overlay_revision="overlay",
        )

        self.assertEqual(result.matches, ())
        self.assertEqual(result.query, "   ")
        self.assertEqual(result.snapshot_id, "snap")
        self.assertEqual(result.overlay_revision, "overlay")

    def test_empty_string_query_returns_empty_result(self):
        self._write("a.ltx", "needle\n")

        result = search_text_files(self.root, "")

        self.assertEqual(result.query, "")
        self.assertEqual(result.files_scanned, 0)
        self.assertEqual(result.matches, ())

    def test_missing_root_returns_empty_result_with_metadata(self):
        result = search_text_files(
            None,
            "needle",
            snapshot_id="snap",
            overlay_revision="rev",
        )

        self.assertEqual(result.files_scanned, 0)
        self.assertEqual(result.matches, ())
        self.assertEqual(result.snapshot_id, "snap")
        self.assertEqual(result.overlay_revision, "rev")

    def test_case_and_overlay_characterization(self):
        path = self._write("a.ltx", "Needle\nneedle\n")
        self._write("b.ltx", "needle\n")

        insensitive = search_text_files(self.root, "needle")
        sensitive = search_text_files(
            self.root,
            "Needle",
            case_sensitive=True,
            source_files={path: "Needle draft\n"},
            snapshot_id="s1",
            overlay_revision="o1",
        )

        self.assertEqual(insensitive.total_matches, 3)
        self.assertEqual(sensitive.total_matches, 1)
        self.assertEqual(sensitive.matches[0].path, path)
        self.assertEqual(sensitive.matches[0].snippet, "Needle draft")
        self.assertEqual(sensitive.snapshot_id, "s1")
        self.assertEqual(sensitive.overlay_revision, "o1")

    def test_max_files_limits_only_shown_matches(self):
        for index in range(4):
            self._write("f%d.ltx" % index, "needle needle\n")

        result = search_text_files(self.root, "needle", max_files=2)

        self.assertEqual(len(result.matches), 2)
        self.assertEqual(result.files_matched, 4)
        self.assertEqual(result.total_matches, 8)
        self.assertTrue(result.truncated)

    def test_read_error_is_logged_by_shared_aggregation(self):
        self._write("a.ltx", "needle\n")
        logs = []

        with mock.patch(
            "core.tools.text_search.read_text_safe",
            side_effect=OSError("boom"),
        ):
            result = search_text_files(self.root, "needle", log=logs.append)

        self.assertEqual(result.files_scanned, 0)
        self.assertEqual(result.matches, ())
        self.assertTrue(
            any("не удалось прочитать" in message for message in logs)
        )

    def test_cancellation_stops_canonical_engine(self):
        self._write("a.ltx", "needle\n")
        calls = {"value": 0}

        def cancelled():
            calls["value"] += 1
            return calls["value"] > 1

        with self.assertRaises(TextSearchCancelled):
            search_text_files(
                self.root,
                "needle",
                cancel_check=cancelled,
            )

    def test_injected_executor_uses_shared_aggregation(self):
        path = self._write("a.ltx", "needle\n")
        jobs_seen = []

        def executor(jobs, *, progress=None, should_stop=None, label=""):
            jobs_seen.extend(jobs)
            return [search_text_file_job(job) for job in jobs]

        result = search_text_files(
            self.root,
            "needle",
            executor=executor,
            snapshot_id="snap",
            overlay_revision="rev",
        )

        self.assertEqual(len(jobs_seen), 1)
        self.assertEqual(jobs_seen[0][0], str(path))
        self.assertEqual(result.files_matched, 1)
        self.assertEqual(result.snapshot_id, "snap")
        self.assertEqual(result.overlay_revision, "rev")


class VfsSearchAdapterTest(unittest.TestCase):
    def test_service_delegates_to_canonical_engine(self):
        service = VfsSearchService(SimpleNamespace())
        forest = SimpleNamespace(scan_dir=Path("configs"))
        sentinel = TextSearchResult(
            query="needle",
            files_scanned=0,
            matches=(),
            snapshot_id="s",
            overlay_revision="o",
        )

        with mock.patch(
            "app.search.search_text_files",
            return_value=sentinel,
        ) as canonical:
            result = service.search_text(
                forest,
                "needle",
                snapshot_id="s",
                overlay_revision="o",
                max_files=3,
            )

        self.assertIs(result, sentinel)
        args, kwargs = canonical.call_args
        self.assertEqual(args, (forest.scan_dir, "needle"))
        self.assertEqual(kwargs["snapshot_id"], "s")
        self.assertEqual(kwargs["overlay_revision"], "o")
        self.assertEqual(kwargs["max_files"], 3)
        self.assertTrue(callable(kwargs["executor"]))

    def test_service_has_no_second_search_entry(self):
        service = VfsSearchService(SimpleNamespace())
        self.assertTrue(callable(service.search_text))
        self.assertFalse(hasattr(service, "search"))

    def test_missing_process_executor_is_an_error(self):
        service = VfsSearchService(None)
        with self.assertRaises(RuntimeError):
            service.search_text(
                SimpleNamespace(scan_dir=Path("configs")),
                "needle",
            )


class VfsSearchActionUnifyTest(unittest.TestCase):
    class _Events:
        def subscribe(self, *_args, **_kwargs):
            return SimpleNamespace(unsubscribe=lambda: None)

    def _api(self, forest):
        class _Api:
            def __init__(self_):
                self_.workspace = SimpleNamespace(forest=forest)
                self_.project = SimpleNamespace(
                    content_revision="overlay-1",
                )
                self_.operations = SimpleNamespace(
                    active=lambda: (),
                    is_active=lambda _key: False,
                )
                self_.events = VfsSearchActionUnifyTest._Events()
                self_.logs = []
                self_.statuses = []
                self_.errors = []

            def project_overlay(self_):
                return SimpleNamespace(
                    source_files={},
                    revision_token="overlay-1",
                )

            def log(self_, message):
                self_.logs.append(str(message))

            def set_status(self_, message, *_args):
                self_.statuses.append(str(message))

            def show_error(self_, message):
                self_.errors.append(str(message))

            def cancel_operation(self_, _key):
                return False

            def open_window(self_, *_args):
                return True

        return _Api()

    def _tasks(self):
        class _Tasks:
            def __init__(self):
                self.runs = []

            def run(self, fn, **kwargs):
                self.runs.append((fn, kwargs))
                return object()

        return _Tasks()

    class _Services:
        def __init__(self):
            self.tree = SimpleNamespace(
                search_text=self._forbidden,
            )
            self.calls = []

        def _forbidden(self, *args, **kwargs):
            self.calls.append((args, kwargs))
            raise AssertionError("старый путь поиска запрещён")

    def test_ui_has_no_tree_search_fallback(self):
        forest = SimpleNamespace(cache_id="forest-1", scan_dir=Path("configs"))
        api = self._api(forest)
        tasks = self._tasks()
        services = self._Services()
        action = VfsSearchAction(api, services, tasks, search_service=None)
        action._search("needle", False)
        _fn, _kwargs = tasks.runs[0]

        with self.assertRaises(RuntimeError):
            _fn(lambda _message: None)
        self.assertEqual(services.calls, [])

    def test_ui_uses_single_search_service_with_snapshot(self):
        forest = SimpleNamespace(cache_id="forest-1", scan_dir=Path("configs"))
        api = self._api(forest)
        tasks = self._tasks()
        search = SimpleNamespace(search_text=mock.Mock(return_value="ok"))
        action = VfsSearchAction(
            api,
            self._Services(),
            tasks,
            search_service=search,
        )

        action._search("needle", True)
        _fn, kwargs = tasks.runs[0]
        result = _fn(lambda _message: None)

        self.assertEqual(result, "ok")
        search.search_text.assert_called_once()
        _args, call_kwargs = search.search_text.call_args
        self.assertEqual(call_kwargs["snapshot_id"], "forest-1")
        self.assertEqual(call_kwargs["overlay_revision"], "overlay-1")
        self.assertTrue(kwargs["operation_key"].startswith("vfs.search:1:"))


class SingleFindBarTest(unittest.TestCase):
    class _Scintilla:
        def __init__(self, text="abc ABC"):
            self._text = text
            self.calls = []
            self.focus_calls = []
            self.cursor = None

        def text(self):
            return self._text

        def findFirst(self, *args):
            self.calls.append(args)
            return True

        def setFocus(self, *args):
            self.focus_calls.append(args)

        def setCursorPosition(self, line, index):
            self.cursor = (line, index)

    def test_one_find_bar_class_in_editor_module(self):
        source = (ROOT / "src" / "ui" / "editor.py").read_text(
            encoding="utf-8"
        )
        tree = ast.parse(source)
        find_bars = [
            node.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ClassDef)
            and node.name.endswith("FindBar")
        ]
        self.assertEqual(find_bars, ["EditorFindBar"])
        self.assertFalse(hasattr(editor_module, "ResolvedFindBar"))

    def test_both_editors_share_same_find_bar_and_entry_methods(self):
        editor = CodeEditor()
        view = ResolvedView()
        self.addCleanup(editor.deleteLater)
        self.addCleanup(view.deleteLater)

        self.assertIs(type(editor.find_bar), EditorFindBar)
        self.assertIs(type(view.find_bar), EditorFindBar)
        self.assertIs(type(editor.find_bar), type(view.find_bar))

        with mock.patch.object(
            editor.find_bar, "show_and_focus"
        ) as focus_editor:
            editor.show_find()
        focus_editor.assert_called_once()

        with mock.patch.object(
            view.find_bar, "show_and_focus"
        ) as focus_view:
            view.show_find()
        focus_view.assert_called_once()

        with mock.patch.object(
            editor.find_bar, "find_first", return_value=True
        ) as find_editor:
            self.assertTrue(editor.find_first("needle"))
        find_editor.assert_called_once_with("needle")

        with mock.patch.object(
            view.find_bar, "find_first", return_value=False
        ) as find_view:
            self.assertFalse(view.find_first("needle"))
        find_view.assert_called_once_with("needle")

    def test_find_bar_debounce_enter_escape_and_status(self):
        scintilla = self._Scintilla("abc abc")
        bar = EditorFindBar(scintilla)

        bar.entry.setText("abc")
        self.assertEqual(scintilla.calls, [])
        self.assertTrue(bar._debounce.is_active())

        bar.find_next()
        self.assertEqual(len(scintilla.calls), 1)
        self.assertTrue(scintilla.calls[0][-1])
        self.assertEqual(bar.status.text(), "совпадений: 2")

        bar.find_prev()
        self.assertEqual(len(scintilla.calls), 2)
        self.assertFalse(scintilla.calls[1][-1])

        bar.entry.clear()
        self.assertEqual(bar.status.text(), "")
        self.assertFalse(bar._debounce.is_active())

        bar.entry.setText("absent")
        bar.find_next()
        self.assertEqual(bar.status.text(), "не найдено")

        bar.entry.setText("abc")
        bar.show()
        before = len(scintilla.calls)
        _app.sendEvent(
            bar.entry,
            QKeyEvent(
                QEvent.KeyPress,
                Qt.Key_Return,
                Qt.ShiftModifier,
            ),
        )
        self.assertEqual(len(scintilla.calls), before + 1)
        self.assertFalse(scintilla.calls[-1][-1])
        _app.sendEvent(
            bar.entry,
            QKeyEvent(
                QEvent.KeyPress,
                Qt.Key_Escape,
                Qt.NoModifier,
            ),
        )
        self.assertFalse(bar._debounce.is_active())
        self.assertTrue(scintilla.focus_calls)
        bar.deleteLater()

    def test_find_first_navigation_uses_shared_scintilla_contract(self):
        scintilla = self._Scintilla("abc abc")
        bar = EditorFindBar(scintilla)

        self.assertTrue(bar.find_first("abc"))
        self.assertEqual(scintilla.cursor, (0, 0))
        self.assertTrue(scintilla.calls)
        self.assertTrue(scintilla.focus_calls)

        self.assertFalse(bar.find_first(""))
        bar.deleteLater()

    def test_editor_module_has_no_duplicate_find_algorithms(self):
        source = (
            ROOT
            / "src"
            / "ui"
            / "controllers"
            / "vfs_search_actions.py"
        ).read_text(encoding="utf-8")
        self.assertNotIn("services.tree.search_text", source)
        self.assertIn("search_service.search_text", source)


if __name__ == "__main__":
    unittest.main()
