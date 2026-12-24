# -*- coding: utf-8 -*-
"""P0-05: корректное сохранение resolved-документов через общую очередь."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.support import SRC  # noqa: F401

from tests.qt_support import qapp
from app.documents import (
    FieldEditIntent,
    LineEditIntent,
    ResolvedDocumentSession,
)
from app.projects import ProjectService
from sdk.features.documents import ResolvedSection, ResolvedSectionValue
from ui.bus import EventBus
from ui.editor import ResolvedView
from ui.editor_tabs import EditorTabs
from ui.platform_api import PlatformApi

_app = qapp()


def _a_sections():
    return (
        ResolvedSection(
            "a",
            (),
            (ResolvedSectionValue("x", "1", "a", "", ("a",)),),
        ),
    )


class _StatusBar:
    def showMessage(self, *_args, **_kwargs):
        pass


class _Window:
    def __init__(self):
        self.editor = EditorTabs(events=EventBus())
        self.logs = []
        self.project_status = ""

    def log(self, message):
        self.logs.append(str(message))

    def log_status(self, *_args, **_kwargs):
        pass

    def statusBar(self):
        return _StatusBar()

    def setWindowTitle(self, *_args):
        pass

    def set_project_status(self, text):
        self.project_status = str(text)

    def _update_project_menu(self):
        pass


class _Services:
    def __init__(self):
        self.cache_control = self
        self.tree = self
        self.resolve = self

    def invalidate_paths(self, _paths):
        return None

    def invalidate_resolver_cache(self):
        return None


class _DeferredTasks:
    def __init__(self):
        self.calls = []

    def run(self, fn, on_done=None, on_log=None, **kwargs):
        self.calls.append((fn, on_done, kwargs))
        return object()

    def complete_next(self):
        fn, on_done, _kwargs = self.calls.pop(0)
        try:
            result = fn(lambda _message: None)
        except Exception as exc:
            if on_done is not None:
                on_done(None, exc)
        else:
            if on_done is not None:
                on_done(result, None)


class _InlineTasks:
    def run(self, fn, on_done=None, on_log=None, **kwargs):
        try:
            result = fn(lambda _message: None)
        except Exception as exc:
            if on_done is not None:
                on_done(None, exc)
            return None
        if on_done is not None:
            on_done(result, None)
        return None


class ResolvedSaveQueueTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.tasks = _DeferredTasks()
        self.api = PlatformApi(
            EventBus(),
            SimpleNamespace(register=lambda *a, **k: None),
            self.tasks,
            _Services(),
            SimpleNamespace(
                projects_dir=root / "projects",
                app_dir=root,
            ),
        )
        self.window = _Window()
        self.api.window = self.window
        self.project = self.api.project.create("save", save_mode="root")
        self.api.workspace.set_forest(object())
        self.tab_id = "base.resolved:system.ltx"
        self.root_path = root / "system.ltx"
        self.assertTrue(
            self.api.open_resolved_tab(
                self.tab_id,
                "[Res]system.ltx",
                "[a]\nx = 1\n",
                (None, None, None),
                self.root_path,
                sections=_a_sections(),
            )
        )
        self.document = self.api.resolved_document(self.tab_id)
        self.edited_text = "[a]\nx = 1\n; note\n"
        # Не-полевая raw-правка законно создаёт ProjectResolvedDraft;
        # семантические правки полей LTX идут только владельцам (ADR-72).
        self.assertTrue(
            self.api.apply_resolved_line_edit(
                self.tab_id,
                "insert",
                2,
                "; note",
            )
        )

    def tearDown(self):
        self.window.editor.close()

    def _resolved_files(self):
        folder = self.project.root_dir / "resolved"
        if not folder.is_dir():
            return []
        return list(folder.glob("*.json"))

    def test_session_save_goes_through_shared_project_queue(self):
        """ResolvedDocumentSession.save не пишет JSON в обход очереди."""
        with patch.object(
            self.api.project,
            "save_resolved_draft",
            side_effect=AssertionError(
                "прямая запись resolved JSON запрещена"
            ),
        ) as direct:
            self.assertTrue(self.document.save())

        direct.assert_not_called()
        self.assertEqual(self._resolved_files(), [])
        self.assertEqual(len(self.tasks.calls), 1)
        _fn, _on_done, kwargs = self.tasks.calls[0]
        self.assertEqual(
            kwargs.get("operation_key"),
            "project.autosave:%s" % self.project.id,
        )
        draft = self.api.project.get_resolved_draft(self.tab_id)
        self.assertEqual(draft.current_text, self.edited_text)
        self.assertTrue(draft.is_dirty)

        self.tasks.complete_next()

        self.assertTrue(self._resolved_files())
        self.assertEqual(draft.saved_text, self.edited_text)
        self.assertFalse(draft.is_dirty)
        self.assertFalse(self.document.is_dirty)

    def test_noop_save_does_not_increase_revision(self):
        self.document.save()
        self.tasks.complete_next()
        draft = self.api.project.get_resolved_draft(self.tab_id)
        revision = int(draft.revision)

        # Повторное сохранение того же текста и ручной вызов сервиса.
        self.document.save()
        self.api.project.save_resolved_draft(
            self.tab_id,
            draft.current_text,
        )
        self.api.project.update_resolved_draft(
            self.tab_id,
            self.root_path,
            draft.title,
            draft.original_text,
            draft.current_text,
            line_sources=draft.line_sources,
        )
        self.assertEqual(int(draft.revision), revision)


class ResolvedSaveServiceTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.service = ProjectService(self.root / "projects")
        self.project = self.service.create("service")

    def test_noop_service_save_does_not_increase_revision(self):
        text = "[a]\nx = 1\n"
        self.service.update_resolved_draft(
            "resolved:tab",
            self.root / "a.ltx",
            "ROOT",
            text,
            text,
        )
        draft = self.service.get_resolved_draft("resolved:tab")
        revision = int(draft.revision)

        self.service.save_resolved_draft("resolved:tab")
        self.service.save_resolved_draft("resolved:tab", text)
        self.assertEqual(int(draft.revision), revision)

    def test_autosave_partial_error_rolls_back_saved_marks(self):
        first = self.root / "configs" / "a.ltx"
        second = self.root / "configs" / "b.ltx"
        first.parent.mkdir(parents=True)
        for path in (first, second):
            path.write_text("[a]\nx = 0\n", encoding="cp1251")
        self.service.update_draft(first, "[a]\nx = 1\n")
        self.service.update_draft(second, "[a]\nx = 2\n")

        original = self.service.draft_store.write_payload
        calls = []

        def fail_second(target, payload):
            calls.append(target)
            if len(calls) == 2:
                raise OSError("диск заполнен")
            return original(target, payload)

        self.service.draft_store.write_payload = fail_second
        self.addCleanup(
            setattr,
            self.service.draft_store,
            "write_payload",
            original,
        )
        with self.assertRaises(OSError):
            self.service.autosave()

        self.assertTrue(self.service.get_draft(first).is_dirty)
        self.assertTrue(self.service.get_draft(second).is_dirty)


class TextSaveErrorTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.api = PlatformApi(
            EventBus(),
            SimpleNamespace(register=lambda *a, **k: None),
            _InlineTasks(),
            _Services(),
            SimpleNamespace(
                projects_dir=root / "projects",
                app_dir=root,
            ),
        )
        self.window = _Window()
        self.api.window = self.window
        self.api.project.create("text", save_mode="root")
        self.first = root / "configs" / "a.ltx"
        self.second = root / "configs" / "b.ltx"
        self.first.parent.mkdir(parents=True)
        self.first.write_text("[a]\nx = 0\n", encoding="cp1251")
        self.second.write_text("[b]\ny = 0\n", encoding="cp1251")

    def tearDown(self):
        self.window.editor.close()

    def test_write_staged_draft_false_is_an_error(self):
        done = []
        with patch.object(
            self.api.project,
            "write_staged_draft",
            return_value=False,
        ):
            self.assertTrue(
                self.api.save_text_draft(
                    self.first,
                    "[a]\nx = 1\n",
                    on_done=lambda ok, error: done.append((ok, error)),
                )
            )

        self.assertEqual(done[0][0], False)
        self.assertIsNotNone(done[0][1])
        draft = self.api.project.get_draft(self.first)
        self.assertTrue(draft.is_dirty)
        self.assertEqual(draft.saved_text, draft.original_text)

    def test_batch_error_does_not_mark_partially_saved_items(self):
        tasks = _DeferredTasks()
        self.api.tasks = tasks
        done = []
        self.assertTrue(
            self.api.save_text_draft(
                (
                    (self.first, "[a]\nx = 1\n"),
                    (self.second, "[b]\ny = 1\n"),
                ),
                on_done=lambda ok, error: done.append((ok, error)),
            )
        )
        fn, on_done, _kwargs = tasks.calls[0]
        fn(lambda _message: None)
        # Второй черновик изменился после записи снимка: общая
        # отметка пачки должна быть отклонена целиком.
        self.api.project.update_draft(
            self.second,
            "[b]\ny = 2\n",
        )
        on_done(True, None)

        self.assertEqual(done[0][0], False)
        self.assertIsNotNone(done[0][1])
        self.assertTrue(self.api.project.get_draft(self.first).is_dirty)
        self.assertTrue(self.api.project.get_draft(self.second).is_dirty)


class MarkCleanStaleTextTest(unittest.TestCase):
    def test_document_mark_saved_rejects_stale_text(self):
        document = ResolvedDocumentSession(
            "tab",
            "a.ltx",
            "ROOT",
            "[a]\nx = 1\n",
            document_format="xml",
        )
        self.assertTrue(document.apply(FieldEditIntent("a", "x", "2")))
        self.assertFalse(document.mark_saved("[a]\nx = 1\n"))
        self.assertEqual(document.saved_text, "[a]\nx = 1\n")
        self.assertTrue(document.is_dirty)
        self.assertTrue(document.mark_saved("[a]\nx = 2\n"))
        self.assertFalse(document.is_dirty)

    def test_resolved_view_mark_clean_rejects_stale_text(self):
        document = ResolvedDocumentSession(
            "tab",
            "a.ltx",
            "ROOT",
            "[a]\nx = 1\n",
            line_sources=(None, None, None),
        )
        view = ResolvedView()
        self.addCleanup(view.deleteLater)
        view.set_content(
            document.current_text,
            document.line_sources,
            document.root_path,
        )
        view.set_editable(True)
        view.bind_document(document)
        self.assertTrue(
            document.apply(LineEditIntent("replace", 2, "x = 2"))
        )

        self.assertFalse(view.mark_clean("[a]\nx = 1\n"))
        self.assertTrue(view.is_dirty)
        self.assertTrue(document.is_dirty)
        self.assertEqual(document.saved_text, "[a]\nx = 1\n")

        self.assertTrue(view.mark_clean())
        self.assertFalse(view.is_dirty)
        self.assertFalse(document.is_dirty)

    def test_editor_tabs_mark_tab_clean_rejects_stale_text(self):
        tabs = EditorTabs()
        self.addCleanup(tabs.deleteLater)
        document = ResolvedDocumentSession(
            "tab",
            "a.ltx",
            "ROOT",
            "[a]\nx = 1\n",
            line_sources=(None, None, None),
        )
        view = ResolvedView()
        self.addCleanup(view.deleteLater)
        view.set_content(
            document.current_text,
            document.line_sources,
            document.root_path,
        )
        view.set_editable(True)
        view.bind_document(document)
        tabs.open_tab("tab", "ROOT", view, source_path=Path("a.ltx"))
        self.assertTrue(
            document.apply(LineEditIntent("replace", 2, "x = 2"))
        )
        tabs.set_tab_dirty("tab", True)

        self.assertFalse(tabs.mark_tab_clean("tab", "[a]\nx = 1\n"))
        self.assertIn("tab", tabs._tab_dirty)
        self.assertTrue(view.is_dirty)

        self.assertTrue(tabs.mark_tab_clean("tab", "[a]\nx = 2\n"))
        self.assertNotIn("tab", tabs._tab_dirty)
        self.assertFalse(view.is_dirty)


if __name__ == "__main__":
    unittest.main()
