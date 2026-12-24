# -*- coding: utf-8 -*-
"""Атомарная пакетная правка полей resolved-документа (ADR-66)."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.support import SRC  # noqa: F401

from tests.qt_support import qapp
from app.documents import (
    BatchFieldEditIntent,
    RedoIntent,
    ResolvedDocumentSession,
    UndoIntent,
    prepare_impact_batch_target,
    prepare_impact_batch_target_job,
    prepared_field_batch_from_target,
    sections_from_sdk,
)
from core.api.documents import edit_ltx_field
from core.patching.ltx.document import (
    LtxBatchCancelled,
    apply_line_operations_to_sources,
    plan_ltx_field_batch,
)
from sdk.features.documents import (
    ResolvedFieldEdit,
    ResolvedSection,
    ResolvedSectionValue,
)
from ui.bus import EventBus
from ui.editor import ResolvedView
from ui.editor_tabs import EditorTabs
from ui.platform.sdk_bridge import DocumentApiAdapter
from ui.platform_api import PlatformApi

_app = qapp()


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

    def invalidate_resolver_cache(self):
        return None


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


class _DeferredTasks:
    def __init__(self):
        self.jobs = []

    def run(self, fn, on_done=None, on_log=None, **kwargs):
        self.jobs.append((fn, on_done))
        return None

    def flush(self):
        jobs, self.jobs = self.jobs, []
        for fn, on_done in jobs:
            try:
                result = fn(lambda _message: None)
            except Exception as exc:
                if on_done is not None:
                    on_done(None, exc)
                continue
            if on_done is not None:
                on_done(result, None)


class _RecordingExecutor:
    def __init__(self):
        self.calls = []

    def workers(self):
        return 2

    def map(self, worker, jobs, **_kwargs):
        jobs = list(jobs)
        self.calls.append((worker, jobs))
        return [worker(job) for job in jobs]


TEXT = "[a]\nkind = i_food\ncost = 10\nitems = a, b\n[b]\nkind = i_food\ncost = 20\n"
SOURCES = ("s0", "s1", "s2", "s3", "s4", "s5", "s6", "s7")


def _batch_sections():
    a = ResolvedSection(
        "a",
        (),
        (
            ResolvedSectionValue("kind", "i_food", "a", "", ("a",)),
            ResolvedSectionValue("cost", "10", "a", "", ("a",)),
            ResolvedSectionValue("items", "a, b", "a", "", ("a",)),
        ),
    )
    b = ResolvedSection(
        "b",
        (),
        (
            ResolvedSectionValue("kind", "i_food", "b", "", ("b",)),
            ResolvedSectionValue("cost", "20", "b", "", ("b",)),
        ),
    )
    return (a, b)


def _large_sections():
    return (
        ResolvedSection(
            "a",
            (),
            (
                ResolvedSectionValue(
                    "cost", "10", "a", "", ("a",)
                ),
            ),
        ),
    )


def _prepared_batch(text, sources, edits, sections=None):
    target = prepare_impact_batch_target(
        text,
        sections_from_sdk(sections or _batch_sections()),
        edits,
    )
    return prepared_field_batch_from_target(target, text, sources)


class BatchEngineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "system.ltx"

    def test_plan_matches_sequential_canonical_field_edits(self):
        edits = (
            ("a", "cost", "set", "99"),
            ("a", "weight", "set", "5"),
            ("a", "items", "delete", ""),
            ("b", "new_key", "set", "x"),
        )
        plan = plan_ltx_field_batch(TEXT, edits)
        expected = TEXT
        for section, key, action, value in edits:
            expected = edit_ltx_field(
                expected,
                (),
                section,
                key,
                value,
                action=action,
            ).new_text
        self.assertEqual(plan.new_text, expected)
        self.assertEqual(plan.sections, ("a", "b"))
        sources = apply_line_operations_to_sources(
            SOURCES,
            plan.line_ops,
            TEXT.count("\n") + 1,
        )
        self.assertEqual(len(sources), plan.new_text.count("\n") + 1)

    def test_plan_rejects_duplicate_and_missing_delete(self):
        with self.assertRaises(ValueError):
            plan_ltx_field_batch(
                TEXT,
                (
                    ("a", "cost", "set", "1"),
                    ("a", "COST", "set", "2"),
                ),
            )
        with self.assertRaises(ValueError):
            plan_ltx_field_batch(
                TEXT,
                (("a", "missing", "delete", ""),),
            )

    def test_plan_is_cancellable_and_atomic(self):
        def should_stop():
            return True

        with self.assertRaises(LtxBatchCancelled):
            plan_ltx_field_batch(
                TEXT,
                (
                    ("a", "cost", "set", "1"),
                    ("b", "cost", "set", "2"),
                ),
                should_stop=should_stop,
            )

    def test_session_batch_apply_undo_redo_one_step(self):
        prepared = _prepared_batch(
            TEXT,
            SOURCES,
            (
                ("a", "cost", "set", "50"),
                ("a", "extra", "set", "1"),
                ("b", "kind", "delete", ""),
            ),
        )
        document = ResolvedDocumentSession(
            "tab",
            self.root,
            "[Res]system.ltx",
            TEXT,
            line_sources=SOURCES,
        )
        self.assertTrue(document.apply(BatchFieldEditIntent(prepared)))
        self.assertEqual(document.current_text, prepared.new_text)
        self.assertEqual(document.line_sources, prepared.new_sources)
        self.assertEqual(document.revision, 1)

        self.assertTrue(document.apply(UndoIntent()))
        self.assertEqual(document.current_text, TEXT)
        self.assertEqual(document.line_sources, SOURCES)
        self.assertTrue(document.apply(RedoIntent()))
        self.assertEqual(document.current_text, prepared.new_text)

    def test_session_batch_failure_keeps_document_unchanged(self):
        document = ResolvedDocumentSession(
            "tab",
            self.root,
            "[Res]system.ltx",
            TEXT,
            line_sources=SOURCES,
            persist=lambda _document: False,
        )
        prepared = _prepared_batch(
            TEXT,
            SOURCES,
            (("a", "cost", "set", "50"),),
        )
        self.assertFalse(document.apply(BatchFieldEditIntent(prepared)))
        self.assertEqual(document.current_text, TEXT)
        self.assertEqual(document.line_sources, SOURCES)

    def test_process_target_has_no_source_map(self):
        target = prepare_impact_batch_target_job(
            (
                TEXT,
                sections_from_sdk(_batch_sections()),
                (("a", "cost", "set", "50"),),
                "preserve_children",
                None,
            )
        )
        self.assertIn("cost = 50", target.new_text)
        self.assertTrue(target.line_ops)

    def test_replace_only_batch_preserves_line_sources_identity(self):
        prepared = _prepared_batch(
            TEXT,
            SOURCES,
            (
                ("a", "cost", "set", "50"),
                ("b", "kind", "set", "i_med"),
            ),
        )
        self.assertIs(prepared.new_sources, SOURCES)
        document = ResolvedDocumentSession(
            "tab",
            self.root,
            "[Res]system.ltx",
            TEXT,
            line_sources=SOURCES,
        )
        self.assertTrue(document.apply(BatchFieldEditIntent(prepared)))
        self.assertIs(document.line_sources, SOURCES)

    def test_view_batch_is_one_undo_step(self):
        document = ResolvedDocumentSession(
            "tab",
            self.root,
            "[Res]system.ltx",
            TEXT,
            line_sources=SOURCES,
        )
        view = ResolvedView()
        view.set_content(
            document.current_text,
            document.line_sources,
            document.root_path,
        )
        view.set_editable(True)
        view.bind_document(document)
        prepared = _prepared_batch(
            TEXT,
            SOURCES,
            (
                ("a", "cost", "set", "50"),
                ("b", "cost", "set", "60"),
                ("a", "extra", "set", "1"),
            ),
        )
        self.assertTrue(document.apply(BatchFieldEditIntent(prepared)))
        self.assertEqual(view.text(), prepared.new_text)
        self.assertEqual(
            view.source_list._model.rowCount(),
            view.editor.lines(),
        )
        self.assertTrue(document.undo())
        self.assertEqual(view.text(), TEXT)
        self.assertFalse(view.editor.isUndoAvailable())
        view.close()


class BatchPlatformAsyncTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.events = EventBus()
        self.commands = SimpleNamespace(register=lambda *a, **k: None)
        paths = SimpleNamespace(
            projects_dir=root / "projects",
            app_dir=root,
        )
        self.tasks = _InlineTasks()
        self.api = PlatformApi(
            self.events,
            self.commands,
            self.tasks,
            _Services(),
            paths,
        )
        self.window = _Window()
        self.api.window = self.window
        self.api.project.create("batch", save_mode="root")
        self.api.workspace.set_forest(object())
        self.tab_id = "base.resolved:system.ltx"
        self.root = root / "system.ltx"
        self.owner_a = root / "a.ltx"
        self.owner_b = root / "b.ltx"
        self.owner_a.write_bytes(
            "[a]\nkind = i_food\ncost = 10\nitems = a, b\n"
            .replace("\n", "\r\n")
            .encode("cp1251")
        )
        self.owner_b.write_bytes(
            "[b]\nkind = i_food\ncost = 20\n"
            .replace("\n", "\r\n")
            .encode("cp1251")
        )
        source_a = SimpleNamespace(path=self.owner_a)
        source_b = SimpleNamespace(path=self.owner_b)
        sources = (
            source_a,
            source_a,
            source_a,
            source_a,
            source_b,
            source_b,
            source_b,
            source_b,
        )
        self.api.open_resolved_tab(
            self.tab_id,
            "[Res]system.ltx",
            TEXT,
            sources,
            self.root,
            sections=_batch_sections(),
        )
        self.document = self.api.resolved_document(self.tab_id)

    def tearDown(self):
        self.window.editor.close()

    def test_batch_applies_atomically_with_progress_and_undo(self):
        done = []
        progress = []
        handle = self.api.apply_resolved_edits_async(
            self.tab_id,
            (
                ResolvedFieldEdit("a", "cost", "set", "50"),
                ResolvedFieldEdit("b", "cost", "set", "60"),
            ),
            on_done=lambda ok, error: done.append((ok, error)),
            on_progress=lambda d, t, m: progress.append((d, t, m)),
        )
        self.assertIsNotNone(handle)
        self.assertEqual(done, [(True, None)])
        self.assertTrue(progress)
        self.assertIn("cost = 50", self.document.current_text)
        self.assertIn("cost = 60", self.document.current_text)
        view = self.window.editor.get_tab(self.tab_id)
        self.assertEqual(view.text(), self.document.current_text)
        self.assertEqual(self.api.project.active.resolved_drafts, {})
        self.assertIn(
            "cost = 50",
            self.api.project.get_draft(self.owner_a).current_text,
        )
        self.assertIn(
            "cost = 60",
            self.api.project.get_draft(self.owner_b).current_text,
        )
        self.assertTrue(self.api.undo_resolved_document(self.tab_id))
        self.assertEqual(view.text(), TEXT)

    def test_batch_error_rolls_back_whole_package(self):
        done = []
        handle = self.api.apply_resolved_edits_async(
            self.tab_id,
            (
                ResolvedFieldEdit("a", "cost", "set", "50"),
                ResolvedFieldEdit("a", "missing", "delete", ""),
            ),
            on_done=lambda ok, error: done.append((ok, error)),
        )
        self.assertIsNotNone(handle)
        self.assertFalse(done[0][0])
        self.assertIn("missing", str(done[0][1]))
        self.assertEqual(self.document.current_text, TEXT)

    def test_batch_cancel_does_not_apply(self):
        tasks = _DeferredTasks()
        self.api.tasks = tasks
        done = []
        handle = self.api.apply_resolved_edits_async(
            self.tab_id,
            (ResolvedFieldEdit("a", "cost", "set", "50"),),
            on_done=lambda ok, error: done.append((ok, error)),
        )
        self.assertIsNotNone(handle)
        handle.cancel()
        tasks.flush()
        self.assertEqual(done, [(False, "Отменено")])
        self.assertEqual(self.document.current_text, TEXT)

    def test_large_batch_uses_process_without_sources_in_payload(self):
        tab_id = "base.resolved:large.ltx"
        large = "[a]\ncost = 10\n" + ("\n" * 400_000)
        owner_path = Path(self._tmp.name) / "large.ltx"
        owner_path.write_bytes(
            "[a]\ncost = 10\n".replace("\n", "\r\n").encode("cp1251")
        )
        owner_source = SimpleNamespace(path=owner_path)
        sources = (owner_source, owner_source) + (None,) * (
            large.count("\n") + 1 - 2
        )
        self.api.open_resolved_tab(
            tab_id,
            "[Res]large.ltx",
            large,
            sources,
            owner_path,
            sections=_large_sections(),
        )
        self.api.process_executor = _RecordingExecutor()
        done = []
        self.assertIsNotNone(
            self.api.apply_resolved_edits_async(
                tab_id,
                (ResolvedFieldEdit("a", "cost", "set", "77"),),
                on_done=lambda ok, error: done.append((ok, error)),
            )
        )
        executor = self.api.process_executor
        self.assertEqual(len(executor.calls), 1)
        worker, jobs = executor.calls[0]
        self.assertIs(worker, prepare_impact_batch_target_job)
        self.assertEqual(len(jobs[0]), 5)
        self.assertNotIn(sources, jobs[0])
        self.assertEqual(done, [(True, None)])
        self.assertIn("cost = 77", self.api.resolved_document(
            tab_id
        ).current_text)
        self.assertIn(
            "cost = 77",
            self.api.project.get_draft(owner_path).current_text,
        )

    def test_adapter_forwards_batch_contract(self):
        calls = []

        class _Platform:
            def apply_resolved_edits_async(
                self,
                tab_id,
                edits,
                *,
                on_done=None,
                on_progress=None,
                owner=None,
            ):
                calls.append((tab_id, tuple(edits), owner))
                return "handle"

        adapter = DocumentApiAdapter(_Platform())
        adapter.bind_owner("item_browser")
        edits = (ResolvedFieldEdit("a", "cost", "set", "1"),)
        result = adapter.apply_resolved_edits_async(
            "tab",
            edits,
            on_done=lambda *_args: None,
            on_progress=lambda *_args: None,
        )
        self.assertEqual(result, "handle")
        self.assertEqual(calls, [("tab", edits, "item_browser")])


if __name__ == "__main__":
    unittest.main()
