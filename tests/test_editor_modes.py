# -*- coding: utf-8 -*-
"""Режимы редактора: raw, draft, resolved, preview."""

import unittest
from unittest.mock import patch

from tests.support import SRC  # noqa: F401

from PyQt5.Qsci import QsciScintilla
from PyQt5.QtGui import QFontMetrics
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QWidget

from tests.qt_support import qapp
from ui import lexers
from ui.editor import (
    _CHANGE_MARKER,
    _LINE_NUMBER_MARGIN,
    CodeEditor,
    ResolvedView,
)
from ui.editor_tabs import EditorTabs


class EditorModeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = qapp()

    @staticmethod
    def _line_styles(editor, line):
        start = int(
            editor.SendScintilla(
                QsciScintilla.SCI_POSITIONFROMLINE,
                line,
            )
        )
        end = int(
            editor.SendScintilla(
                QsciScintilla.SCI_GETLINEENDPOSITION,
                line,
            )
        )
        return [
            int(editor.SendScintilla(QsciScintilla.SCI_GETSTYLEAT, pos))
            for pos in range(start, end)
        ]

    @staticmethod
    def _has_change_marker(editor, line):
        return bool(
            editor.markersAtLine(line) & (1 << _CHANGE_MARKER)
        )

    def test_code_editor_marks_changed_line_and_keeps_after_save(self):
        editor = CodeEditor()
        self.addCleanup(editor.deleteLater)
        editor.open_file("a.ltx", text="one\ntwo\nthree\n")
        editor.set_editable(True)

        editor.editor.insertAt("x", 1, 0)
        editor.flush_pending()

        self.assertTrue(self._has_change_marker(editor.editor, 1))
        self.assertFalse(self._has_change_marker(editor.editor, 0))
        scroll_markers = editor._change_margin._scroll_markers
        self.assertIn(1, scroll_markers._lines)
        self.assertGreaterEqual(scroll_markers.MIN_THICKNESS, 5)

        editor.mark_clean()
        self.assertTrue(self._has_change_marker(editor.editor, 1))

        editor.undo()
        editor.flush_pending()
        self.assertFalse(self._has_change_marker(editor.editor, 1))

    def test_code_editor_uses_persisted_change_ranges(self):
        editor = CodeEditor()
        self.addCleanup(editor.deleteLater)
        editor.open_file(
            "a.ltx",
            text="one\nchanged\nthree\n",
            baseline_text="one\ntwo\nthree\n",
            change_ranges=((1, 2),),
        )

        self.assertTrue(self._has_change_marker(editor.editor, 1))
        self.assertFalse(self._has_change_marker(editor.editor, 0))

    def test_code_editor_does_not_compute_diff_without_app_ranges(self):
        """Diff — ответственность app; UI без готовой карты не угадывает."""
        editor = CodeEditor()
        self.addCleanup(editor.deleteLater)
        editor.open_file(
            "a.ltx",
            text="one\nchanged\nthree\n",
            baseline_text="one\ntwo\nthree\n",
        )

        self.assertFalse(self._has_change_marker(editor.editor, 1))
        self.assertFalse(self._has_change_marker(editor.editor, 0))
        self.assertFalse(self._has_change_marker(editor.editor, 2))

        editor.set_change_ranges(((1, 2),))
        self.assertTrue(self._has_change_marker(editor.editor, 1))
        self.assertFalse(self._has_change_marker(editor.editor, 0))
        self.assertFalse(self._has_change_marker(editor.editor, 2))

    def test_scroll_markers_reposition_after_vertical_resize(self):
        editor = CodeEditor()
        self.addCleanup(editor.deleteLater)
        editor.resize(500, 500)
        editor.show()
        editor.show_text(
            "".join("line %d\n" % i for i in range(1, 101)),
            "a.ltx",
            readonly=True,
            change_ranges=((10, 20),),
        )
        self.app.processEvents()

        markers = editor._change_margin._scroll_markers
        before = markers._mark_rects()
        self.assertTrue(before)

        editor.resize(500, 250)
        self.app.processEvents()
        after = markers._mark_rects()
        self.assertTrue(after)
        self.assertNotEqual(
            [rect.y() for rect in before],
            [rect.y() for rect in after],
        )
        scrollbar = editor.editor.verticalScrollBar()
        for rect in after:
            self.assertGreaterEqual(rect.top(), 0)
            self.assertLessEqual(rect.bottom(), scrollbar.height() - 1)
        editor.hide()

    def test_scroll_markers_follow_visible_page(self):
        editor = CodeEditor()
        self.addCleanup(editor.deleteLater)
        editor.resize(500, 320)
        editor.show()
        editor.show_text(
            "".join("line %d\n" % i for i in range(1, 101)),
            "a.ltx",
            readonly=True,
        )
        self.app.processEvents()
        editor.editor.setFirstVisibleLine(45)
        self.app.processEvents()

        bar = editor.editor.verticalScrollBar()
        first = int(bar.value())
        page = max(1, int(bar.pageStep()))
        line = min(first + page - 1, editor.editor.lines() - 1)
        markers = editor._change_margin._scroll_markers
        editor._change_margin.set_lines({line})
        rect = markers._mark_rects()[0]
        slider = markers._slider_rect()
        self.assertTrue(slider.isValid())
        center = rect.center().y()
        self.assertGreater(center, slider.top())
        self.assertLessEqual(center, slider.bottom())
        editor.hide()

    def test_set_change_ranges_does_not_copy_full_text(self):
        editor = CodeEditor()
        self.addCleanup(editor.deleteLater)
        editor.show_text("one\ntwo\nthree\n", "a.ltx", readonly=True)
        with patch.object(
            editor,
            "text",
            side_effect=AssertionError("full text must not be copied"),
        ):
            editor.set_change_ranges(((1, 2),))
        self.assertTrue(self._has_change_marker(editor.editor, 1))

    def test_resolved_set_change_ranges_does_not_copy_full_text(self):
        view = ResolvedView()
        self.addCleanup(view.deleteLater)
        view.set_content(
            "one\ntwo\nthree\n",
            [None, None, None, None],
            "a.ltx",
        )
        with patch.object(
            view,
            "text",
            side_effect=AssertionError("full text must not be copied"),
        ):
            view.set_change_ranges(((1, 2),))
        self.assertTrue(self._has_change_marker(view.editor, 1))

    def test_resolved_view_marks_draft_changes_after_save(self):
        view = ResolvedView()
        self.addCleanup(view.deleteLater)
        view.set_content(
            "one\ntwo\nthree\n",
            [None, None, None, None],
            "a.ltx",
            original_text="one\ntwo\nthree\n",
        )
        view.set_editable(True)

        self.assertTrue(view.apply_line_edit("replace", 2, "two2"))

        self.assertTrue(self._has_change_marker(view.editor, 1))
        self.assertFalse(self._has_change_marker(view.editor, 0))

        view.mark_clean()
        self.assertTrue(self._has_change_marker(view.editor, 1))

    def test_line_number_margin_fits_six_digits(self):
        self.assertEqual(_LINE_NUMBER_MARGIN, "000000")
        for widget in (CodeEditor(), ResolvedView()):
            self.addCleanup(widget.deleteLater)
            width = widget.editor.marginWidth(0)
            required = QFontMetrics(
                widget.editor.font()
            ).horizontalAdvance(_LINE_NUMBER_MARGIN)
            self.assertGreaterEqual(width, required)

    def test_resolved_view_recolors_edited_line(self):
        view = ResolvedView()
        self.addCleanup(view.deleteLater)
        view.set_content(
            "[a]\nkey = false\n",
            [None, None, None],
            "a.ltx",
        )
        view.set_editable(True)
        QTest.qWait(50)
        view.editor.SendScintilla(QsciScintilla.SCI_COLOURISE, 0, -1)

        view.editor.setSelection(1, 6, 1, 11)
        view.editor.replaceSelectedText("12345")
        self.assertEqual(
            self._line_styles(view.editor, 1)[6:11],
            [lexers.STYLE_NUMBER] * 5,
        )

        self.assertTrue(view.apply_line_edit("replace", 2, "key = false"))
        self.assertEqual(
            self._line_styles(view.editor, 1)[6:11],
            [lexers.STYLE_CONSTANT] * 5,
        )

    def test_raw_is_read_only_until_project_allows_edit(self):
        editor = CodeEditor()
        self.addCleanup(editor.deleteLater)
        editor.open_file("a.ltx", text="[a]\nx = 1\n")

        self.assertTrue(editor.editor.isReadOnly())
        self.assertEqual(editor.mode, "raw")

        editor.set_editable(True)
        self.assertFalse(editor.editor.isReadOnly())
        self.assertEqual(editor.mode, "draft")

    def test_dirty_is_explicit_and_cleared_by_mark_clean(self):
        editor = CodeEditor()
        self.addCleanup(editor.deleteLater)
        editor.set_editable(True)
        editor.open_file("a.ltx", text="[a]\nx = 1\n")

        editor.editor.setText("[a]\nx = 2\n")
        editor.flush_pending()
        self.assertTrue(editor.is_dirty)

        editor.mark_clean()
        self.assertFalse(editor.is_dirty)

    def test_mark_clean_generation_does_not_copy_full_text(self):
        editor = CodeEditor()
        self.addCleanup(editor.deleteLater)
        editor.set_editable(True)
        editor.open_file("a.ltx", text="[a]\nx = 1\n")

        editor.editor.setText("[a]\nx = 2\n")
        editor.flush_pending()
        generation = editor.edit_generation

        with patch.object(
            editor,
            "text",
            side_effect=AssertionError("полный текст не должен копироваться"),
        ):
            self.assertTrue(
                editor.mark_clean(
                    "[a]\nx = 2\n",
                    expected_generation=generation,
                )
            )
        self.assertFalse(editor.is_dirty)

    def test_mark_clean_generation_keeps_dirty_after_new_edit(self):
        editor = CodeEditor()
        self.addCleanup(editor.deleteLater)
        editor.set_editable(True)
        editor.open_file("a.ltx", text="[a]\nx = 1\n")

        editor.editor.setText("[a]\nx = 2\n")
        editor.flush_pending()
        generation = editor.edit_generation

        editor.editor.setText("[a]\nx = 3\n")
        self.assertFalse(
            editor.mark_clean(
                "[a]\nx = 2\n",
                expected_generation=generation,
            )
        )
        self.assertTrue(editor.is_dirty)

    def test_resolved_view_mode(self):
        view = ResolvedView()
        self.addCleanup(view.deleteLater)
        self.assertEqual(view.mode, "resolved")

        view.set_editable(True)
        self.assertEqual(view.mode, "resolved")

    def test_editor_tabs_reports_tab_modes(self):
        tabs = EditorTabs()
        self.addCleanup(tabs.deleteLater)
        editor = tabs.ensure_default_tab()
        editor.open_file("a.ltx", text="[a]\nx = 1\n")
        tabs.open_tab("resolved.tab", "Resolved", ResolvedView())
        tabs.open_tab("preview.tab", "Preview", QWidget())

        self.assertEqual(tabs.tab_mode("ui.editor"), "raw")
        self.assertEqual(tabs.tab_mode("resolved.tab"), "resolved")
        self.assertEqual(tabs.tab_mode("preview.tab"), "preview")
        self.assertEqual(tabs.tab_mode("absent"), "")

        tabs.set_editable(True)
        self.assertEqual(tabs.tab_mode("ui.editor"), "draft")


if __name__ == "__main__":
    unittest.main()
