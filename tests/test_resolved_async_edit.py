# -*- coding: utf-8 -*-
"""Фоновая фиксация правок resolved-документа."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.support import SRC  # noqa: F401

from tests.qt_support import qapp
from app.documents import (
    prepare_impact_batch_target_job,
    prepare_line_edit_target_job,
)
from core.patching.ltx.document import parse_ltx_document as real_parse
from sdk.features.documents import ResolvedSection, ResolvedSectionValue
from ui.bus import EventBus
from ui.editor_tabs import EditorTabs
from ui.platform_api import PlatformApi

_app = qapp()


def _item_sections(kind="i_food", cost="10"):
    return (
        ResolvedSection(
            "item",
            (),
            (
                ResolvedSectionValue(
                    "kind", kind, "item", "", ("item",)
                ),
                ResolvedSectionValue(
                    "cost", cost, "item", "", ("item",)
                ),
            ),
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
    """Процессный исполнитель без реального spawn: пишет payload'ы."""

    def __init__(self):
        self.calls = []

    def workers(self):
        return 2

    def map(self, worker, jobs, **_kwargs):
        jobs = list(jobs)
        self.calls.append((worker, jobs))
        return [worker(job) for job in jobs]


class ResolvedAsyncEditTest(unittest.TestCase):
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
        self.api.project.create("async", save_mode="root")
        self.api.workspace.set_forest(object())

        self.tab_id = "base.resolved:system.ltx"
        self.root = root / "system.ltx"
        self.root.write_bytes(
            "[item]\nkind = i_food\ncost = 10\n"
            .replace("\n", "\r\n")
            .encode("cp1251")
        )
        self.owner_source = SimpleNamespace(path=self.root)
        self.api.open_resolved_tab(
            self.tab_id,
            "[Res]system.ltx",
            "[item]\nkind = i_food\ncost = 10\n",
            (self.owner_source, self.owner_source, self.owner_source),
            self.root,
            sections=_item_sections(),
        )
        self.document = self.api.resolved_document(self.tab_id)

    def tearDown(self):
        self.window.editor.close()

    def test_async_edit_updates_document_and_callback(self):
        result = []
        self.assertTrue(
            self.api.apply_resolved_field_edit_async(
                self.tab_id,
                "item",
                "kind",
                "i_med",
                on_done=lambda ok, error: result.append((ok, error)),
            )
        )

        self.assertIn("kind = i_med", self.document.current_text)
        self.assertIn("kind = i_med", self.window.editor.get_tab(
            self.tab_id
        ).text())
        self.assertEqual(result, [(True, None)])
        self.assertIsNone(self.document.parsed_document())

    def test_async_line_edit_updates_document_and_callback(self):
        result = []
        self.assertTrue(
            self.api.apply_resolved_line_edit_async(
                self.tab_id,
                "replace",
                2,
                "kind = i_med",
                on_done=lambda ok, error: result.append((ok, error)),
            )
        )

        self.assertIn("kind = i_med", self.document.current_text)
        self.assertEqual(result, [(True, None)])
        # Индекс не строится только ради правки: он будет собран
        # следующей операцией, которой действительно нужен разбор.
        self.assertIsNone(self.document.parsed_document())

    def _open_large_document(self):
        tab_id = "base.resolved:large.ltx"
        text = "[item]\nkind = i_food\ncost = 10\n" + ("\n" * 400_000)
        root = Path(self._tmp.name) / "large.ltx"
        root.write_bytes(
            "[item]\nkind = i_food\ncost = 10\n"
            .replace("\n", "\r\n")
            .encode("cp1251")
        )
        owner_source = SimpleNamespace(path=root)
        sources = tuple([owner_source] * (text.count("\n") + 1))
        self.api.open_resolved_tab(
            tab_id,
            "[Res]large.ltx",
            text,
            sources,
            root,
            sections=_item_sections(),
        )
        self.api.process_executor = _RecordingExecutor()
        return tab_id, self.api.resolved_document(tab_id)

    def test_large_field_edit_process_payload_has_no_source_map(self):
        tab_id, document = self._open_large_document()
        sources = document.line_sources
        result = []

        self.assertTrue(
            self.api.apply_resolved_field_edit_async(
                tab_id,
                "item",
                "cost",
                "20",
                on_done=lambda ok, error: result.append((ok, error)),
            )
        )

        executor = self.api.process_executor
        self.assertEqual(len(executor.calls), 1)
        worker, jobs = executor.calls[0]
        self.assertIs(worker, prepare_impact_batch_target_job)
        self.assertEqual(len(jobs[0]), 5)
        self.assertNotIn(sources, jobs[0])
        self.assertIn("cost = 20", document.current_text)
        self.assertIs(document.line_sources, sources)
        self.assertIsNone(document.parsed_document())
        self.assertEqual(result, [(True, None)])

    def test_large_line_edit_process_payload_has_no_source_map(self):
        tab_id, document = self._open_large_document()
        sources = document.line_sources
        result = []

        self.assertTrue(
            self.api.apply_resolved_line_edit_async(
                tab_id,
                "replace",
                3,
                "cost = 30",
                section="item",
                on_done=lambda ok, error: result.append((ok, error)),
            )
        )

        executor = self.api.process_executor
        self.assertEqual(len(executor.calls), 1)
        worker, jobs = executor.calls[0]
        self.assertIs(worker, prepare_impact_batch_target_job)
        self.assertEqual(len(jobs[0]), 5)
        self.assertNotIn(sources, jobs[0])
        self.assertIn("cost = 30", document.current_text)
        self.assertIs(document.line_sources, sources)
        self.assertIsNone(document.parsed_document())
        self.assertEqual(result, [(True, None)])

    def test_large_non_field_line_edit_uses_line_process_worker(self):
        tab_id, document = self._open_large_document()
        sources = document.line_sources
        result = []

        self.assertTrue(
            self.api.apply_resolved_line_edit_async(
                tab_id,
                "insert",
                2,
                "; note",
                section="item",
                on_done=lambda ok, error: result.append((ok, error)),
            )
        )

        executor = self.api.process_executor
        self.assertEqual(len(executor.calls), 1)
        worker, jobs = executor.calls[0]
        self.assertIs(worker, prepare_line_edit_target_job)
        self.assertEqual(len(jobs[0]), 5)
        self.assertNotIn(sources, jobs[0])
        self.assertIn("; note", document.current_text)
        self.assertEqual(
            len(document.line_sources),
            document.current_text.count("\n") + 1,
        )
        self.assertEqual(result, [(True, None)])

    def test_line_edit_with_known_section_does_not_parse_ltx(self):
        with patch(
            "core.patching.ltx.document.parse_ltx_document",
            side_effect=AssertionError("полный разбор не нужен"),
        ):
            self.assertTrue(
                self.api.apply_resolved_line_edit_async(
                    self.tab_id,
                    "insert",
                    2,
                    "; note",
                    section="item",
                )
            )

        self.assertIn("; note", self.document.current_text)

    def test_second_edit_reuses_parsed_document(self):
        with patch(
            "core.semantic.impact.parse_ltx_document",
            side_effect=real_parse,
        ) as parser:
            self.api.apply_resolved_field_edit_async(
                self.tab_id,
                "item",
                "kind",
                "i_med",
            )
            first = parser.call_count
            self.assertGreaterEqual(first, 1)

            self.api.apply_resolved_field_edit_async(
                self.tab_id,
                "item",
                "kind",
                "i_heavy",
            )

            self.assertGreaterEqual(parser.call_count, first + 1)

        self.assertIn("kind = i_heavy", self.document.current_text)

    def test_async_rename_updates_field_index(self):
        result = []
        self.assertTrue(
            self.api.rename_resolved_field_async(
                self.tab_id,
                "item",
                "kind",
                "item_kind",
                "i_med",
                on_done=lambda ok, error: result.append((ok, error)),
            )
        )

        self.assertIn("item_kind = i_med", self.document.current_text)
        self.assertEqual(self.document.field_line("item", "item_kind"), 3)
        self.assertEqual(self.document.field_line("item", "kind"), 0)
        self.assertEqual(result, [(True, None)])

    def test_platform_queue_serializes_edits(self):
        tasks = _DeferredTasks()
        self.api.tasks = tasks
        done = []

        self.api.apply_resolved_field_edit_async(
            self.tab_id,
            "item",
            "kind",
            "i_med",
            on_done=lambda ok, error: done.append(("kind", ok)),
        )
        self.api.apply_resolved_field_edit_async(
            self.tab_id,
            "item",
            "cost",
            "20",
            on_done=lambda ok, error: done.append(("cost", ok)),
        )

        self.assertEqual(len(tasks.jobs), 1)
        tasks.flush()
        self.api._pump_resolved_edit_queue(self.tab_id)

        self.assertEqual(len(tasks.jobs), 1)
        tasks.flush()

        self.assertIn("kind = i_med", self.document.current_text)
        self.assertIn("cost = 20", self.document.current_text)
        self.assertEqual(done, [("kind", True), ("cost", True)])

    def test_pending_resolved_edit_counts_as_unsaved(self):
        tasks = _DeferredTasks()
        self.api.tasks = tasks
        self.api._update_project_status()
        self.assertIn("несохранённых: 0", self.window.project_status)

        self.api.apply_resolved_field_edit_async(
            self.tab_id,
            "item",
            "kind",
            "i_med",
        )
        self.assertIn("несохранённых: 1", self.window.project_status)

        tasks.flush()
        self.assertIn("несохранённых: 1", self.window.project_status)

        # Вторая правка в очереди — отдельная несохранённая операция;
        # после её фиксации в том же черновике-владельце счётчик не растёт.
        self.api.apply_resolved_field_edit_async(
            self.tab_id,
            "item",
            "kind",
            "i_heavy",
        )
        self.assertIn("несохранённых: 2", self.window.project_status)
        tasks.flush()
        self.assertIn("несохранённых: 1", self.window.project_status)
        # Синхронная повторная правка того же dirty-владельца не удваивает
        # счётчик несохранённых черновиков.
        self.assertTrue(
            self.api.apply_resolved_field_edit(
                self.tab_id,
                "item",
                "kind",
                "i_med",
            )
        )
        self.assertIn("несохранённых: 1", self.window.project_status)

    def _open_owned_document(self):
        tab_id = "base.resolved:owned.ltx"
        root = Path(self._tmp.name) / "owned.ltx"
        text = "[item]\nkind = i_food\ncost = 10\n"
        root.write_bytes(text.replace("\n", "\r\n").encode("cp1251"))
        owner_source = SimpleNamespace(path=root)
        self.api.open_resolved_tab(
            tab_id,
            "[Res]owned.ltx",
            text,
            (owner_source, owner_source, owner_source),
            root,
            owner="mod_a",
            sections=_item_sections(),
        )
        return tab_id, self.api.resolved_document(tab_id)

    def test_foreign_owner_can_edit_targeted_intents(self):
        tab_id, document = self._open_owned_document()

        self.assertTrue(
            self.api.apply_resolved_line_edit(
                tab_id,
                "replace",
                2,
                "kind = i_med",
                owner="mod_b",
            )
        )
        self.assertIn("kind = i_med", document.current_text)

        self.assertTrue(
            self.api.apply_resolved_field_edit(
                tab_id,
                "item",
                "kind",
                "i_heavy",
                owner="mod_b",
            )
        )
        self.assertIn("kind = i_heavy", document.current_text)

        self.assertTrue(
            self.api.rename_resolved_field(
                tab_id,
                "item",
                "kind",
                "item_kind",
                "i_heavy",
                owner="mod_b",
            )
        )
        self.assertIn("item_kind = i_heavy", document.current_text)

        result = []
        self.assertTrue(
            self.api.apply_resolved_field_edit_async(
                tab_id,
                "item",
                "cost",
                "20",
                on_done=lambda ok, error: result.append((ok, error)),
                owner="mod_b",
            )
        )
        self.assertIn("cost = 20", document.current_text)
        self.assertEqual(result, [(True, None)])

        self.assertTrue(
            self.api.rename_resolved_field_async(
                tab_id,
                "item",
                "cost",
                "price",
                "20",
                on_done=lambda ok, error: result.append((ok, error)),
                owner="mod_b",
            )
        )
        self.assertIn("price = 20", document.current_text)
        self.assertEqual(result[-1], (True, None))

        self.assertTrue(
            self.api.undo_resolved_document(tab_id, owner="mod_b")
        )
        self.assertTrue(
            self.api.redo_resolved_document(tab_id, owner="mod_b")
        )
        # Точечная правка не переприсваивает документ.
        self.assertEqual(self.api._resolved_owner(tab_id), "mod_a")

    def test_foreign_owner_cannot_replace_or_manage_resolved_document(self):
        tab_id, document = self._open_owned_document()
        before = document.current_text

        self.assertFalse(
            self.api.update_resolved_draft(
                tab_id,
                document.root_path,
                document.title,
                document.original_text,
                "[item]\nkind = i_med\ncost = 10\n",
                document.line_sources,
                owner="mod_b",
            )
        )
        self.assertFalse(
            self.api.sync_resolved_tab(
                tab_id,
                "[item]\nkind = i_med\ncost = 10\n",
                document.line_sources,
                document.root_path,
                owner="mod_b",
            )
        )
        self.assertFalse(
            self.api.update_resolved_draft(
                tab_id,
                document.root_path,
                document.title,
                document.original_text,
                document.current_text,
                document.line_sources,
                owner="mod_b",
            )
        )
        self.assertEqual(document.current_text, before)

    def test_foreign_owner_cannot_retain_or_release_resolved_document(self):
        tab_id, _document = self._open_owned_document()

        self.assertFalse(
            self.api.retain_resolved_document(tab_id, owner="mod_b")
        )
        self.assertFalse(
            self.api.release_resolved_document(tab_id, owner="mod_b")
        )
        self.assertTrue(
            self.api.retain_resolved_document(tab_id, owner="mod_a")
        )
        self.assertTrue(
            self.api.release_resolved_document(tab_id, owner="mod_a")
        )

    def test_foreign_owner_can_open_document_without_stealing_it(self):
        tab_id = "base.resolved:shared.ltx"
        root = Path(self._tmp.name) / "shared.ltx"
        text = "[item]\nkind = i_food\ncost = 10\n"
        root.write_bytes(text.replace("\n", "\r\n").encode("cp1251"))
        owner_source = SimpleNamespace(path=root)
        self.assertTrue(
            self.api.update_resolved_draft(
                tab_id,
                root,
                "[Res]shared.ltx",
                text,
                text,
                (owner_source, owner_source, owner_source),
                owner="item_browser",
                sections=_item_sections(),
            )
        )
        self.assertFalse(self.window.editor.has_tab(tab_id))

        self.assertTrue(
            self.api.open_resolved_document(tab_id, owner="base")
        )

        self.assertTrue(self.window.editor.has_tab(tab_id))
        self.assertEqual(self.window.editor.owner_of(tab_id), "base")
        # Открытие показывает документ, но не делает его своим.
        self.assertEqual(self.api._resolved_owner(tab_id), "item_browser")
        self.assertTrue(
            self.api.apply_resolved_field_edit(
                tab_id,
                "item",
                "kind",
                "i_med",
                owner="item_browser",
            )
        )

    def test_foreign_owner_can_focus_owned_tab(self):
        tab_id, _document = self._open_owned_document()

        self.assertTrue(
            self.api.open_resolved_document(tab_id, owner="mod_b")
        )

        self.assertEqual(self.window.editor.current_tab_id, tab_id)
        self.assertEqual(self.api._resolved_owner(tab_id), "mod_a")
        # Точечная правка чужого документа разрешена и не меняет владельца.
        self.assertTrue(
            self.api.apply_resolved_field_edit(
                tab_id,
                "item",
                "kind",
                "i_med",
                owner="mod_b",
            )
        )
        self.assertEqual(self.api._resolved_owner(tab_id), "mod_a")

    def test_closed_tab_without_document_clears_owner(self):
        tab_id, document = self._open_owned_document()
        self.api._resolved_documents.pop(tab_id, None)
        self.window.editor.close_tab(tab_id)
        self.api._on_tab_closed(tab_id)
        text = "[item]\nkind = i_med\ncost = 5\n"
        document.root_path.write_bytes(
            text.replace("\n", "\r\n").encode("cp1251")
        )
        owner_source = SimpleNamespace(path=document.root_path)

        self.api.open_resolved_tab(
            tab_id,
            "[Res]reused.ltx",
            text,
            (owner_source, owner_source, owner_source),
            document.root_path,
            owner="mod_b",
            sections=_item_sections("i_med", "5"),
        )

        self.assertIsNotNone(self.api.resolved_document(tab_id))
        self.assertTrue(
            self.api.apply_resolved_field_edit(
                tab_id,
                "item",
                "kind",
                "i_heavy",
                owner="mod_b",
            )
        )


if __name__ == "__main__":
    unittest.main()
