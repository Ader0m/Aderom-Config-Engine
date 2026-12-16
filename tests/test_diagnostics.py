# -*- coding: utf-8 -*-
import gc
import unittest

from tests.support import SRC  # noqa: F401

from PyQt5.QtGui import QTextCursor

from tests.qt_support import qapp
from ui.diagnostics import DiagnosticsLog
from ui.platform.theme import DEFAULT_PALETTE

_app = qapp()


class DiagnosticsTest(unittest.TestCase):
    def _block_color(self, log, block_number=0):
        block = log.document().findBlockByNumber(block_number)
        cursor = QTextCursor(block)
        cursor.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
        return cursor.charFormat().foreground().color().name()

    def _highlight_color(self, log, block_number=0):
        for selection in log.extraSelections():
            if selection.cursor.blockNumber() == block_number:
                return selection.format.foreground().color().name()
        return None

    def test_new_line_is_highlighted_without_changing_document_format(self):
        log = DiagnosticsLog()
        log.append_message("hello")

        self.assertEqual(
            self._block_color(log),
            DEFAULT_PALETTE.text.lower(),
        )
        self.assertEqual(
            self._highlight_color(log),
            DEFAULT_PALETTE.accent_amber.lower(),
        )
        self.assertTrue(log._timer.isActive())

    def test_line_fades_to_base(self):
        log = DiagnosticsLog()
        log.FADE_SECONDS = 0.05
        log.append_message("hello")
        # Не спим: сдвигаем сохранённую метку старта.
        log._highlights[0]["start"] -= 1.0
        log._on_tick()

        self.assertEqual(log._highlights, [])
        self.assertEqual(log.extraSelections(), [])

    def test_set_lines_replaces_without_highlight(self):
        log = DiagnosticsLog()
        log.append_message("old")

        log.set_lines(("first", "second"))

        self.assertEqual(
            log.toPlainText(),
            "first\nsecond",
        )
        self.assertEqual(
            self._block_color(log, 0),
            DEFAULT_PALETTE.text.lower(),
        )
        self.assertEqual(log._highlights, [])
        self.assertEqual(log.extraSelections(), [])

    def test_multi_line_message_highlights_all_blocks(self):
        log = DiagnosticsLog()
        log.append_message("first\nsecond\nthird")

        self.assertEqual(log.document().blockCount(), 3)
        for index in range(3):
            self.assertIsNotNone(self._highlight_color(log, index))

    def test_highlight_animation_is_bounded(self):
        log = DiagnosticsLog()
        log.MAX_HIGHLIGHTS = 3
        for index in range(10):
            log.append_message("line %d" % index)

        self.assertLessEqual(len(log._highlights), 3)
        self.assertEqual(log.document().blockCount(), 10)

    def test_highlight_selection_does_not_leave_qt_reference_cycle(self):
        log = DiagnosticsLog()
        log.append_message("hello")
        log._timer.stop()
        gc.collect()
        gc.garbage.clear()
        old_debug = gc.get_debug()
        gc.set_debug(gc.DEBUG_SAVEALL)
        try:
            log._refresh_highlights()
            gc.collect()
            qt_garbage = [
                obj
                for obj in gc.garbage
                if type(obj).__name__ in (
                    "ExtraSelection",
                    "QTextCharFormat",
                )
                and type(obj).__module__.startswith("PyQt5")
            ]
        finally:
            gc.set_debug(old_debug)
            gc.garbage.clear()
        self.assertEqual(qt_garbage, [])

    def test_status_updates_same_block(self):
        log = DiagnosticsLog()
        log.append_message("start")
        log.update_message("progress", "1/10")
        log.update_message("progress", "10/10")

        self.assertEqual(log.document().blockCount(), 2)
        block = log.document().findBlockByNumber(1)
        self.assertEqual(block.text(), "10/10")
        self.assertIsNotNone(self._highlight_color(log, 1))


if __name__ == "__main__":
    unittest.main()
