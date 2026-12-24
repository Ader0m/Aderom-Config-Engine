# -*- coding: utf-8 -*-
"""Контракт обновления resolved-вкладок (P0-03)."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.support import SRC  # noqa: F401

from tests.qt_support import qapp
from sdk.features.documents import ResolvedSection, ResolvedSectionValue
from ui.bus import EventBus
from ui.editor import _CHANGE_MARKER
from ui.editor_tabs import EditorTabs
from ui.platform_api import PlatformApi

_app = qapp()
_TAB_ID = "base.resolved:system.ltx"
_TITLE = "[Res]system.ltx"


class _StatusBar:
    def showMessage(self, *_args, **_kwargs):
        pass


class _Window:
    def __init__(self, events):
        self.editor = EditorTabs(events=events)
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
        pass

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


def _make_text(marker="i_food"):
    lines = [
        "[item]",
        "kind = %s" % marker,
        "cost = 10",
    ]
    lines.extend("key%d = %d" % (index, index) for index in range(60))
    return "\n".join(lines) + "\n"


def _make_original(text):
    return text.replace("kind = i_food", "kind = i_old")


class ResolvedReloadTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.events = EventBus()
        command_registry = SimpleNamespace(register=lambda *a, **k: None)
        paths = SimpleNamespace(
            projects_dir=self.root / "projects",
            app_dir=self.root,
        )
        self.api = PlatformApi(
            self.events,
            command_registry,
            _InlineTasks(),
            _Services(),
            paths,
        )
        self.window = _Window(self.events)
        self.api.window = self.window
        self.api.project.create("reload", save_mode="root")
        self.api.workspace.set_forest(object())

    def tearDown(self):
        for _tab_id, view in self.window.editor.resolved_tabs():
            view.hide()
        self.window.editor.close()

    def _item_sections(self, kind="i_food", cost="10"):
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

    def _sources(self, text):
        return (None,) * (text.count("\n") + 1)

    def _has_change_marker(self, view, line):
        return bool(
            view.editor.markersAtLine(line) & (1 << _CHANGE_MARKER)
        )

    def _open_draft(
        self,
        text,
        original,
        *,
        tab_id=_TAB_ID,
        change_ranges=((1, 2),),
    ):
        root_path = self.root / "system.ltx"
        self.api.project.update_resolved_draft(
            tab_id,
            root_path,
            _TITLE,
            original,
            text,
            self._sources(text),
        )
        draft = self.api.project.get_resolved_draft(tab_id)
        draft.change_ranges = change_ranges
        self.assertTrue(
            self.api.open_resolved_tab(
                tab_id,
                _TITLE,
                text,
                self._sources(text),
                root_path,
            )
        )
        view = self.window.editor.get_tab(tab_id)
        self.assertIsNotNone(view)
        return tab_id, root_path, view, draft

    def _set_viewport(self, view, line=20, column=2):
        view.resize(600, 300)
        view.show()
        _app.processEvents()
        view.editor.setFirstVisibleLine(line)
        view.editor.setCursorPosition(line, column)
        _app.processEvents()
        first_line = view.editor.firstVisibleLine()
        cursor = view.editor.getCursorPosition()
        self.addCleanup(view.hide)
        return first_line, cursor

    def _assert_preserved(
        self,
        view,
        *,
        change_ranges,
        sources_visible,
        dirty,
        first_line,
        cursor,
    ):
        self.assertEqual(view._change_ranges_hint, change_ranges)
        self.assertTrue(self._has_change_marker(view, 1))
        self.assertEqual(view._source_visible, sources_visible)
        self.assertEqual(view.is_dirty, dirty)
        self.assertEqual(view.editor.firstVisibleLine(), first_line)
        self.assertEqual(view.editor.getCursorPosition(), cursor)

    def test_open_existing_preserves_view_state(self):
        text = _make_text()
        tab_id, root_path, view, _draft = self._open_draft(
            text,
            text,
        )
        view.set_sources_visible(False)
        viewport = self._set_viewport(view)
        new_text = text.replace("kind = i_food", "kind = i_new")

        self.assertTrue(
            self.api.open_resolved_tab(
                tab_id,
                _TITLE,
                new_text,
                self._sources(new_text),
                root_path,
            )
        )

        self.assertIs(self.window.editor.get_tab(tab_id), view)
        self.assertIn("kind = i_new", view.text())
        self._assert_preserved(
            view,
            change_ranges=((1, 2),),
            sources_visible=False,
            dirty=False,
            first_line=viewport[0],
            cursor=viewport[1],
        )
        self.assertNotIn(tab_id, self.window.editor._tab_dirty)

    def test_sync_preserves_view_state(self):
        text = _make_text()
        tab_id, root_path, view, _draft = self._open_draft(
            text,
            _make_original(text),
        )
        view.set_sources_visible(False)
        viewport = self._set_viewport(view)
        new_text = _make_text("i_sync")

        self.api.sync_resolved_tab(
            tab_id,
            new_text,
            self._sources(new_text),
            root_path,
        )

        self.assertIs(self.window.editor.get_tab(tab_id), view)
        self.assertIn("kind = i_sync", view.text())
        self._assert_preserved(
            view,
            change_ranges=((1, 2),),
            sources_visible=False,
            dirty=True,
            first_line=viewport[0],
            cursor=viewport[1],
        )
        self.assertIn(tab_id, self.window.editor._tab_dirty)

    def test_project_reload_preserves_view_state_and_refreshes_once(self):
        text = _make_text()
        tab_id, _root_path, view, _draft = self._open_draft(
            text,
            _make_original(text),
        )
        view.set_sources_visible(False)
        viewport = self._set_viewport(view)

        with patch.object(
            self.api,
            "refresh_resolved_view",
            wraps=self.api.refresh_resolved_view,
        ) as refresh:
            self.api._reload_open_documents()

        self.assertEqual(refresh.call_count, 1)
        self.assertIs(self.window.editor.get_tab(tab_id), view)
        self._assert_preserved(
            view,
            change_ranges=((1, 2),),
            sources_visible=False,
            dirty=True,
            first_line=viewport[0],
            cursor=viewport[1],
        )
        self.assertIn(tab_id, self.window.editor._tab_dirty)

    def test_project_reload_restores_open_tab_without_live_document(self):
        text = _make_text()
        tab_id, _root_path, view, _draft = self._open_draft(
            text,
            _make_original(text),
        )
        view.set_sources_visible(False)
        viewport = self._set_viewport(view)
        self.api._resolved_documents.clear()

        with patch.object(
            self.api,
            "refresh_resolved_view",
            wraps=self.api.refresh_resolved_view,
        ) as refresh:
            self.api._reload_open_documents()

        self.assertEqual(refresh.call_count, 1)
        self.assertIs(self.window.editor.get_tab(tab_id), view)
        self.assertIsNotNone(self.api.resolved_document(tab_id))
        self._assert_preserved(
            view,
            change_ranges=((1, 2),),
            sources_visible=False,
            dirty=True,
            first_line=viewport[0],
            cursor=viewport[1],
        )

    def test_project_reload_restores_provenance_sections(self):
        text = _make_text()
        root_path = self.root / "system.ltx"
        root_path.write_bytes(
            text.replace("\n", "\r\n").encode("cp1251")
        )
        owner = SimpleNamespace(path=root_path)
        sources = (owner,) * (text.count("\n") + 1)
        sections = self._item_sections()
        self.api.project.update_resolved_draft(
            _TAB_ID,
            root_path,
            _TITLE,
            text,
            text,
            sources,
            sections=sections,
        )
        self.assertTrue(self.api.open_resolved_document(_TAB_ID))
        document = self.api.resolved_document(_TAB_ID)
        self.assertTrue(document.provenance_sections())

        self.api._resolved_documents.clear()
        self.api._reload_open_documents()
        restored = self.api.resolved_document(_TAB_ID)
        self.assertIsNotNone(restored)
        self.assertEqual(restored.snapshot().sections, sections)

        done = []
        self.assertTrue(
            self.api.apply_resolved_field_edit_async(
                _TAB_ID,
                "item",
                "kind",
                "i_med",
                on_done=lambda ok, error: done.append((ok, error)),
            )
        )
        self.assertEqual(done, [(True, None)])
        self.assertIn("kind = i_med", restored.current_text)
        self.assertIn(
            "kind = i_med",
            self.api.project.get_draft(root_path).current_text,
        )

    def test_project_reload_applies_draft_sections_to_live_document(self):
        text = _make_text()
        root_path = self.root / "system.ltx"
        sections = self._item_sections()
        self.api.project.update_resolved_draft(
            _TAB_ID,
            root_path,
            _TITLE,
            text,
            text,
            self._sources(text),
            sections=sections,
        )
        self.assertTrue(self.api.open_resolved_document(_TAB_ID))
        document = self.api.resolved_document(_TAB_ID)
        self.assertTrue(document.provenance_sections())
        self.api.project.update_resolved_draft(
            _TAB_ID,
            root_path,
            _TITLE,
            text,
            text,
            self._sources(text),
            sections=(),
        )
        self.api._reload_open_documents()
        self.assertIs(self.api.resolved_document(_TAB_ID), document)
        self.assertEqual(document.provenance_sections(), ())
        self.assertEqual(document.snapshot().sections, ())

    def test_project_load_restores_resolved_tab_once(self):
        text = _make_text()
        root_path = self.root / "system.ltx"
        self.api.project.update_resolved_draft(
            _TAB_ID,
            root_path,
            _TITLE,
            _make_original(text),
            text,
            self._sources(text),
        )
        draft = self.api.project.get_resolved_draft(_TAB_ID)
        draft.change_ranges = ((1, 2),)
        self.api.project.save_tabs(
            [
                {
                    "tab_id": _TAB_ID,
                    "title": _TITLE,
                    "kind": "resolved",
                    "source_path": str(root_path),
                    "active": True,
                }
            ]
        )
        project_id = self.api.project.active.id

        with patch.object(
            self.api,
            "open_resolved_document",
            wraps=self.api.open_resolved_document,
        ) as opener:
            self.api._begin_project_activation()
            try:
                loaded = self.api.project.load(project_id)
                self.api._activate_project_state(
                    loaded,
                    "Проект загружен",
                    saved_tabs=self.api.project.load_tabs(),
                )
            finally:
                self.api._end_project_activation()

        self.assertEqual(opener.call_count, 1)
        self.assertIsNotNone(self.window.editor.get_tab(_TAB_ID))
        self.assertIsNotNone(self.api.resolved_document(_TAB_ID))


if __name__ == "__main__":
    unittest.main()
