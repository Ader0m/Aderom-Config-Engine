# -*- coding: utf-8 -*-
"""Интеграция живого документа с resolved-видом."""

import unittest

from tests.support import SRC  # noqa: F401

from tests.qt_support import qapp
from app.documents import ReplaceTextIntent, ResolvedDocumentSession
from ui.editor import ResolvedView

_app = qapp()


class ResolvedDocumentViewTest(unittest.TestCase):
    def _make(self):
        document = ResolvedDocumentSession(
            "base.resolved:system.ltx",
            "system.ltx",
            "[Res]system.ltx",
            "[a]\nx = 1\n[b]\ny = 2\n",
            line_sources=(None, None, None, None, None),
        )
        view = ResolvedView(
            text_edit_handler=lambda text: document.apply(
                ReplaceTextIntent(
                    text,
                    semantic_sections=document.provenance_sections(),
                )
            )
        )
        view.set_content(
            document.current_text,
            document.line_sources,
            document.root_path,
        )
        view.set_editable(True)
        view.bind_document(document)
        return document, view

    def test_typing_is_debounced_until_flush(self):
        document, view = self._make()
        view.editor.setText("[a]\nx = 3\n[b]\ny = 2\n")
        self.assertEqual(
            document.current_text,
            "[a]\nx = 1\n[b]\ny = 2\n",
        )
        self.assertTrue(view.is_dirty)
        view.flush_pending()
        self.assertEqual(document.current_text, "[a]\nx = 3\n[b]\ny = 2\n")
        self.assertTrue(document.is_dirty)

    def test_document_edit_updates_view(self):
        document, view = self._make()
        self.assertTrue(
            document.apply_line_edit("replace", 2, "x = 9")
        )
        self.assertIn("x = 9", view.text())
        self.assertTrue(view.is_dirty)

    def test_insert_and_delete_update_view_and_sources(self):
        document, view = self._make()
        self.assertTrue(
            document.apply_line_edit("insert", 2, "z = 3")
        )
        self.assertIn("z = 3", view.text())
        self.assertEqual(
            len(view.line_sources),
            view.editor.lines(),
        )
        self.assertEqual(
            view.source_list._model.rowCount(),
            view.editor.lines(),
        )

        self.assertTrue(document.apply_line_edit("delete", 3))
        self.assertNotIn("z = 3", view.text())
        self.assertEqual(
            len(view.line_sources),
            view.editor.lines(),
        )
        self.assertEqual(
            view.source_list._model.rowCount(),
            view.editor.lines(),
        )

    def test_section_under_cursor_in_editor_context(self):
        _document, view = self._make()
        view.editor.setCursorPosition(2, 0)
        context = view.editor_section_context()
        self.assertEqual(context.tab_id, "base.resolved:system.ltx")
        self.assertEqual(context.section, "b")
        self.assertEqual(context.line_number, 3)
        self.assertEqual(context.document_format, "ltx")

    def test_context_menu_runs_registered_section_action(self):
        from unittest.mock import patch

        from ui import editor as editor_module

        _document, view = self._make()
        view.editor.setCursorPosition(2, 0)
        calls = []
        view._section_actions_provider = lambda context: (
            (
                "Открыть карточку предмета",
                lambda: calls.append(
                    (
                        context.tab_id,
                        context.section,
                        context.line_number,
                    )
                ),
            ),
        )

        def choose_action(self, *_args):
            for action in self.actions():
                if action.text() == "Открыть карточку предмета":
                    return action
            return None

        with patch.object(editor_module.QMenu, "exec_", choose_action):
            view._on_editor_context_menu(view.editor.pos())

        self.assertEqual(
            calls,
            [("base.resolved:system.ltx", "b", 3)],
        )

    def test_undo_after_document_edit_restores_view(self):
        document, view = self._make()
        self.assertTrue(
            document.apply_line_edit("replace", 2, "x = 9")
        )
        self.assertIn("x = 9", view.text())
        document.undo()
        self.assertIn("x = 1", view.text())


if __name__ == "__main__":
    unittest.main()
